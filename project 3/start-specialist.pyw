"""Windows task entry point for the local LangGraph bridge."""

import argparse
import sys
import traceback
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--sqlite-path", type=Path)
    args = parser.parse_args()
    project = Path(__file__).resolve().parent
    data = project / ".specialist"
    data.mkdir(exist_ok=True)
    log_path = data / "service.log"
    if log_path.exists() and log_path.stat().st_size > 1_000_000:
        log_path.replace(data / "service.previous.log")

    if args.sqlite_path:
        sys.path.append(str(args.sqlite_path))
    sys.argv = [str(project / "specialist_agent" / "local_api.py"), "--data-dir", str(data)]
    with log_path.open("a", encoding="utf-8", buffering=1) as log:
        with redirect_stdout(log), redirect_stderr(log):
            try:
                from specialist_agent.local_api import main as serve

                serve()
            except Exception:
                traceback.print_exc()
                return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
