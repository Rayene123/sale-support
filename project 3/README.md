# The Specialist

**A team of local AI agents that shops Tunisianet for you, from a Chrome side panel.**

![Version](https://img.shields.io/badge/version-0.15.0-4f46e5)
![Platform](https://img.shields.io/badge/platform-Windows-0078d4)
![Python](https://img.shields.io/badge/python-3.10%2B-3776ab)
![LangGraph](https://img.shields.io/badge/LangGraph-1.x-1c3c3c)
![Model](https://img.shields.io/badge/model-qwen3.5%3A9b%20via%20Ollama-555)

## What it does

Ask in English, French or Tunisian Darija for what you want: *"a security camera under
300 DT and a gaming laptop with 32 GB of RAM and an RTX 3050 under 6000 DT"*. The Specialist
splits the request into parts, searches the real Tunisianet catalog for each one through
your own browser, weighs every product it found against your must-haves and budget, and
answers in a few lines with a linked card (photo, price, stock) for each pick. Every price
in a reply was read on a store page in this conversation. When nothing fits, it says so
and names the closest product with what it lacks. It can read and change your cart, and
**Buy it for me** fills Tunisianet's checkout and stops before **Place order**.

Everything runs on your machine: a local model in Ollama, a LangGraph backend started by
Chrome, and the extension that reads the store's pages.

## How it works

```mermaid
flowchart LR
    S([Shopper message]) --> P["Planner<br/><i>model</i>"]
    P -->|one part per product| D{{dispatch}}
    subgraph R ["Researcher, one run per part"]
        direction TB
        T["think<br/><i>model</i>"] --> A["act<br/><i>tools</i>"]
        A --> C["collect<br/><i>page read</i>"]
        C --> T
    end
    D --> R
    R -->|findings| D
    D --> O["Optimizer<br/><i>code</i>"]
    O -->|picks, Pareto set| W["Writer<br/><i>model</i>"]
    W --> K["Critic<br/><i>model flags, code confirms</i>"]
    K -->|one rewrite| W
    K --> Y([Reply with cards])
    C -. reads pages .-> B[("Tunisianet in Chrome<br/>search, product, cart, checkout")]
```

The team is a LangGraph graph (`specialist_agent/team.py`) with a SQLite checkpoint saver.
Each research run is the researcher subgraph (`think → act → collect`), so a page read
pauses the turn until the browser returns it, and every step is saved for time travel.
While the model works on one part, the browser already loads the next part's first search.
The cart and checkout are tools the researcher calls only when the shopper asks.

| Agent | Runs on | What it does |
| --- | --- | --- |
| **Planner** | model, one call | Turns the message into parts: what to find, category words, budget, must-haves, what it goes with. One part per product to buy; an item wanted along with another ("with its ink", "avec son encre") gets its own part. |
| **Researcher** | model + code, per part | Searches the store from the plan, retries simpler words, opens the closest category, reads result pages and product pages, and keeps each part's findings apart. |
| **Optimizer** | code, no model | Ranks every product found by must-haves missed, how far off a missed number is, kind and fit, then budget; picks the best set within the total budget and records each part's Pareto front. |
| **Writer** | model, one call | Writes the short reply from the picks, in the shopper's language, under the answer check: every part answered, prices read, no ids, no plan labels. |
| **Critic** | code + at most one model call | Checks the draft before it is sent. The model may flag a claim; only flags the code confirms on the product's own pages count. One rewrite at most. |

## Features

- **Bundles under one budget**: several products in one message, picked together within the total.
- **Read-only prices**: a price in a reply must appear on a page read in this message (or be the exact sum of two or three of them).
- **Honest closest matches**: when nothing meets every must-have, the reply says so and names the closest with what it lacks.
- **English, French and Darija** (Latin letters), answered in the shopper's language.
- **Linked cards**: each pick is a link with its store photo, price and stock; "Show on page" marks it on an open Tunisianet listing.
- **Cart and checkout**: read, add and remove on request; **Buy it for me** fills contact, address and delivery, then shows a review and waits for you to choose payment and press **Place order**. Card details are typed only on the bank's own page.
- **Control room**: a pixel-art replay of the turn, and a **technical view**: a live graph where the agents are stars and every product seen is a dot. Researchers pull in the dots in budget and throw the rest away, the optimizer gathers the finalists and lights its picks, and a critic catch sends a red stream back to the writer. Agent lanes at the bottom scrub through the turn, and clicking any agent, part or product grows its decision tree (over budget, lacks a must-have, picked or not).

## Requirements

| | |
| --- | --- |
| OS | Windows 10 or 11 (the Chrome host is built with the .NET Framework compiler that ships with Windows) |
| Browser | Google Chrome 116 or later |
| Model | [Ollama](https://ollama.com) with `qwen3.5:9b` (about 6 GB; runs fully on an 8 GB GPU) |
| Python | 3.10 or later on `PATH` (tested on 3.12); packages in [`requirements.txt`](requirements.txt) |
| Node.js | only to run the extension tests |

## Install and run

1. Pull the model and keep Ollama running:

   ```powershell
   ollama pull qwen3.5:9b
   ```

2. From this folder, install the backend. It creates `.venv`, installs the requirements,
   builds the Chrome host, checks that the backend starts, and registers it with Chrome:

   ```powershell
   powershell.exe -NoProfile -ExecutionPolicy RemoteSigned -File .\Install-Specialist.ps1
   ```

   Add `-ResponseModel <installed-model>` to use another Ollama model.

3. Open `chrome://extensions`, turn on **Developer mode**, select **Load unpacked** and choose
   the [`chrome-extension`](chrome-extension/) folder. After an update, press **Reload** on
   the extension card instead.

4. Open The Specialist side panel and select **Connect**. Chrome starts the backend itself.
   Try *"une imprimante wifi avec son encre, budget 800 DT en tout"*.

`start-specialist.pyw` runs the same backend as a standalone local service on
`http://127.0.0.1:8767` (log in `.specialist/service.log`), for running it outside Chrome.
Without Ollama, built-in request parsing still answers the shopping phrases it supports.

### Settings

| Variable | Default | Effect |
| --- | --- | --- |
| `SPECIALIST_MODEL` | `qwen3.5:9b` | Ollama model for every step |
| `SPECIALIST_MODEL_CONTEXT` | `16384` | context window; use `8192` on a smaller GPU |
| `SPECIALIST_MODEL_TIMEOUT` | `300` | seconds per model step |
| `SPECIALIST_KEEP_ALIVE` | `-1m` | keeps the model loaded |
| `SPECIALIST_TOOL_MODEL` | off | a smaller model for steps that only pick a tool |

## Tests and checks

Run these from this folder, with the environment the installer set up (`.\.venv\Scripts\python.exe`).

```powershell
python -m pip install -r requirements-dev.txt
python -m pytest -q
node --test tests/test_extension_worker.mjs tests/test_panel.mjs tests/test_views.mjs tests/capture_journey.mjs
```

The live checks run the real model (Ollama must be running) against sample pages built like
Tunisianet's: strict search, six results a page, 27 departments, a cart with delivery.

```powershell
python -m specialist_agent.agent_check                       # all 32 shopper messages
python -m specialist_agent.agent_check --only core --repeat 2 # the 7 judged turns, twice
python -m specialist_agent.agent_check --only bundle          # by tag: core, broad, bundle, darija, fr, en, cart, ...
python -m specialist_agent.agent_check --only n17             # one scenario, with any turn it follows
python -m specialist_agent.plan_check                         # the Planner alone, 38 requests
python -m specialist_agent.critic_check                       # the Critic on 15 wrong and 10 right drafts
```

Each `agent_check` turn is scored on general checks: answered by the model, prices read,
no product ids, right language, planned, a fitting product named for every part (or "none
fits" with the closest), picks within each budget and the total, no guessed specs, under 60 s.

## Results

Version 0.14.1 on the sample store, `qwen3.5:9b` on an RTX 4060 laptop GPU (8 GB). The GPU
reported a power limit of 93 to 105 W and drew about 67 W (median) while working.

| Check | Result |
| --- | --- |
| `agent_check`, all 32 messages | **309 / 312** checks |
| `agent_check --only bundle` | **85 / 85** |
| `agent_check --only core --repeat 2` | **66 / 67** and **66 / 67** |
| `critic_check` | **15 / 15** wrong drafts caught, **0 / 10** false alarms |
| `plan_check` | **115 / 120** |
| Turn time | median 7.1 s, slowest 32.5 s on the full run; no turn over 60 s |

These numbers come from the sample store, not the live site: real Tunisianet titles,
prices and stock change, and timings depend on the GPU and its power limit.

## Project layout

```text
project 3/
├── Install-Specialist.ps1    install: Python env, Chrome host, registration
├── start-specialist.pyw      optional standalone backend service
├── specialist-host.cs        the small native host Chrome starts
├── requirements.txt
├── specialist_agent/
│   ├── team.py               the team graph: planner, dispatch, researcher, collect, optimizer, writer, critic
│   ├── planner.py            the Planner
│   ├── assistant.py          the Researcher loop, its tools and the answer check
│   ├── optimizer.py          exact picks and Pareto sets
│   ├── writer.py             the Writer
│   ├── critic.py             the Critic
│   ├── tunisianet.py         reading store pages
│   ├── local_api.py          the local bridge the extension talks to
│   └── agent_check.py, plan_check.py, critic_check.py
├── chrome-extension/
│   ├── panel.*               the side panel (chat, cards, cart, Buy it for me)
│   ├── control.*             the control room and technical view
│   ├── dashboard.js          trace data (times, parts, Pareto, checkpoints)
│   ├── live-data.js          the live graph's data and decision trees
│   ├── live-view.js          the live graph (technical view) drawing
│   └── checkout.js, retailer.js, page-marks.js, ...
└── tests/                    pytest suites and Node tests
```

## Team

Each person owns a work package, its focused checks, and a segment of the shared demo.

| Person | Responsibility | Role brief |
| --- | --- | --- |
| 1 | Planner and workflow orchestration | [Person 1 brief](docs/team/person-1.md) |
| 2 | Researcher and Tunisianet integration | [Person 2 brief](docs/team/person-2.md) |
| 3 | Optimizer, Writer, and Critic | [Person 3 brief](docs/team/person-3.md) |
| 4 | Chrome experience and observability | [Person 4 brief](docs/team/person-4.md) |

For the shared demo, use one multi-item shopping request with a single total budget. Follow the plan, the evidence for each objective, the checked recommendation, and the same turn in the Control room.

The [November 16 team brief](docs/monday-2026-11-16/README.md) documents the earlier MYTEK and sandbox design. The previous implementation is on the local branch `project3-before-rewrite` at `5087c3c`, with its handoffs and release guide.

## Single-agent version

The earlier single-agent Specialist (0.9.1, one LangGraph loop) is kept under a tag:

```powershell
git checkout v0.10.1-single
```

Despite its name, that tag holds the 0.9.1 single agent that was on `master` before the
multi-agent version.
