"""The Critic: the draft reply checked against the optimizer and the pages read.

Code checks first, no model call:
- every objective names the optimizer's pick (the best match, or the
  closest one when nothing meets every must-have);
- every measured spec or model number the reply states next to a product
  is on that product's title, listing summary or page.

Then at most one model check per turn: does every claim about a product
(its specs, ports, compatibility, stock) appear in what was read, and does
each pick suit what the shopper asked for? It runs only when the code checks
flag something: a pick the optimizer does not support, or a spec or word
beside a product that its own pages do not show. Problems go back to the
researcher once, as a fix note; the reply after that fix is accepted.
"""

import inspect
import json
import re
from time import perf_counter

from .assistant import _MONEY, TOOLS, Assistant, _event, amounts_in, bundle_totals, checkable_specs, spec_text, term_met

_MEASURE = re.compile(r"(?i)\b\d+(?:[.,]\d+)?\s*(?:go|gb|to|tb|hz|ghz|mhz|w|mah|l|mp|pouces|inch(?:es)?|kg|cm|mm|btu)\b")

CRITIC_NOTE = (
    "(Critic step. Check the draft reply below against the evidence: one line per product, with everything the pages "
    "read in this message show about it. For each claim the draft makes about a product (a spec, port, connector, "
    "compatibility, feature, stock or price), look only at that product's own line: another product's line never "
    "supports it. A claim that is not in the product's own line is a problem, even when it is usual for such products. "
    "Also a problem: a pick that cannot serve what the shopper asked for (the wrong kind of product, or one that does not "
    "fit what it goes with); a pick that meets or exceeds the request suits it. Do not report missing details, other "
    "options, wording or style. Call verdict: ok true when there is no problem; otherwise at most 3 problems, each with "
    "the product, the claim in the draft's own words (at most 8 words), kind (unsupported or unsuitable) and the "
    "problem in at most 6 words.)"
)
def evidence(state) -> dict:
    """What the pages read this turn show about each product, by id."""
    products = state.get("products") or {}
    found = {}
    for tool in [*(state.get("tools_all") or []), *(state.get("tools") or [])]:
        result = tool.get("result") if isinstance(tool.get("result"), dict) else {}
        rows = [*(result.get("results") or []), *(result.get("matches") or []), *(result.get("closest") or [])]
        for row in rows:
            if row.get("id"):
                item = found.setdefault(str(row["id"]), {"specs": []})
                item.setdefault("title", row.get("title"))
                item.setdefault("listed_price", row.get("listed_price"))
                if row.get("summary"):
                    item["summary"] = row["summary"]
                if row.get("stock"):
                    item["stock"] = row["stock"]
        if tool.get("name") == "open_product" and result.get("id"):
            item = found.setdefault(str(result["id"]), {"specs": []})
            item |= {"title": result.get("title"), "price": result.get("price"), "stock": result.get("availability")}
            item["specs"] = list(dict.fromkeys([*item["specs"], *(result.get("specs") or [])]))
        if tool.get("name") in {"read_cart", "add_to_cart", "remove_from_cart"}:
            for line in result.get("items") or []:
                if line.get("id"):
                    item = found.setdefault(str(line["id"]), {"specs": []})
                    item.setdefault("title", line.get("name"))
                    item.setdefault("price", line.get("unit_price"))
    for key, item in found.items():
        known = products.get(key) or {}
        item.setdefault("title", known.get("title"))
        if known.get("title") and known["title"] != item.get("title"):
            # The store's full title, read on an earlier page of this chat (a cart line shortens it).
            item["specs"] = [known["title"], *item.get("specs", [])]
    return found


def _text(item) -> str:
    return " ".join(str(v) for v in [item.get("title"), item.get("summary"), *(item.get("specs") or [])] if v)


def unverified_specs(state, reply) -> list[str]:
    """Measured specs and model numbers a reply states beside a product that
    are on none of the pages read for the products in that sentence."""
    found = evidence(state)
    missing = []
    for sentence in re.split(r"(?<=[.!?;])\s+|\n", reply):
        # Products are named by their words, not by the specs the sentence states
        # ("32 GB" would otherwise name the one laptop that has it).
        named = Assistant._mentioned_ids(state, _MEASURE.sub(" ", sentence), limit=12)
        if not named:
            continue
        texts = " ".join(_text(found.get(i) or {"title": (state.get("products") or {}).get(i, {}).get("title")}) for i in named)
        # Prices are checked by the answer gate; here, the specs.
        for spec in checkable_specs([_MONEY.sub(" ", sentence)]):
            if not term_met(spec, texts) and spec not in spec_text(texts):
                missing.append(f"{spec} ({sentence.strip()[:60]})" + ("" if len(named) == 1 else " [several products]"))
    return list(dict.fromkeys(missing))

_SELF_CLEARED = re.compile(r"(?i)\b(?:is|are|was) (?:correct|accurate|supported|true)\b|\bno problem\b")
# Words that carry no claim of their own in a quoted claim.
_FILLER = {
    "costs", "cost", "priced", "sold", "listed", "runs", "comes", "offers", "coute", "prix", "pouces", "inch",
    "instead", "only", "than", "rather", "while", "both", "more", "less", "lacks", "missing", "au", "lieu", "seulement",
}
_WORD = re.compile(r"[a-z][a-z0-9-]{2,}")
_COMMON = {
    "the", "and", "with", "for", "this", "that", "has", "have", "are", "its", "your", "you", "but", "not", "from",
    "best", "good", "great", "choice", "pick", "price", "dt", "dinars", "les", "des", "une", "avec", "pour", "est",
    "qui", "pas", "plus", "son", "sur", "par", "dans", "votre", "vous", "cette", "ces", "model", "modele",
}


def unverified_words(state, reply) -> list[str]:
    """Words a reply says about a product that other products read this turn
    have and that product does not ("inverter" for an On/Off model, "USB-C"
    for a phone whose page lists no port): a claim only the model can judge."""
    found = evidence(state)
    vocabulary = set()
    for item in found.values():
        vocabulary |= set(_WORD.findall(spec_text(_text(item))))
    asked = set(_WORD.findall(spec_text(_request_text(state))))
    claims = []
    # Clause by clause: "the phone charges over USB-C, so the charger fits" says
    # USB-C about the phone, whatever the charger's page shows.
    for sentence in re.split(r"(?<=[.!?;:,])\s+|\n|\s(?:and|et|while|but|mais|whereas|alors que)\s", reply):
        named = Assistant._mentioned_ids(state, _MEASURE.sub(" ", sentence), limit=12)
        if not named:
            continue
        # The clause's subject is the product it names first; the words of a
        # product named later in it (often by those very words) do not count.
        item = found.get(named[0]) or {"title": (state.get("products") or {}).get(named[0], {}).get("title")}
        own = set(_WORD.findall(spec_text(_text(item))))
        for word in _WORD.findall(spec_text(sentence)):
            if word in vocabulary and word not in own and word not in asked and word not in _COMMON:
                title = (found.get(named[0]) or {}).get("title") or (state.get("products") or {}).get(named[0], {}).get("title")
                claims.append(f"{word} ({title})")
    return list(dict.fromkeys(claims))

def _supported(state, found, reply, item) -> bool:
    """Whether code can see that a claim the model calls unsupported is fine:
    the draft does not make it at all, or it is a price or measured spec that
    the product's own evidence shows. Claims in words are left to the model."""
    claim = str(item.get("claim") or "").strip()
    if not claim:
        return False
    words = set(_WORD.findall(spec_text(claim))) - _COMMON
    draft = set(_WORD.findall(spec_text(reply)))
    if words and len(words & draft) < len(words) / 2:
        # The model quotes words the draft does not use.
        return True
    amounts, specs = amounts_in(claim), checkable_specs([_MONEY.sub(" ", claim)])
    if not amounts and not specs:
        return False
    named = (Assistant._mentioned_ids(state, str(item.get("product") or ""), limit=3)
             or Assistant._mentioned_ids(state, _MEASURE.sub(" ", claim), limit=3))
    # Only a claim made of prices and measured specs is settled in code; any
    # other word in it ("inverter", "noise cancelling") is the model's call.
    titles = set()
    for key in named:
        titles |= set(_WORD.findall(spec_text((found.get(key) or {}).get("title") or (state.get("products") or {}).get(key, {}).get("title") or "")))
    rest = set(_WORD.findall(spec_text(_MEASURE.sub(" ", _MONEY.sub(" ", claim))))) - titles - _COMMON - _FILLER
    if rest:
        return False
    texts = " ".join(
        _text(found.get(key) or {}) + " " + str((found.get(key) or {}).get("price") or "") + " " + str((found.get(key) or {}).get("listed_price") or "")
        for key in named
    )
    if not texts.strip():
        return False
    shown = amounts_in(texts)
    # A spec the shopper asked for ("16 GB instead of 32 GB") is the request, not a claim.
    plan = state.get("team_plan") or state.get("plan") or {}
    asked = checkable_specs([m for p in plan.get("parts") or [] for m in p.get("must") or []] + [_request_text(state)])
    specs = [s for s in specs if s not in asked]
    return all(any(abs(a - s) <= 1000 for s in shown) for a in amounts) and all(term_met(s, texts) for s in specs)

def pick_problems(state, plan, result, reply) -> list[str]:
    """Objectives the reply leaves without a fitting pick, by the optimizer.

    An objective with products that meet every must-have and its budget must
    name one of them (any: the reply may weigh specs the must-haves do not
    cover); with none, it must name one of the three closest. With a total
    budget, the first fitting product named per objective must fit in it
    when a set that does exists.
    """
    named = Assistant._mentioned_ids(state, _MEASURE.sub(" ", reply), limit=20)
    problems = []
    parts = plan.get("parts") or []
    firsts = []
    for number, part in enumerate(parts, 1):
        chosen = (result.get("parts") or {}).get(part["id"]) or {}
        pick = chosen.get("pick")
        # Only an objective to find products has picks to name.
        if not pick or part.get("kind") != "find":
            continue
        label = f"part {number} ({part['need']})" if len(parts) > 1 else part["need"]
        price = f", {pick['price'] // 1000} DT" if pick.get("price") else ""
        wanted = chosen["matches"] or chosen["closest"]
        hit = next((i for i in named if i in wanted), None)
        if hit is None:
            if chosen["matches"]:
                problems.append(f"{label}: the reply names no product that meets every requirement; the best match is {pick['title']}{price}")
            else:
                problems.append(f"{label}: nothing meets every requirement; name the closest, {pick['title']}{price}, and say it lacks {', '.join(pick['misses'])}")
        firsts.append(hit)
    total = (plan.get("total_budget_tnd") or 0) * 1000
    if total and result.get("feasible") and all(firsts) and len(firsts) == len(parts):
        prices = {c["id"]: c["price"] for chosen in result["parts"].values() for c in [chosen["pick"], *chosen["alternatives"]] if c}
        spent = sum(prices.get(i) or 0 for i in firsts)
        if spent > total:
            best = "; ".join(f"{c['pick']['title']}" for c in result["parts"].values() if c["pick"])
            problems.append(f"the picks together cost {spent // 1000} DT, over the {int(total) // 1000} DT budget; a set within it: {best}, {result['total'] // 1000} DT")
    return problems

def needs_model(plan, reply_named, unverified, problems=()) -> bool:
    """A model check is spent only when the code checks flag something: a spec
    or word beside a product that its own pages do not show, a pick the
    optimizer does not support, or a product for something it must fit (an
    accessory for a phone, a part for the cart's laptop), whose fit only the
    pages' words can show."""
    fit = any(p.get("goes_with") or p.get("from_cart") for p in plan.get("parts") or [])
    return bool(reply_named) and bool(unverified or problems or fit)

def model_check(assistant, state, reply, hints=()) -> tuple[list[dict], dict]:
    """One model call: claims in the reply that the evidence does not show,
    and picks that do not suit the request. Returns the flagged items (product,
    claim, kind, text) for the code to confirm, and the call's usage."""
    named = Assistant._mentioned_ids(state, reply, limit=12)
    found = evidence(state)
    cart = [str(line.get("id")) for line in (state.get("cart") or {}).get("items", []) if line.get("id")]
    lines = ["Evidence (what the pages read show):"]
    for key in dict.fromkeys([*named, *cart]):
        item = found.get(key) or {"title": (state.get("products") or {}).get(key, {}).get("title")}
        facts = [f"price {item.get('price') or item.get('listed_price') or 'not read'}"]
        if item.get("stock"):
            facts.append(f"stock {item['stock']}")
        if item.get("summary"):
            facts.append(item["summary"][:220])
        facts += [s[:120] for s in (item.get("specs") or [])[:14]]
        lines.append(f"- {item.get('title')}: " + "; ".join(facts))
    plan = state.get("team_plan") or state.get("plan") or {}
    lines.append("The shopper asked for: " + "; ".join(p["need"] + (f" (must: {', '.join(p['must'])})" if p.get("must") else "") for p in plan.get("parts") or []))
    if hints:
        lines.append("Code found these words in the draft beside a product whose own line lacks them; check each: " + "; ".join(hints[:8]))
    lines.append("Draft reply: " + reply)
    messages = [*assistant._messages(state | {"messages": [{"role": "user", "content": _request_text(state)}]}),
                {"role": "user", "content": CRITIC_NOTE + "\n" + "\n".join(lines)}]
    result = _ask(assistant.model, messages)
    call = next((c for c in result.get("tool_calls") or () if c["name"] == "verdict"), None)
    if call is None:
        # Asked once more: a check that answers nothing has checked nothing.
        messages.append({"role": "user", "content": "(Critic step, again: call verdict now, briefly.)"})
        result = _ask(assistant.model, messages)
        call = next((c for c in result.get("tool_calls") or () if c["name"] == "verdict"), None)
    usage = assistant._usage()
    if call is None:
        return [], usage
    args = call.get("arguments") or {}
    problems = args.get("problems")
    if isinstance(problems, str):
        try:
            problems = json.loads(problems)
        except ValueError:
            problems = [problems]
    out = []
    for item in problems if isinstance(problems, list) else []:
        item = item if isinstance(item, dict) else {"problem": str(item)}
        text = " ".join(str(item.get(k) or "") for k in ("product", "claim", "problem")).strip()
        # A "problem" the model itself calls correct is not one.
        if text and not _SELF_CLEARED.search(text):
            out.append(item | {"text": text[:200]})
    return out[:4], usage

# A verdict is short: about 5 s of writing at 25 W.
VERDICT_TOKENS = 160


def _ask(model, messages):
    if "limit" in inspect.signature(model.chat).parameters:
        return model.chat(messages, TOOLS, limit=VERDICT_TOKENS)
    return model.chat(messages, TOOLS)


def _request_text(state) -> str:
    return str((state.get("request") or {}).get("message") or "")


# "to" (terabytes) is left out: it is also the English word ("RTX 3050 to your cart").
_UNIT_SPEC = re.compile(r"\d+ (?:go|hz|ghz|mhz|w|mah|l|mp|pouces|kg|cm|mm|btu)")
_FIT_WORDS = {"compatible", "compatibility", "fits", "fit", "works", "suits", "pour", "convient", "compatibilite"}
_COMPAT = re.compile(r"(?i)\b(?:pour|compatible(?:\s+avec)?|for)\s+([^,;.()\n]{2,40})")
_GENERIC = {"smartphone", "telephone", "phone", "pc", "portable", "tablette", "tablet", "votre", "your", "les", "the", "tous", "all"}


def _asked_specs(state) -> list[str]:
    plan = state.get("team_plan") or state.get("plan") or {}
    return checkable_specs([m for p in plan.get("parts") or [] for m in p.get("must") or []] + [_request_text(state)])


def confirm(assistant, state, found, reply, item, result) -> bool:
    """Whether code confirms an issue the model flagged. Only a confirmed issue
    is sent back: a claim not in the draft, a feeling ("comfortable") or a
    doubt the pages cannot settle ("cannot prove none exists") is only logged.

    Confirmed: a price or total the turn never read and no read prices add up
    to; a measured spec the product's own pages lack; a technical word other
    products' pages use and this product's pages do not ("USB-C", "inverter");
    a pick the optimizer does not support; a product made for something else
    than what it must fit ("pour iPhone" for an Android phone).
    """
    claim = str(item.get("claim") or "").strip()
    product = str(item.get("product") or "")
    kind = str(item.get("kind") or "unsupported").lower()
    named = Assistant._mentioned_ids(state, product, limit=3)
    # When the model names no product, the claim's sentence does; with no way to
    # tell which product there it is about ("compatible with the PlayStation 5"
    # names the console it fits), every product of that sentence counts as its own.
    sentence_wide = False
    named = named or _named_where_said(state, reply, claim) or Assistant._mentioned_ids(state, _MEASURE.sub(" ", claim), limit=3)
    if claim:
        words = set(_WORD.findall(spec_text(claim))) - _COMMON
        draft = set(_WORD.findall(spec_text(reply)))
        if words and len(words & draft) < len(words) / 2:
            return False
    claim_said = set(_WORD.findall(spec_text(claim)))
    if kind == "unsuitable" or claim_said & _FIT_WORDS:
        # Whether a product fits another is settled by what its own pages say it
        # is for, against the product it must fit, not by word overlap.
        return any(_unsupported_pick(state, result, key) or _made_for_else(state, found, reply, key) for key in named)
    if not claim or not named:
        return False
    owners = named if sentence_wide else named[:1]
    own_text = " ".join(
        _text(own) + " " + str(own.get("price") or "") + " " + str(own.get("listed_price") or "")
        for own in (found.get(key) or {"title": (state.get("products") or {}).get(key, {}).get("title")} for key in owners)
    )
    allowed = assistant._allowed_amounts(state) | bundle_totals(state)
    if any(not any(abs(a - b) <= 1000 for b in allowed) for a in amounts_in(claim)):
        return True
    asked = _asked_specs(state)
    if any(not term_met(spec, own_text) for spec in checkable_specs([_MONEY.sub(" ", claim)]) if spec not in asked):
        return True
    vocabulary = set()
    for other in found.values():
        vocabulary |= set(_WORD.findall(spec_text(_text(other))))
    own_words = set(_WORD.findall(spec_text(own_text)))
    titles = set()
    for key in Assistant._mentioned_ids(state, _MEASURE.sub(" ", reply), limit=12):
        titles |= set(_WORD.findall(spec_text((found.get(key) or {}).get("title") or "")))
    asked_words = set(_WORD.findall(spec_text(_request_text(state))))
    claim_words = set(_WORD.findall(spec_text(_MEASURE.sub(" ", _MONEY.sub(" ", claim)))))
    return bool((claim_words & vocabulary) - own_words - asked_words - _COMMON - _FILLER)

def _named_where_said(state, reply, claim) -> list[str]:
    """The products named in the draft's sentence that makes the claim."""
    words = set(_WORD.findall(spec_text(claim)))
    best, score = [], 0
    for sentence in re.split(r"(?<=[.!?;:,])\s+|\n|\s(?:and|et|while|but|mais|whereas|alors que|so|donc)\s", reply):
        overlap = len(words & set(_WORD.findall(spec_text(sentence))))
        if overlap > score:
            best, score = Assistant._mentioned_ids(state, _MEASURE.sub(" ", sentence), limit=3), overlap
    return best


def _unsupported_pick(state, result, key) -> bool:
    """A product the reply recommends for a part that the optimizer ranks
    neither among its matches nor among its closest."""
    for chosen in (result.get("parts") or {}).values():
        ranked = {c["id"] for c in [chosen.get("pick"), *(chosen.get("alternatives") or [])] if c}
        if key in ranked or key in chosen.get("matches", []) or key in chosen.get("closest", []):
            return False
    return any((result.get("parts") or {}).values())


def _made_for_else(state, found, reply, key) -> bool:
    """A product whose own title or page says what it is for ("pour iPhone",
    "Compatible Samsung Galaxy A35") when none of that names the product it
    must fit (the part's goes-with, the cart, the other products named)."""
    plan = state.get("team_plan") or state.get("plan") or {}
    fits = [p.get("goes_with") or "" for p in plan.get("parts") or [] if p.get("goes_with") or p.get("from_cart")]
    if not fits:
        return False
    item = found.get(key) or {}
    targets = [set(_WORD.findall(spec_text(t))) - _GENERIC - _COMMON for t in _COMPAT.findall(_text(item))]
    targets = [t for t in targets if t]
    if not targets:
        return False
    reference = set()
    for text in fits:
        reference |= set(_WORD.findall(spec_text(text)))
    cart = [str(line.get("id")) for line in (state.get("cart") or {}).get("items", []) if line.get("id")]
    for other in dict.fromkeys([*Assistant._mentioned_ids(state, _MEASURE.sub(" ", reply), limit=12), *cart]):
        if other != key:
            reference |= set(_WORD.findall(spec_text((found.get(other) or {}).get("title") or (state.get("products") or {}).get(other, {}).get("title") or "")))
    return not any(t & reference for t in targets)


def review(assistant, state, plan, result, *, allow_model=True) -> dict:
    """The critic's verdict on the draft reply: code checks, then at most one
    model check whose flags count only when code confirms them."""
    started = perf_counter()
    reply = state.get("reply") or ""
    final = state.get("final") or {}
    if not reply or final.get("source") not in {"model", None} or state.get("asked"):
        return {"problems": [], "logged": [], "model": False, "events": _event(state, "critic_checked", "nothing to check", started)}
    problems = pick_problems(state, plan, result, reply)
    asked = _asked_specs(state)
    specs = [s for s in unverified_specs(state, reply) if s.split(" (")[0] not in asked]
    # A measured spec (a number with its unit) beside a product that its own pages
    # lack is confirmed in code; a model number only asks the model.
    # Only where the sentence names one product: with several, which one it is about is the model's call.
    problems += [f"not on the product's page: {s}" for s in specs if _UNIT_SPEC.fullmatch(s.split(" (")[0]) and not s.endswith("[several products]")]
    words = unverified_words(state, reply)
    named = Assistant._mentioned_ids(state, reply, limit=12)
    used_model, detail, logged = False, {}, []
    if allow_model and needs_model(plan, named, specs + words, problems):
        found = evidence(state)
        flagged, detail = model_check(assistant, state, reply, specs + words)
        for item in flagged:
            (problems if confirm(assistant, state, found, reply, item, result) else logged).append(item["text"])
        used_model = True
    reason = "; ".join(problems) if problems else "no problem found"
    if logged:
        reason += " (not confirmed, logged: " + "; ".join(logged) + ")"
    seconds = f" ({assistant._timing()})" if used_model else ""
    return {
        "problems": problems,
        "logged": logged,
        "model": used_model,
        "unverified": specs + words,
        "events": _event(state, "critic_checked", reason[:280] + seconds, started, detail | {"problems": problems, "logged": logged, "unverified": specs + words, "reply": reply[:800]}),
    }