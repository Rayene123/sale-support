"""Tool-calling client for the local Ollama model that drives the assistant."""

import json
import os
import re
from http.client import HTTPConnection, HTTPException
from threading import Lock, Thread
from time import monotonic

DEFAULT_AGENT_MODEL = os.environ.get("SPECIALIST_MODEL", "qwen3.5:9b")
# An optional smaller model for steps that only pick the next tool; the main
# model still writes every reply. Off unless set (see make_agent).
DEFAULT_TOOL_MODEL = os.environ.get("SPECIALIST_TOOL_MODEL", "").strip()
# Keep the model in memory between messages; a negative duration means until
# Ollama stops.
KEEP_ALIVE = os.environ.get("SPECIALIST_KEEP_ALIVE", "-1m")
MODEL_ERRORS = (OSError, HTTPException, ValueError, KeyError, TypeError)


_TAGGED = re.compile(r"<tool_call>\s*(\{.*?\})\s*</tool_call>", re.S)


def _calls_in_text(content: str) -> tuple[list[dict], str]:
    """Recover tool calls a model wrote as text instead of structured calls."""
    blocks = _TAGGED.findall(content)
    stripped = content.strip()
    if not blocks and stripped.startswith("{") and stripped.endswith("}"):
        blocks = [stripped]
    calls = []
    for block in blocks:
        try:
            data = json.loads(block)
        except ValueError:
            continue
        name = data.get("name") if isinstance(data, dict) else None
        arguments = data.get("arguments", data.get("parameters", {})) if name else None
        if isinstance(arguments, str):
            try:
                arguments = json.loads(arguments)
            except ValueError:
                arguments = {}
        if isinstance(name, str) and isinstance(arguments, dict):
            calls.append({"name": name, "arguments": arguments})
    if not calls:
        return [], content
    return calls, _TAGGED.sub("", content).strip() if _TAGGED.search(content) else ""


class ModelUnavailable(RuntimeError):
    """The local model could not answer this step."""


class OllamaAgent:
    """Send a running conversation plus tool schemas to Ollama /api/chat."""

    def __init__(
        self,
        model: str = DEFAULT_AGENT_MODEL,
        *,
        host: str = "127.0.0.1",
        port: int = 11434,
        timeout: float | None = None,
        context: int | None = None,
    ):
        self.model = model
        self.host, self.port = host, port
        self.timeout = timeout or float(os.environ.get("SPECIALIST_MODEL_TIMEOUT", 300))
        # 16384 tokens still fit qwen3.5:9b entirely on an 8 GB GPU (checked with
        # `ollama ps`: 6.0 GB, 100% GPU); a smaller GPU can set 8192, and
        # _fit() shortens old tool results when the window fills up.
        self.context = context or int(os.environ.get("SPECIALIST_MODEL_CONTEXT", 16384))
        # No output cap unless one is set: a reply is never cut short by a token limit.
        limit = os.environ.get("SPECIALIST_MODEL_MAX_TOKENS")
        self.max_tokens = int(limit) if limit else None
        self._lock = Lock()
        self._status = "not checked"
        self._checked = 0.0
        self.last_seconds: float | None = None
        self.last_usage: dict = {}

    def _post(self, path: str, body: dict, timeout: float) -> dict:
        connection = HTTPConnection(self.host, self.port, timeout=timeout)
        try:
            connection.request(
                "POST",
                path,
                json.dumps(body, ensure_ascii=False).encode("utf-8"),
                {"Content-Type": "application/json"},
            )
            response = connection.getresponse()
            payload = response.read(2_000_000)
            if response.status != 200:
                raise OSError(f"Ollama returned HTTP {response.status}: {payload[:200]!r}")
            return json.loads(payload)
        finally:
            connection.close()

    def _get(self, path: str, timeout: float) -> dict:
        connection = HTTPConnection(self.host, self.port, timeout=timeout)
        try:
            connection.request("GET", path)
            response = connection.getresponse()
            payload = response.read(2_000_000)
            if response.status != 200:
                raise OSError(f"Ollama returned HTTP {response.status}")
            return json.loads(payload)
        finally:
            connection.close()

    def chat(self, messages: list[dict], tools: list[dict] | None, limit: int | None = None) -> dict:
        """Return {"content", "tool_calls": [{"name", "arguments"}], "stopped"}.

        "stopped" is "length" when the model ran out of room before it finished.
        limit caps this call's reply tokens (a short verdict); replies have no cap.
        """
        options = {"temperature": 0.2, "num_ctx": self.context}
        if limit or self.max_tokens:
            options["num_predict"] = limit or self.max_tokens
        body = {
            "model": self.model,
            "stream": False,
            "think": False,
            "keep_alive": KEEP_ALIVE,
            "messages": messages,
            "options": options,
        }
        if tools:
            body["tools"] = tools
        started = monotonic()
        try:
            try:
                data = self._post("/api/chat", body, self.timeout)
            except OSError as error:
                # Ollama answers 500 when it cannot parse the tool call the
                # model wrote; a second sample of the same step usually parses.
                if "HTTP 500" not in str(error):
                    raise
                data = self._post("/api/chat", body, self.timeout)
            message = data["message"]
        except TimeoutError as error:
            self._status = "timed out"
            raise ModelUnavailable(
                f"The local model took longer than {self.timeout:.0f} s"
            ) from error
        except MODEL_ERRORS as error:
            self._status = "unavailable"
            raise ModelUnavailable(f"The local model is unavailable ({error})") from error
        self.last_seconds = monotonic() - started
        # Where the time went: reading the prompt (low when Ollama's cache
        # holds) versus writing the reply.
        self.last_usage = {
            "prompt_tokens": data.get("prompt_eval_count") or 0,
            "prompt_s": (data.get("prompt_eval_duration") or 0) / 1e9,
            "reply_tokens": data.get("eval_count") or 0,
            "reply_s": (data.get("eval_duration") or 0) / 1e9,
        }
        self._status, self._checked = "ready", monotonic()
        calls = []
        for call in message.get("tool_calls") or ():
            function = call.get("function") or {}
            arguments = function.get("arguments") or {}
            if isinstance(arguments, str):
                try:
                    arguments = json.loads(arguments)
                except ValueError:
                    arguments = {}
            if function.get("name"):
                calls.append({"name": function["name"], "arguments": dict(arguments)})
        content = (message.get("content") or "").strip()
        if not calls:
            calls, content = _calls_in_text(content)
        stopped = "length" if data.get("done_reason") == "length" else "done"
        return {"content": content, "tool_calls": calls, "stopped": stopped}

    def status(self) -> dict:
        """Check that Ollama runs and the model is installed and loaded."""
        with self._lock:
            if monotonic() - self._checked < 20 and self._status == "ready":
                return self._describe(True)
            try:
                installed = {
                    item.get("name") for item in self._get("/api/tags", 2).get("models", [])
                }
                loaded = {
                    item.get("name") for item in self._get("/api/ps", 2).get("models", [])
                }
            except MODEL_ERRORS:
                self._status = "Ollama is not running"
                return self._describe(False)
            names = {self.model, f"{self.model}:latest"}
            if not names & installed:
                self._status = f"model {self.model} is not installed"
                return self._describe(False)
            self._status = "ready" if names & loaded else "installed, not loaded yet"
            self._checked = monotonic()
            return self._describe(True)

    def _describe(self, ok: bool) -> dict:
        return {
            "model": self.model,
            "ok": ok,
            "status": self._status,
            "last_step_seconds": round(self.last_seconds, 1)
            if self.last_seconds is not None
            else None,
        }

    def ready(self) -> bool:
        return self.status()["ok"]

    def warm_up(self) -> None:
        """Load the model in the background so the first turn is not a cold start."""

        def run():
            try:
                self._post(
                    "/api/chat",
                    {
                        "model": self.model,
                        "stream": False,
                        "think": False,
                        "keep_alive": KEEP_ALIVE,
                        "messages": [{"role": "user", "content": "ok"}],
                        "options": {"num_ctx": self.context, "num_predict": 1},
                    },
                    max(self.timeout, 180),
                )
                self._status, self._checked = "ready", monotonic()
            except MODEL_ERRORS:
                self._status = "unavailable"

        Thread(target=run, daemon=True).start()


class SplitAgent:
    """A small model picks tools; the main model writes the reply.

    Every step goes to the tool model first. When it calls research tools,
    those calls are used. When it answers, writes text, runs out of room or
    fails, the step is asked again of the main model, so every reply the
    shopper sees is written by the main model.
    """

    def __init__(self, writer: OllamaAgent, picker: OllamaAgent):
        self.writer, self.picker = writer, picker
        self.model = writer.model
        self.context = min(writer.context, picker.context)
        self.last_seconds: float | None = None
        self.last_usage: dict = {}

    def chat(self, messages: list[dict], tools: list[dict] | None, limit: int | None = None) -> dict:
        names = {(tool.get("function") or {}).get("name") for tool in tools or ()}
        spent = 0.0
        if names - {"answer"}:
            try:
                result = self.picker.chat(messages, tools)
            except ModelUnavailable:
                result = None
            spent = self.picker.last_seconds or 0.0
            calls = (result or {}).get("tool_calls") or []
            if (
                result
                and result["stopped"] != "length"
                and calls
                and not any(call["name"] == "answer" for call in calls)
            ):
                self.last_seconds = spent
                self.last_usage = self.picker.last_usage | {"model": self.picker.model}
                return result
        result = self.writer.chat(messages, tools, limit) if limit else self.writer.chat(messages, tools)
        self.last_seconds = spent + (self.writer.last_seconds or 0.0)
        self.last_usage = self.writer.last_usage | {"model": self.writer.model}
        return result

    def status(self) -> dict:
        status = self.writer.status()
        return status | {"tool_model": self.picker.model, "tool_model_ok": self.picker.status()["ok"]}

    def ready(self) -> bool:
        return self.writer.ready()

    def warm_up(self) -> None:
        self.writer.warm_up()
        self.picker.warm_up()


def make_agent(model: str | None = None, tool_model: str | None = None):
    """The model client the assistant uses, with the tool model when one is set."""
    writer = OllamaAgent(model or DEFAULT_AGENT_MODEL)
    picker = DEFAULT_TOOL_MODEL if tool_model is None else tool_model
    if not picker or picker == writer.model:
        return writer
    context = os.environ.get("SPECIALIST_TOOL_MODEL_CONTEXT")
    return SplitAgent(writer, OllamaAgent(picker, context=int(context) if context else None))
