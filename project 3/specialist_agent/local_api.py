"""Run the extension's authenticated loopback bridge."""

import argparse
import hmac
import json
import re
import secrets
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Annotated
from urllib.parse import urlsplit

from langgraph.checkpoint.sqlite import SqliteSaver
from pydantic import Field, ValidationError

from .cart import CartCoordinator, parse_cart
from .contracts import Contract, PageObservation, Requirements
from .coordinator import Coordinator
from .conversation import Conversation, TurnRequest, TurnResult
from .language import LocalLanguage
from .agent import AgentResearcher
from .agent_model import OllamaAgent, make_agent
from .assistant import BUILD, Assistant, DirectedResearcher
from .researcher import TunisianetResearcher
from .response import OllamaResponseWriter, render_response
from .tunisianet import page_target
from .verifier import CatalogVerifier, set_identity_judge, verified_case_view
from .shopping_answer import case_facts, project_cards
from .team import Team

BODY_LIMIT = 2_500_000
EXTENSION_ORIGIN = "chrome-extension://dokmblpnaaemhmjpoeghookcbcgpcgdm"
CASE_ROUTE = re.compile(r"/v1/(cases|cart)/([a-f0-9]{32})(?:/([a-z]+))?")
Html = Annotated[str, Field(min_length=1, max_length=500_000)]


class StartCase(Contract):
    requirements: Requirements
    start_url: str | None = Field(default=None, max_length=2048)


class AnswerCase(Contract):
    action_id: str
    value: int = Field(strict=True)


class ChatRequest(Contract):
    message: str = Field(min_length=1, max_length=1200)
    case_id: str | None = Field(default=None, pattern=r"^[a-f0-9]{32}$")
    start_url: str | None = Field(default=None, max_length=2048)


class ReviewCart(Contract):
    html: Html
    prior_id: str | None = Field(default=None, pattern=r"^[a-f0-9]{32}$")


class ConfirmCart(Contract):
    html: Html
    review_id: str = Field(pattern=r"^[a-f0-9]{64}$")


class Bridge:
    def __init__(
        self,
        coordinator: Coordinator,
        cart: CartCoordinator,
        response_model: str | None,
    ):
        self.conversation = None
        self.coordinator = coordinator
        self.cart = cart
        self.writer = (
            OllamaResponseWriter(response_model, timeout=12) if response_model else None
        )

    def dispatch(self, method: str, path: str, body: dict) -> tuple[int, dict]:
        if (method, path) == ("GET", "/v1/health"):
            model = getattr(self.conversation, "model", None)
            if model is not None:
                status = model.status()
                return 200, {
                    "ready": True,
                    "response_model": status["ok"],
                    "local_model": status["model"],
                    "model_status": status["status"],
                    "mode": "assistant" if status["ok"] else "basic rules (local model offline)",
                    "build": BUILD,
                }
            return 200, {
                "ready": True,
                "response_model": self.writer is not None,
                "local_model": None,
                "model_status": "no local model configured",
                "mode": "basic rules",
            }
        if self.conversation:
            if (method, path) == ("POST", "/v1/turn"):
                return 200, self.conversation.start(TurnRequest.model_validate(body))
            match = re.fullmatch(r"/v1/turns/([a-f0-9]{32})(?:/(trace|resume|cancel))?", path)
            if match:
                turn_id, action = match.groups()
                if method == "GET" and action is None and hasattr(self.conversation, "get"):
                    return 200, self.conversation.get(turn_id)
                if method == "POST" and action == "cancel" and hasattr(self.conversation, "cancel"):
                    return 200, self.conversation.cancel(turn_id)
                if method == "GET" and action == "trace":
                    return 200, self.conversation.trace(turn_id)
                if method == "POST" and action == "resume":
                    return 200, self.conversation.resume(
                        turn_id, TurnResult.model_validate(body)
                    )
        if (method, path) == ("POST", "/v1/chat"):
            request = ChatRequest.model_validate(body)
            start = page_target(request.start_url) if request.start_url else None
            if request.start_url and not start:
                raise ValueError("Open a Tunisianet product or catalog page first.")
            if not self.conversation:
                raise ValueError("The conversational workflow is unavailable.")
            turn = self.conversation.start(
                TurnRequest(
                    message=request.message, case_id=request.case_id, start_url=start
                ),
                legacy=True,
            )
            if "case" in turn:
                return 200, {"case": turn["case"]}
            result = {"reply": turn["reply"]}
            if turn.get("view"):
                result["view"] = turn["view"]
            return 200, result
        if (method, path) == ("POST", "/v1/cases"):
            start = StartCase.model_validate(body)
            target = page_target(start.start_url) if start.start_url else None
            if start.start_url and target is None:
                raise ValueError(
                    "Open a Tunisianet product or catalog page to inspect this tab."
                )
            case = self.coordinator.start(start.requirements, start_url=target)
            return 201, case.model_dump(mode="json")
        if (method, path) == ("POST", "/v1/cart"):
            review = ReviewCart.model_validate(body)
            return 200, self.cart.review(parse_cart(review.html), review.prior_id)

        matched = CASE_ROUTE.fullmatch(path)
        if not matched:
            return 404, {"error": "Unknown route"}
        section, case_id, action = matched.groups()
        if method == "GET" and action == "trace":
            reader = self.cart if section == "cart" else self.coordinator
            return 200, reader.trace(case_id)
        if section == "cart":
            if method == "POST" and action == "checkout":
                review = ConfirmCart.model_validate(body)
                return 200, self.cart.confirm(
                    case_id, review.review_id, parse_cart(review.html)
                )
            return 404, {"error": "Unknown cart action"}

        if method == "GET" and action is None:
            case = self.coordinator.get(case_id)
        elif method == "POST" and action == "observe":
            observation = PageObservation.model_validate(body)
            if observation.case_id != case_id:
                raise ValueError("The observation belongs to another run.")
            case = self.coordinator.observe(observation)
        elif method == "POST" and action == "answer":
            answer = AnswerCase.model_validate(body)
            case = self.coordinator.answer(case_id, answer.action_id, answer.value)
        elif method == "POST" and action == "cancel":
            case = self.coordinator.cancel(case_id)
        elif method == "GET" and action == "response":
            case = verified_case_view(self.coordinator.get(case_id))
            response = render_response(case, self.writer)
            return 200, {
                "text": response.text,
                "source": response.source,
                "answer": {
                    "cards": project_cards(
                        case_facts(case, current_decision=True)["products"]
                    )
                },
            }
        else:
            return 404, {"error": "Unknown research action"}
        return 200, verified_case_view(case).model_dump(mode="json")


@contextmanager
def open_bridge(
    path: str,
    response_model: str | None = None,
    *,
    language: LocalLanguage | None = None,
    agent: OllamaAgent | None = None,
):
    researcher = TunisianetResearcher()
    if language is not None and callable(getattr(language, "plan", None)):
        # The model plans each catalog step; the rule policy is its fallback.
        researcher = AgentResearcher(researcher, language)
    if language is not None and callable(getattr(language, "judge_identity", None)):
        set_identity_judge(language.judge_identity)
    else:
        set_identity_judge(None)
    # The assistant reads exactly the pages its model chooses.
    researcher = DirectedResearcher(researcher)
    with SqliteSaver.from_conn_string(path) as saver:
        bridge = Bridge(
            Coordinator(researcher, CatalogVerifier(), saver),
            CartCoordinator(saver),
            response_model,
        )
        rules = Conversation(bridge.coordinator, saver, language)
        # Every model turn runs through the agent team; the assistant's loop is its researcher.
        bridge.conversation = (
            Team(Assistant(bridge.coordinator, saver, agent, fallback=rules), saver)
            if agent is not None
            else rules
        )
        yield bridge


def make_handler(bridge: Bridge, token: str):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            # Request paths contain run IDs. The bridge keeps application data in local checkpoints.
            pass

        def _reply(self, code: int, payload: dict) -> None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            origin = self.headers.get("Origin", "")
            if origin == EXTENSION_ORIGIN:
                self.send_header("Access-Control-Allow-Origin", origin)
                self.send_header("Vary", "Origin")
                self.send_header(
                    "Access-Control-Allow-Headers", "Authorization, Content-Type"
                )
                self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
                self.send_header("Access-Control-Allow-Private-Network", "true")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _handle(self) -> None:
            origin = self.headers.get("Origin")
            if self.headers.get("Host") != f"127.0.0.1:{self.server.server_port}" or (
                origin is not None and origin != EXTENSION_ORIGIN
            ):
                self._reply(
                    403,
                    {
                        "error": "This service accepts requests from the local extension."
                    },
                )
                return
            if self.command == "OPTIONS":
                self._reply(200, {"ready": True})
                return
            if self.command == "POST" and self.path == "/v1/pair":
                if origin != EXTENSION_ORIGIN:
                    self._reply(
                        403,
                        {
                            "error": "Automatic connection is available from The Specialist extension."
                        },
                    )
                    return
                self._reply(200, {"token": token})
                return
            authorization = self.headers.get("Authorization", "")
            if not hmac.compare_digest(
                authorization.encode(), f"Bearer {token}".encode()
            ):
                self._reply(
                    401,
                    {"error": "Select Connect in The Specialist."},
                )
                return
            try:
                body = {}
                if self.command == "POST":
                    if self.headers.get_content_type() != "application/json":
                        self._reply(415, {"error": "Expected a JSON request."})
                        return
                    length = int(self.headers.get("Content-Length", "0"))
                    if not 0 <= length <= BODY_LIMIT:
                        self._reply(413, {"error": "The captured page is too large."})
                        return
                    body = json.loads(self.rfile.read(length))
                    if not isinstance(body, dict):
                        raise ValueError("Expected a JSON object.")
                code, result = bridge.dispatch(
                    self.command, urlsplit(self.path).path, body
                )
            except ValidationError:
                self._reply(
                    422,
                    {
                        "error": "The run request or observation is incomplete or invalid."
                    },
                )
            except (ValueError, UnicodeError) as error:
                self._reply(400, {"error": str(error)})
            except KeyError:
                self._reply(
                    404,
                    {"error": "This run is no longer available on the local service."},
                )
            else:
                self._reply(code, result)

        do_GET = _handle
        do_POST = _handle
        do_OPTIONS = _handle

    return Handler


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=Path(".specialist"))
    parser.add_argument(
        "--response-model", help="Optional installed Ollama model for result wording"
    )
    args = parser.parse_args()
    args.data_dir.mkdir(parents=True, exist_ok=True)
    pairing_path = args.data_dir / "pairing-token.txt"
    try:
        with pairing_path.open("x", encoding="ascii") as file:
            file.write(secrets.token_urlsafe(32))
    except FileExistsError:
        pass
    token = pairing_path.read_text(encoding="ascii").strip()
    if not re.fullmatch(r"[A-Za-z0-9_-]{43}", token):
        parser.error("The local pairing token is invalid.")
    agent = make_agent(args.response_model)
    agent.warm_up()
    with open_bridge(
        str(args.data_dir / "extension.sqlite3"),
        args.response_model,
        language=LocalLanguage(agent.model),
        agent=agent,
    ) as bridge:
        with ThreadingHTTPServer(
            ("127.0.0.1", 8767), make_handler(bridge, token)
        ) as server:
            print(f"The Specialist · http://127.0.0.1:{server.server_port}", flush=True)
            print("Open The Specialist in Chrome and select Connect.", flush=True)
            try:
                server.serve_forever()
            except KeyboardInterrupt:
                pass


if __name__ == "__main__":
    main()
