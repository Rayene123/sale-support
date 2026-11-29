"""Serve Chrome native messaging frames over a reusable process."""

import json
import struct
import sys
import traceback
from argparse import ArgumentParser
from contextlib import redirect_stdout
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]
MAX_CHROME_RESPONSE = 1024 * 1024


def serve(bridge, stream, output, body_limit):
    from pydantic import ValidationError

    while len(header := stream.read(4)) == 4:
        size = struct.unpack("<I", header)[0]
        if not 0 < size <= body_limit:
            return
        payload = {}
        try:
            payload = json.loads(stream.read(size))
            method, path = payload["method"], payload["path"]
            body = payload.get("body", {})
            if (
                method not in {"GET", "POST"}
                or not isinstance(path, str)
                or not isinstance(body, dict)
            ):
                raise ValueError("Invalid request from the extension.")
            status, result = bridge.dispatch(method, path, body)
        except ValidationError:
            status, result = (
                422,
                {"error": "The extension sent an invalid run request."},
            )
        except KeyError:
            status, result = 404, {"error": "This run is no longer available."}
        except (ValueError, TypeError) as error:
            status, result = 400, {"error": str(error)}
        except Exception:
            traceback.print_exc()
            status, result = (
                500,
                {"error": "The backend couldn't finish this request. Try again."},
            )

        response = {"status": status, "value": result}
        if isinstance(payload, dict) and "id" in payload:
            response["id"] = payload["id"]
        message = json.dumps(response, ensure_ascii=False).encode("utf-8")
        if len(message) > MAX_CHROME_RESPONSE:
            response.update(
                status=413,
                value={"error": "The catalog run exceeded the browser message limit."},
            )
            message = json.dumps(response).encode("utf-8")
        output.write(struct.pack("<I", len(message)))
        output.write(message)
        output.flush()


def main():
    parser = ArgumentParser()
    parser.add_argument("--sqlite-path", type=Path)
    parser.add_argument("--response-model")
    args = parser.parse_args()
    sys.path.insert(0, str(PROJECT))
    if args.sqlite_path:
        sys.path.append(str(args.sqlite_path))

    output = sys.stdout.buffer
    with redirect_stdout(sys.stderr):
        from specialist_agent.agent_model import DEFAULT_AGENT_MODEL, make_agent
        from specialist_agent.language import LocalLanguage
        from specialist_agent.local_api import BODY_LIMIT, open_bridge

        data = PROJECT / ".specialist"
        data.mkdir(exist_ok=True)
        model = args.response_model or DEFAULT_AGENT_MODEL
        agent = make_agent(model)
        # Load the model while the panel connects, so the first message is warm.
        agent.warm_up()
        with open_bridge(
            str(data / "extension.sqlite3"),
            language=LocalLanguage(model),
            agent=agent,
        ) as bridge:
            serve(bridge, sys.stdin.buffer, output, BODY_LIMIT)


if __name__ == "__main__":
    main()
