"""The Optimizer: exact choice of the products to recommend, in code.

For each objective, every product its research found is a candidate with
what it misses of the objective's must-haves. Candidates are ranked: fewest
missed must-haves, then the smallest shortfall on the missed ones (16 GB is
nearer a 32 GB ask than 8 GB; a missed model number such as "RTX 3050" counts
as a full miss, so a laptop that keeps the asked-for card but has less RAM
comes before one that swaps the card), then within the objective's budget
before over it, then closest to the budget (or cheapest without one).

The best few per objective are combined exactly (every combination): a set
is feasible when each pick meets its must-haves and budget and the picks
together stay within the total budget. The best feasible set is chosen;
with none feasible, the closest set, with what each pick lacks. Each
objective also gets its Pareto set (price against must-haves met) for the
technical view. No model call.
"""

import re
from itertools import product

from .assistant import _shortfall, amounts_in, checkable_specs, spec_text, split_specs, term_met
from .tunisianet import _price as store_price

# Candidates per objective that enter the exact combination.
SHORTLIST = 4
# Alternatives kept beside each pick.
ALTERNATIVES = 2


def must_terms(must) -> list[str]:
    """The must-haves a product's title and summary can be checked against:
    measured specs and model numbers ("32 go", "rtx 3050"), and plain words
    with no number ("wifi", "No Frost", "Samsung")."""
    terms = list(checkable_specs(must))
    for item in must or ():
        text = " ".join(str(item).split())
        if text and not re.search(r"\d", text) and not split_specs(text)[1]:
            terms.append(text)
    return list(dict.fromkeys(terms))[:8]


def _millimes(value):
    """A price as the store writes it ("2 799,000 DT", "2 799 DT"), in millimes."""
    if isinstance(value, int):
        return value
    text = str(value or "").strip()
    price = store_price(text) if text else None
    if price is None:
        found = amounts_in(text)
        price = min(found) if len(found) == 1 else None
    return price


# How many of each objective's ranked products the trace keeps for the chart.
WEIGHED = 16


def candidate(row: dict, terms: list[str], budget_tnd=None) -> dict:
    """One product as the optimizer weighs it."""
    text = f"{row.get('title', '')} {row.get('summary', '')}"
    misses = [term for term in terms if not term_met(term, text)]
    haystack = f" {spec_text(text)} "
    price = _millimes(row.get("price"))
    budget = int(budget_tnd * 1000) if budget_tnd else None
    return {
        "id": str(row["id"]),
        "title": row.get("title"),
        "price": price,
        "summary": row.get("summary"),
        "misses": misses,
        "shortfall": round(sum(_shortfall(term, haystack) for term in misses), 3),
        "over": max(0, price - budget) if budget is not None and price is not None else 0,
        "read": bool(row.get("read")),
    }


def _key(item: dict, budget_tnd=None):
    price = item["price"]
    if price is None:
        distance = float("inf")
    elif budget_tnd:
        distance = abs(int(budget_tnd * 1000) - price)
    else:
        distance = price
    return (len(item["misses"]), item["shortfall"], item["over"] > 0, item["over"], distance, item["id"])


_WORDS = re.compile(r"[a-z][a-z0-9]{2,}")
_FOR = re.compile(r"(?i)\b(?:pour|compatible(?:\s+avec)?|for)\s+([^,;.()\n]{2,40})")
_PLAIN = {"smartphone", "telephone", "phone", "the", "les", "votre", "your", "tous", "all", "avec", "with", "gamer", "gaming"}


def _words(text) -> set[str]:
    return set(_WORDS.findall(spec_text(text or ""))) - _PLAIN


def rank(rows: list[dict], must, budget_tnd=None, kind=None, fits=None) -> list[dict]:
    """Candidates best first, each with what it misses.

    `kind` is the objective's catalog words: when some candidates' titles
    share a word with it, the others are another kind of product (a
    controller found by a console search) and miss it. `fits` are the words
    of what the objective must fit: a candidate whose page says what it is for
    ("pour iPhone", "Compatible Samsung Galaxy A35") with none of those words
    misses the fit.
    """
    terms = must_terms(must)
    seen, items = set(), []
    for row in rows:
        if row.get("id") is None or str(row["id"]) in seen:
            continue
        seen.add(str(row["id"]))
        items.append(candidate(row, terms, budget_tnd))
    kind_words = _words(kind)
    titled = {i["id"] for i in items if kind_words & _words(i["title"])}
    if kind_words and titled:
        for item in items:
            if item["id"] not in titled:
                item["misses"] = [*item["misses"], f"is not a {kind}"]
                item["shortfall"] += 1
    if fits:
        for item in items:
            targets = [_words(t) for t in _FOR.findall(f"{item['title']} {item.get('summary') or ''}")]
            targets = [t for t in targets if t]
            if targets and not any(t & fits for t in targets):
                item["misses"] = [*item["misses"], "made for another product"]
                item["shortfall"] += 1
    return sorted(items, key=lambda item: _key(item, budget_tnd))


def pareto(items: list[dict]) -> list[dict]:
    """Products no other beats on both price and must-haves met."""
    priced = [i for i in items if i["price"] is not None]
    front = []
    for item in priced:
        met = -len(item["misses"])
        if not any(
            o["price"] <= item["price"] and -len(o["misses"]) >= met and (o["price"] < item["price"] or -len(o["misses"]) > met)
            for o in priced
        ):
            front.append({"id": item["id"], "price": item["price"], "misses": len(item["misses"])})
    return sorted(front, key=lambda point: point["price"])


def optimize(parts: list[dict], rows_by_part: dict, total_budget_tnd=None, extra_fits=()) -> dict:
    """The set to recommend.

    `parts` are the plan's objectives (id, need, must, max_price_tnd);
    `rows_by_part` maps each objective id to the products its research found
    (id, title, price, summary, read). Returns, per objective, the pick, its
    alternatives and what each lacks, the set's total, whether it meets every
    must-have and budget, and the Pareto points.
    """
    def ranked_part(part, fits=None):
        return rank(rows_by_part.get(part["id"]) or [], part.get("must"), part.get("max_price_tnd"),
                    part.get("category") or part.get("need"), fits)

    # Objectives that go with another are ranked second, against what it is:
    # the words of their goes-with and the other objectives' best picks.
    ranked = {p["id"]: ranked_part(p) for p in parts}
    for part in parts:
        if part.get("goes_with") or part.get("from_cart"):
            fits = _words(part.get("goes_with")) | _words(part.get("need"))
            for other in parts:
                if other["id"] != part["id"] and ranked[other["id"]]:
                    fits |= _words(ranked[other["id"]][0]["title"])
            fits |= set(extra_fits or ())
            ranked[part["id"]] = ranked_part(part, fits)
    shortlists = [ranked[p["id"]][:SHORTLIST] or [None] for p in parts]
    total = int(total_budget_tnd * 1000) if total_budget_tnd else None
    # Each candidate's place in its own objective's ranking (budget closeness included).
    place = {(p["id"], c["id"]): n for p in parts for n, c in enumerate(ranked[p["id"]])}

    def combo_key(combo):
        chosen = [c for c in combo if c]
        places = sum(place[(p["id"], c["id"])] if c else 99 for p, c in zip(parts, combo))
        misses = sum(len(c["misses"]) for c in chosen) + sum(1 for c in combo if c is None)
        shortfall = sum(c["shortfall"] for c in chosen)
        over_parts = sum(c["over"] for c in chosen)
        priced = [c["price"] for c in chosen if c["price"] is not None]
        spent = sum(priced)
        over_total = max(0, spent - total) if total is not None else 0
        # Within the total, the set that uses it best; without one, each
        # objective's own best (its budget closeness, else the cheapest).
        distance = (total - spent) if total is not None and spent <= total else 0
        order = tuple(_key(c) if c else (99,) for c in combo)
        return (misses, shortfall, over_parts > 0 or over_total > 0, over_parts + over_total, distance, places, order)

    best = min(product(*shortlists), key=combo_key)
    chosen = [c for c in best if c]
    spent = sum(c["price"] for c in chosen if c["price"] is not None)
    feasible = (
        all(c is not None and not c["misses"] and not c["over"] for c in best)
        and (total is None or spent <= total)
    )
    result = {"feasible": feasible, "total": spent if chosen else None, "parts": {}}
    for part, pick in zip(parts, best):
        others = [c for c in ranked[part["id"]] if not pick or c["id"] != pick["id"]][:ALTERNATIVES]
        result["parts"][part["id"]] = {
            "need": part.get("need"),
            "pick": pick,
            "alternatives": others,
            "matches": [c["id"] for c in ranked[part["id"]] if not c["misses"] and not c["over"]],
            # As close as the best: the same must-haves missed by no larger a shortfall.
            "closest": [
                c["id"] for c in ranked[part["id"]]
                if ranked[part["id"]] and len(c["misses"]) == len(ranked[part["id"]][0]["misses"])
                and c["shortfall"] <= ranked[part["id"]][0]["shortfall"] + 1e-9
            ][:3],
            "pareto": pareto(ranked[part["id"]]),
            # What the chart in the technical view plots: price against must-haves missed.
            "weighed": [{"id": c["id"], "title": c["title"], "price": c["price"], "misses": len(c["misses"])}
                        for c in ranked[part["id"]][:WEIGHED]],
        }
    return result


def describe(result: dict) -> str:
    """The optimizer's choice in plain words, for the trace and for a fix note."""
    lines = []
    for part_id, part in result["parts"].items():
        pick = part["pick"]
        if not pick:
            lines.append(f"{part['need']}: nothing found")
            continue
        line = f"{part['need']}: {pick['title']}"
        if pick["misses"]:
            line += " (lacks " + ", ".join(pick["misses"]) + ")"
        lines.append(line)
    if result.get("total") is not None and len(result["parts"]) > 1:
        lines.append(f"set total {result['total'] // 1000} DT" + ("" if result["feasible"] else ", not every must-have or budget is met"))
    return "; ".join(lines)
