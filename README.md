# Sale Support

**Four AI engineering projects, one direction: from a model benchmark to a local agent team that shops for you.**

![Python](https://img.shields.io/badge/python-3.10%2B-3776ab)
![LangGraph](https://img.shields.io/badge/LangGraph-1.x-1c3c3c)
![Ollama](https://img.shields.io/badge/Ollama-local%20models-555)
![Chrome extension](https://img.shields.io/badge/Chrome-extension-4285f4)

This repository holds the CS496 AI Engineering course projects. Each one builds a piece of
an AI-assisted sales-support system and measures it honestly: a benchmark of models on a
small labelled task, a harness that grades customer-support replies, a citation-first
research service over Tunisian commercial law, and finally **The Specialist**, a team of
local agents that shops the Tunisianet catalog from a Chrome side panel.

## At a glance

| | Project | What it is | Headline result |
| --- | --- | --- | --- |
| 0 | [Sentiment benchmark](project%200/README.md) | Models labelling 75 short texts, scored on exact labels | Qwen2.5 14B (local) 72/75 (96%) |
| 1 | [The Grader](project%201/README.md) | An evaluation harness for customer-support replies, with an LLM judge | 160-item golden set; prompt v3 mean 7.925/8 on the 40 dev items |
| 2 | [The Librarian](project%202/README.md) | Citation-first RAG over the Tunisian Code de commerce | Hybrid retrieval 87.08% macro recall@10 (BM25 83.15%) |
| 3 | [The Specialist](project%203/README.md) | A local multi-agent shopping assistant for Tunisianet | 309/312 checks on 32 shopper messages; bundles 85/85 |

## Project 0 — Sentiment benchmark

**Purpose:** compare local and hosted models on one small, exactly scored task.

The benchmark runs 75 short texts through Ollama, Groq, OpenAI or any OpenAI-compatible
server with one fixed prompt, records every raw answer with latency and token usage, and
scores only exact labels (`positive`, `negative`, `neutral`, `mixed`). The folder also holds
a separate FastAPI product-search API that turns a shopping request into a database query.

| Model | Correct | p50 latency |
| --- | --- | --- |
| Qwen2.5 14B, Ollama | 72 / 75 (96.0%) | 944 ms |
| GPT-OSS 20B, Groq | 69 / 75 (92.0%) | 2 402 ms |
| Llama 3.2 1B, Ollama | 19 / 75 (25.3%) | 2 408 ms |
| TinyLlama 1.1B, Ollama | 0 / 75 (every answer outside the four labels) | 558 ms |

[README](project%200/README.md) · [report (PDF)](project%200/benchmark/report.pdf) ·
[postmortem](project%200/benchmark/postmortem.md) ·
[results](project%200/benchmark/results/summary.csv)

## Project 1 — The Grader

**Purpose:** measure a customer-support reply generator instead of trusting it.

An evaluation harness around a prompted support system: a golden dataset of 160 items
(40 development, 120 held-out test), a labelling rubric, an LLM judge with fixed criterion
scores, bias screening (position and verbosity), prompt comparison, and cost and latency per
run. Errors are recorded, never dropped, and every run keeps its prompt and dataset hashes.

| Prompt version | Mean score (/8), 40 dev items | Full marks |
| --- | --- | --- |
| v1 | 7.850 | 38 / 40 |
| v2 | 7.875 | 39 / 40 |
| v3 | 7.925 | 38 / 40 |

Judge agreement on the seeded reference labels: 86.25% exact, 100% within one point. The
held-out test run and independent human labels for generated replies are still pending, as
the report states.

[README](project%201/README.md) · [report](project%201/report.md) ·
[postmortem](project%201/postmortem.md)

## Project 2 — The Librarian

**Purpose:** answer questions from a legal corpus with exact citations, or abstain.

A research service over the French 2024 IORT edition of the Tunisian Code de commerce:
584 article records, article-level indexing, BM25, multilingual vector and hybrid retrieval
with reciprocal-rank fusion, a FastAPI `/ask` endpoint, and a pixel-art library interface
in French. Every answer cites the article and the exact passage it rests on.

- 109 evaluation questions: 89 answerable, 20 unanswerable.
- At k = 10, hybrid retrieval reaches **87.08%** macro recall against **83.15%** for BM25.
- Generation is reported with its limits: lexical F1 is a proxy, and the evaluation found
  unsupported answers and false abstentions. It is a research tool, not legal advice.

[README](project%202/README.md) · [design](project%202/design.md) ·
[postmortem](project%202/postmortem.md)

## Project 3 — The Specialist

**Purpose:** a shopping assistant that only says what the store's pages say.

A Chrome side panel backed by a LangGraph team on your own machine: a **Planner** splits the
request into parts, a **Researcher** searches Tunisianet for each part through the browser,
an **Optimizer** picks the best set within the budget in code, a **Writer** answers in a few
lines with a linked card per pick, and a **Critic** checks the draft before it is sent. It
speaks English, French and Darija, reads and changes the cart, and can fill the checkout up
to **Place order**. A control room replays each turn agent by agent, with time travel over
every checkpoint and the optimizer's Pareto chart.

| Check (sample store, 0.14.1) | Result |
| --- | --- |
| All 32 shopper messages | 309 / 312 |
| Bundles under one budget | 85 / 85 |
| Core turns, run twice | 66 / 67 and 66 / 67 |
| Critic on wrong / right drafts | 15 / 15 caught, 0 / 10 false alarms |
| Planner alone | 115 / 120 |

[README](project%203/README.md) · single-agent version: `git checkout v0.10.1-single`

## Repository layout

```text
sale-support/
├── project 0/        sentiment benchmark (benchmark/) and product-search API (main.py)
├── project 1/        The Grader: harness, judge, prompts, data, results, report
├── project 2/        The Librarian: corpus, retrieval, API, evaluation, Docker image
├── project 3/        The Specialist: agent team backend and Chrome extension
└── requirements.txt  packages for the Project 0 product-search API
```

## Quick start

Each project has its own setup; start from its README.

- **Project 0:** `pip install -r requirements.txt -r "project 0/benchmark/requirements.txt"`, then
  run a model with `project 0/benchmark/src/run.py`. See the [Project 0 README](project%200/README.md).
- **Project 1:** standard library only. From `project 1`, `python -m harness validate --dataset data/dev.jsonl --check-prompts`.
  See the [Project 1 README](project%201/README.md).
- **Project 2:** Python 3.11+, Ollama with `qwen3.5:9b`, then the `uvicorn` command in the
  [Project 2 README](project%202/README.md); open `http://127.0.0.1:8002`.
- **Project 3:** Windows, Chrome and Ollama with `qwen3.5:9b`. From `project 3`, run
  `powershell.exe -NoProfile -ExecutionPolicy RemoteSigned -File .\Install-Specialist.ps1`, then load `project 3/chrome-extension` unpacked in
  `chrome://extensions` and select **Connect** in the side panel. See the
  [Project 3 README](project%203/README.md).
