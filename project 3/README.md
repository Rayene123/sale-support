# Project 3 — The Specialist rewrite

The Specialist is a Chrome side-panel assistant for the Tunisianet catalog. A single
LangGraph workflow coordinates product searches, verified answers, cart reads, and
checkout review. The local language model interprets requests and chooses how to present
verified answers. The native host starts from Chrome.

## Run on Windows

1. Open PowerShell in this directory and run:
   `powershell.exe -NoProfile -ExecutionPolicy RemoteSigned -File .\Install-Specialist.ps1`
2. Open `chrome://extensions`, enable Developer mode, and load or reload the
   [chrome-extension](chrome-extension/) folder.
3. Open The Specialist and select **Connect**. Try “Find me a laptop under two thousand
   dinars” and open **View trace** to follow the catalog checks.

The default local model is `qwen3.5:9b`. Start Ollama to use it. Pass
`-ResponseModel <installed-model>` to the installer to select another local model.
Built-in request parsing handles supported shopping phrases when Ollama is unavailable.

## Check the application

Run `python -m pip install -r requirements-dev.txt`, `python -m pytest -q`, and
`node --test tests/test_extension_worker.mjs` from this directory.

## Team briefs

Start with the four role briefs and the shared requirements and contracts in the [November 16 team brief](docs/monday-2026-11-16/README.md).

| Person | Responsibility | Role brief |
| --- | --- | --- |
| 1 | Coordinator, case state, approval, and recovery | [Agent loop and safety](docs/monday-2026-11-16/docs/person-1-agent-loop-and-safety.md) |
| 2 | Product research, tool contracts, and sandbox | [Product tools and sandbox](docs/monday-2026-11-16/docs/person-2-tools-and-sandbox.md) |
| 3 | Verification, evaluation, and threat model | [Verification and evaluation](docs/monday-2026-11-16/docs/person-3-evaluation-and-threat-model.md) |
| 4 | Integration, observability, and delivery | [Observability and release](docs/monday-2026-11-16/docs/person-4-observability-cli-and-release.md) |

The previous implementation is saved in the `sale-support-person3-audit` checkout on `project3-before-rewrite` at `5087c3c`. The [archived handoffs](docs/archive/) and [Person 4 release guide](docs/person-4-release.md) describe that implementation.
