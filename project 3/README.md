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

## How the assistant works (0.14.1-phase5)

**The agent team.** Every model turn enters a parent LangGraph graph in
`specialist_agent/team.py`: planner → dispatch → researcher → optimizer → writer → critic.
Its state (`TeamState`) carries the request, locale, history, objectives, path, findings,
bundle, pareto, verdicts, fixes left, reply and picks next to the researcher's own state.
Each of the five agents is a node of its own. The researcher is the loop described below, run as a subgraph, so
its page reads still pause the turn and its checkpoints sit under the team's thread in the
same SQLite saver (the technical view steps through every research run). Every trace event
names the agent that wrote it (`agent`), and the trace also carries the team's own graph and
the findings (`team`).

**The optimizer** (`specialist_agent/optimizer.py`, code, no model call) weighs every product
each part's research found: what it misses of the part's must-haves, the shortfall on a missed
number (16 GB is nearer a 32 GB ask than 8 GB; a missed model number such as an RTX 3050 counts
in full, so a laptop that keeps the asked-for card comes before one that swaps it), then the
part's budget. It combines the best few per part exactly, keeps the set within the total budget
and records each part's Pareto set (price against must-haves met) for the technical view.

**The critic** (`specialist_agent/critic.py`) checks the reply before it is sent. In code: each
part names a product that meets every must-have and budget, or one of the closest when none
does (and the picks fit in the total budget when a set does); every measured spec the reply
states beside a product is on that product's pages. Then at most one model call per turn, only
where code cannot settle it (several parts, a part that goes with another product or the cart,
a spec or word the code could not find on the product's own pages): is every claim about a
product in that product's own evidence, and does each pick suit the request? Problems go back
to the writer once as a critic note, and it rewrites from the same conversation (a turn
whose reply a research run wrote goes back to the researcher instead); the fixed reply is accepted. `python -m
specialist_agent.critic_check` feeds the critic 15 deliberately wrong drafts and 5 right ones.
**The writer** (`specialist_agent/writer.py`) is the model call that writes the reply, now a
node of its own and no extra call: it sees each part's pick as the optimizer ranked it (what
it lacks, the alternatives, the set's total) and writes one short reply (about 70 words) under
the answer check (every part answered, prices read or exact sums of read prices, the
shopper's language, no ids). Cards, links and photos come from the assistant's finish step.
When the model asks for pages instead of writing, a research run writes the reply. The reply
never shows the plan's structure: a part label leading a sentence ("For Part 1:") is removed in
code, and one left inside a sentence, or an agent's name, sends the draft back. Each pick the
optimizer settled on gets its card (link and photo); a name several variants share ("MSI Cyborg 15
A13U" in each RAM size) names the variant whose other words the reply says, else the team's pick.

**The technical view** draws a team turn agent by agent: the flow graph has the planner, one
researcher box per objective, the optimizer, the writer and the critic (dispatch and collect
as routing dots), with how often each move was taken; the timeline has one lane per agent; the
scrubber walks every saved checkpoint, a research run's own steps (think, act, …) shown inside
its objective's box. The inspector shows the selected step and what its agent took in and gave
out, and for the optimizer a Pareto chart per part: price against must-haves missed, the front
and the pick. Older single-loop turns keep the loop view.

**One research run per part.** A request with one objective (or none) takes the fast path:
one research run on the whole message. With several objectives, dispatch runs the researcher
once per objective, with only that objective in its prompt (its need, must-haves, budget, what
it goes with, the cart read when it depends on the cart) and a fresh loop: its own messages,
steps, answer check and products seen. Each part ends with a short note, and `collect` keeps
that part's findings apart (`findings[o1]`: products with read prices, stock and whether the
page was read, near misses with what they lack, the picks, the steps). While the model works
on a part, the browser loads the next part's first search, and the extension keeps that page
for its read (once, within a minute). The writer then writes the one reply from every
part's findings. Research events of a part name their objective (`objective`), and Stop
ends the whole turn, not only the part.
**The planner** (`specialist_agent/planner.py`) is one model call before any research. It
uses the research steps' own system prompt and tool list, so Ollama's cached prompt prefix
serves both, and answers through the `plan` tool: objectives, one per product to find or
question to answer, each with need, category (French catalog words, or a store category the
chat has already listed), budget, must-haves, nice-to-haves and the product it goes with.
Code then picks the path: one objective is the fast path, several the full path. A budget is kept only when the shopper wrote
it (the model's "699" for "under 700" is read as 700), or as a share that fits a total the
shopper gave. Each objective also has a kind (find, cart or other): every find objective with a category
starts with a search built in code from the plan (its category words, its budget as the price
limit with the closest prices first, its part number so its must specs are checked), so the
research model's first call already sees results. A model that answers the planner with
research calls instead (a cart read) is
asked once more for the plan, and its calls run as the first research step, at no model
step of their own. A planner question with no objective is the reply, with nothing
searched; a plan with no objective and no question has the researcher ask the shopper in one
answer step. An objective can depend on the cart (`from_cart`): the cart is read first, then
its search runs, so a cart read never replaces the product it is for. Measured specs written
only in an objective's need ("144 Hz monitor") join its must-haves. Two products folded
into one objective are asked about once, with only the plan tool: when the planner counts
more products to buy than it gave find objectives, or when the shopper wants something along
with an item ("with its …", "avec son …", "m3ah …") that no objective of its own names. A
failed answer keeps the first plan.

Each shopper message's research runs as a LangGraph loop in `specialist_agent/assistant.py`. The local
model (Ollama, `qwen3.5:9b` by default, or `SPECIALIST_MODEL`) decides every step by calling
tools, and each tool reads a real Tunisianet page through the extension. The loop has four
roles, each with its own trace entries:

- **Plan.** The planner's plan reaches the loop as if the loop had written it: a `plan` call
  and its "Plan saved" summary follow the shopper's message. The research tools have no plan
  field; a research step that plans again is told the plan stands. The latest message is
  planned on its own; earlier turns are context only.
- **Search.** `search_products(query, require, max_price_tnd, min_price_tnd, sort, page)`,
  `open_category(category, ...)`, `open_product(product)` and `read_cart()`. Search mechanics
  run in code with no model call: an empty search is retried with simpler words ("rtx3050"
  to "rtx 3050", then without the specs, then shorter), then with the closest store category,
  and the dropped specs become filters. `require` reads every result page and keeps only
  products whose title or summary has every term, so sort order and page 1 no longer hide
  products. A number in a term is a minimum ("144 Hz" is met by 165 Hz, "32 Go" by 64 Go)
  unless it says "exactly"; a number many times larger in the same unit is another spec
  (512 Go of storage does not meet "32 Go"). When nothing matches, the closest products
  come back with what each misses. With a price range the site did not apply, result pages
  are read until in-budget products show up. Alternatives written in a query ("18W|20W")
  become a filter, and an accessory search first reads the cart product it is for. A search
  names the plan part it is for (`part`, or the plan's only part); without its own `require`,
  that part's checkable must specs (a number with its unit, a model number such as "RTX 3050")
  are required, so a part's hard specs are checked even when the model leaves them out.
- **Check.** Each kept product is labelled as a match or with the terms it misses; the model
  opens the best candidates for their full specs.
- **Write.** `answer(message, picks, open_cart)` with picks per part. An answer gate sends the
  reply back once when a planned part is missing, a price was not on a page read, the reply
  guesses a spec, it reports a cart change no cart tool made, it still announces research ("I'll search the monitor separately"), or the
  language is wrong. A part counts as answered only in a sentence that names a product or says
  none fits; merely naming the part ("for a monitor, I need to search") does not. A model that
  repeats a call whose result it already has is, after the second repeat, offered only `answer`.
  Product ids in the text are removed in code, without a rewrite, and an
  unread price still turns the reply into a plain summary. A reply cut off by the model is
  rewritten, never sent half written. Cards show only products the reply names: two words
  no other product title has, or two title words in a row with one of them unique ("Dell
  G15", "Lenovo LOQ"); shared words such as "MSI", "i5" or "Lightning" name nothing. Cards
  are never stale and never the phone or product an accessory is for.
- **Cart.** `read_cart()`, and `add_to_cart(products, quantity)` / `remove_from_cart(products)`
  only when the shopper asks ("add the one you suggested": the last answer's products are in
  the context). The extension makes the change in a Tunisianet tab the way the store's own
  buttons do (the product page's add-to-cart form, the cart page's remove link), reports each
  product as done or why not (for example out of stock), and reads the cart again; the reply
  names what changed and the new total. Offers to add or to check out that nobody asked for
  are removed from replies.

For speed, the system prompt and the tool list are the same on every model call, so Ollama
reuses their cached prefix across messages. What changes per message (earlier chat, products
seen, the cart, the language to answer in) is a separate context message after the system
prompt, fixed when the turn starts. Replies are kept to about 90 plain words, because writing is the slow part: each model
step in the trace shows how many tokens it read and wrote and how long each took.

Guards stay in code: the model opens only products and categories the site showed it, and
an identical tool call twice in one message reads nothing new. There is no page budget and
no output cap; a 40-step guard only stops a model that loops. Product pages queued in the
same step are loaded by the browser in parallel. The earlier rule pipeline
(`conversation.py`) answers only when Ollama is not running; the panel shows
"Connected · AI" or "Connected · basic", and the button's tooltip gives the model status and
the backend build, which every trace also records.

To replay shopper messages without a browser: `python -m specialist_agent.agent_check`
(`--repeat 2` to run twice; `--only` takes scenario ids or tags, for example `--only core`,
`--only darija bundle` or `--only n8`, and brings the earlier turns a follow-up needs). It runs
32 messages against sample pages built like Tunisianet's (strict search, 6 results a page, a
phone page without its port, a cart with delivery, 27 departments from laptops to coffee
machines, routers and office chairs). The 7 `core` turns are the judged runs; the 25
`broad` ones spread over categories, English, French and Tunisian Darija in Latin letters,
single asks, bundles under one total budget, vague asks, asks that need a question back,
typos, follow-ups and cart reads, adds and removes. Each turn is scored on general checks:
answered by the model, no cut-off, prices read, no ids, right language, planned, a fitting
product named for every part (or none-fits said, with the closest named), the first pick per
part within its budget and the picks within the total, no guessed specs, under 60 s. The last
lines give the score per tag, the failed checks with their turns, and p50/p95 seconds.
`python -m specialist_agent.plan_check` scores the planner alone on 30 other requests
(objective count, budget, must-haves, a question when needed).
Settings: `SPECIALIST_MODEL_TIMEOUT` (seconds per model step, default 300),
`SPECIALIST_MODEL_CONTEXT` (default 16384 tokens, which still runs 100% on an 8 GB GPU; set
8192 on a smaller one, old tool results are shortened when the window fills), `SPECIALIST_MODEL_MAX_TOKENS` (no cap by
default) and `SPECIALIST_KEEP_ALIVE` (default `-1m`: the model stays loaded).
`SPECIALIST_TOOL_MODEL` (off by default) names a smaller model for steps that only pick a
tool; the main model still writes every reply. On an 8 GB GPU the two models do not fit
together (`qwen3.5:9b` 6.0 GB + `qwen3.5:4b` 3.6 GB), Ollama swaps them on almost every
step, and turns were slower (65 s against 41 s), so it stays off. When Ollama cannot parse
a tool call the model wrote, the step is asked once more.

## The panel

The side panel is one conversation stream, like a chat app: the reply is plain text on the page, the shopper's message a subtle bubble, and there are no tabs or boxes. The header has the status dot, a live cart pill ("3 · 5 420 DT") that opens a small cart popover with **Buy it for me**, a new-chat button and the **Control room** button. `turn-flow.js` runs one chat turn at a
time: the message shows at once, Send is replaced by Stop, and the turn pauses whenever the
backend needs a page read. Stop cancels the whole turn on the backend
(`POST /v1/turns/<id>/cancel`); after the panel reopens, a turn is resumed only if
`GET /v1/turns/<id>` says it is still running. A new message never carries a case id, the
Trace tab lists turns only, and the cart is read when its tab opens, when the store
announces a change, after a turn that may have changed it and on Refresh, never on a timer. A chat idle for two hours stays readable but the next message
starts fresh. While a turn runs, its steps appear in plain words from the turn's events and
fold into "Worked for 24 s, 7 steps" when it ends. `chat-format.js` renders bold, lists, line
breaks and store links by building DOM nodes (never `innerHTML`); product cards show the
store photo, price and stock, with the page evidence under one "Sources (n)" line.
Every product name in a reply links to its page: a run of words from one card's title that
holds a word no other card has ("MSI Thin GF63", "Dell G15"); words all cards share name
nothing. The photo, price and stock of a product go right under the line that first names
it, and only products the reply does not name keep a card.

The reply is complete (it passed the answer gate) before it shows, and `typewriter.js`
then reveals it as if typed: quick for short replies, never more than about two seconds,
with the cards rising in after it. While a turn runs, one line says what the agent is doing
("Reading Tunisianet…", "Comparing what I found…") and a shimmer stands in for the reply.

The cart updates by itself: on Tunisianet pages `cart-watch.js` listens to the store's own
`updateCart` event (add, remove, quantity) and `cart-relay.js` tells the panel, which reads
the cart again and shows a short "Cart updated" note. Refresh stays as a backup.

**Buy it for me.** The Cart tab keeps delivery details the shopper saves once (only in this
browser). The agent rechecks the cart, opens Tunisianet's checkout and, in `checkout.js`,
fills each step (contact details, address, delivery), pressing each step's Continue. It
stops at payment and shows a review: address, delivery, total and the payment methods the
page offers. Nothing is ordered until the shopper picks a method and presses **Place
order**; the terms boxes are ticked only with the consent saved with the details. For card
payment the bank's secure page opens next and the shopper types the card details there:
the agent never asks for or types them. When a step needs something the agent does not
have, it says what and waits for **Continue**.

While the agent works, one grey line says what it is doing ("Searching Tunisianet for…"),
and a finished turn folds into a quiet "Worked for 24 s · 7 steps" line that opens into a
plain list. Each product the reply names is a link with a small photo and a "2 799 DT · In
stock" line; products it does not name are a short plain list.

**On the page.** When an answer ends and the active tab is a Tunisianet listing or search,
`page-marks.js` dims the product tiles that are not among the answer's products and pins
"Best pick" / "Alt" badges on the ones that are, matched by product id or URL, never by name.
"Show on page" beside a product scrolls to its tile and pulses it. It only adds a style and
badges: it never clicks or changes anything on the site, and it clears on the next message,
on navigation, or with "Clear highlights".

**Control room.** A full-page view (`control.html`) plays the current or last turn as a pixel
shop: a robot walks from the desk (model steps) to the shelves (each search or page read, as a
labelled box), the basket (products that passed drop in, near misses bounce out with what they
lack) and the register (the reply prints as a receipt). The shopping list on the wall ticks
each planned part when the reply goes out, and the robot scratches its head when the answer
gate sends a reply back. Every beat is a recorded event (`story.js`), never an invented one;
while a turn runs, new events are read every 1.5 s. Under the map: a 4× replay, the funnel
(searched → matched → read → picked) and the time split (model time against pages and tools).
Sprites are drawn as code (`pixel-art.js`): no images or fonts are downloaded.

**Technical view** (in the control room) is a flat dashboard in the style of a profiler,
built from the turn's trace (`dashboard.js` for the data, `dash-view.js` for the drawing):

- the LangGraph loop (Think, Act, Read page, Finish) with curved edges; each edge's thickness
  and count show how often the run took it, each node its total time, tinted warmer the more
  time it took;
- a timeline with lanes for Model, Browser pages, Tools and Answer check, every step a bar
  as long as it took (a reply the gate sent back is red), hover for seconds and tokens, and
  a band where pages loaded while the model worked;
- an inspector: for a model step the exact tool calls and arguments with tokens and time,
  for a search the query, pages, kept products and near misses with what each lacks, for a
  product page its price, stock and specs, for the answer check why it sent the reply back,
  and what the checkpoint changed in the LangGraph state;
- a checkpoint scrubber over LangGraph's saved checkpoints with 1× and 4× replay: the graph's
  dot, the timeline cursor and the inspector move together;
- a decision tree: request → planned parts → searches → products considered, the rejected
  greyed with what they lack and the picks highlighted with their evidence;
- Export JSON of the turn.

Each event now records when it ended (`at`, ms since the turn began) and a `detail`: tool
calls with their arguments, and tokens per model step when Ollama reports them; each
checkpoint records what it changed. Turns recorded before 0.10.1 still open, with times
estimated from durations, and the view says so.

## Check the application

Run `python -m pip install -r requirements-dev.txt`, `python -m pytest -q`, and
`node --test tests/test_extension_worker.mjs tests/test_panel.mjs tests/test_views.mjs` from this directory.

## Team briefs

Each person owns a work package, its focused checks, and a segment of the shared demo.

| Person | Responsibility | Role brief |
| --- | --- | --- |
| 1 | Planner and workflow orchestration | [Person 1 brief](docs/team/person-1.md) |
| 2 | Researcher and Tunisianet integration | [Person 2 brief](docs/team/person-2.md) |
| 3 | Optimizer, Writer, and Critic | [Person 3 brief](docs/team/person-3.md) |
| 4 | Chrome experience and observability | [Person 4 brief](docs/team/person-4.md) |

For the shared demo, use one multi-item shopping request with a single total budget. Follow the plan, the evidence for each objective, the checked recommendation, and the same turn in the Control room.

The [November 16 team brief](docs/monday-2026-11-16/README.md) documents the earlier MYTEK and sandbox design. The previous implementation is on the local branch `project3-before-rewrite` at `5087c3c`, with its handoffs and release guide.
