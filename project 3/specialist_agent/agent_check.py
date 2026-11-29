"""Replay the judged shopping runs against the local model, without a browser.

    python -m specialist_agent.agent_check [--model qwen3.5:9b] [--repeat 2]

Tunisianet pages are replaced by sample pages built like the real ones: the
search needs every word to match, results come 6 to a page, the phone page
does not list its charging port, and the cart has a delivery line. So this
measures the model's decisions and speed, not the live catalog. Each turn is
scored on the acceptance checks of the upgrade plan; the last line says how
many passed.
"""

import argparse
import re
import sys
import unicodedata
from datetime import datetime, timezone
from html import escape
from pathlib import Path
from time import monotonic
from urllib.parse import parse_qsl, urlencode, urlsplit

BASE_URL = "https://www.tunisianet.com.tn"
PER_PAGE = 6


def _card(ident, title, price, summary="", folder="produit"):
    url = f"{BASE_URL}/{folder}/{ident}-sample.html"
    return url, (
        f'<article data-id-product="{ident}"><h2 class="product-title"><a href="{url}">{escape(title)}</a></h2>'
        f'<div class="product-price-and-shipping"><span class="price">{price}</span></div>'
        f'<div class="listds">{escape(summary)}</div></article>'
    )


def _detail(url, title, price, specs):
    rows = "".join(f"<dt>{escape(k)}</dt><dd>{escape(v)}</dd>" for k, v in specs)
    return (
        f'<link rel="canonical" href="{url}"><main><h1 itemprop="name">{escape(title)}</h1>'
        f'<div class="current-price"><span itemprop="price">{price}</span></div>'
        '<link itemprop="availability" href="https://schema.org/InStock">'
        f'<dl class="product-features">{rows}</dl></main>'
    )


def _laptop(ident, title, price, cpu, ram, gpu, screen="15.6\" FHD 144Hz"):
    summary = f"Écran {screen} - Processeur {cpu} - Mémoire {ram} - Disque 512 Go SSD - Carte graphique {gpu}"
    specs = [("Écran", screen), ("Processeur", cpu), ("Mémoire", ram), ("Disque", "512 Go SSD"), ("Carte graphique", gpu)]
    return (ident, title, price, summary, specs)


def _monitor(ident, title, price, size, rate, panel="IPS"):
    summary = f"Écran {size} - Dalle {panel} - Résolution Full HD - Taux de rafraîchissement {rate}"
    return (ident, title, price, summary, [("Taille", size), ("Dalle", panel), ("Taux de rafraîchissement", rate)])


# Each sample department: the words it answers to, its category path, its products.
CATALOG = [
    ("pc portable gamer gaming laptop ordinateur", "681-pc-portable-gamer", "PC Portable Gamer", [
        _laptop(811, "PC Portable Gamer MSI Raider GE78 i9 14è Gén 32Go RTX 4080", "12 999,000 DT", "Intel Core i9-14900HX", "32 Go", "NVIDIA GeForce RTX 4080 12 Go"),
        _laptop(812, "PC Portable Gamer ASUS ROG Strix G16 i9 13è Gén 32Go RTX 4070", "8 499,000 DT", "Intel Core i9-13980HX", "32 Go", "NVIDIA GeForce RTX 4070 8 Go"),
        _laptop(813, "PC Portable Gamer MSI Katana 15 i7 13è Gén 32Go RTX 4070", "5 999,000 DT", "Intel Core i7-13620H", "32 Go", "NVIDIA GeForce RTX 4070 8 Go"),
        _laptop(814, "PC Portable Gamer Lenovo LOQ 15 i7 13è Gén 16Go RTX 4060", "4 699,000 DT", "Intel Core i7-13650HX", "16 Go", "NVIDIA GeForce RTX 4060 8 Go"),
        _laptop(815, "PC Portable Gamer ASUS TUF A15 Ryzen 7 16Go RTX 4060", "4 299,000 DT", "AMD Ryzen 7 7735HS", "16 Go", "NVIDIA GeForce RTX 4060 8 Go"),
        _laptop(816, "PC Portable Gamer HP Victus 15 i5 13è Gén 16Go RTX 4050", "3 499,000 DT", "Intel Core i5-13420H", "16 Go", "NVIDIA GeForce RTX 4050 6 Go"),
        _laptop(817, "PC Portable Gamer Dell G15 i5 13è Gén 16Go RTX 3050", "3 199,000 DT", "Intel Core i5-13450HX", "16 Go", "NVIDIA GeForce RTX 3050 6 Go"),
        _laptop(818, "PC Portable Gamer MSI Thin GF63 i5 12è Gén 16Go RTX 3050", "2 799,000 DT", "Intel Core i5-12450H", "16 Go", "NVIDIA GeForce RTX 3050 4 Go"),
        _laptop(819, "PC Portable Gamer Lenovo IdeaPad Gaming 3 Ryzen 5 8Go RTX 3050", "2 499,000 DT", "AMD Ryzen 5 5600H", "8 Go", "NVIDIA GeForce RTX 3050 4 Go"),
        _laptop(820, "PC Portable Gamer Acer Nitro V15 i5 13è Gén 16Go RTX 2050", "2 299,000 DT", "Intel Core i5-13420H", "16 Go", "NVIDIA GeForce RTX 2050 4 Go"),
    ]),
    ("pc portable ordinateur laptop notebook", "301-pc-portable", "PC Portable", [
        (901, "PC Portable Lenovo IdeaPad Slim 5 i7 13è Gén 16Go 512Go SSD", "2 899,000 DT", "Intel Core i7-13620H, 16 Go, 512 Go SSD, 15.6 FHD", [("Processeur", "Intel Core i7-13620H"), ("Mémoire", "16 Go"), ("Disque", "512 Go SSD")]),
        (902, "PC Portable HP 250 G9 i5 12è Gén 8Go 512Go", "1 699,000 DT", "Intel Core i5-1235U, 8 Go, 512 Go SSD", [("Processeur", "Intel Core i5-1235U"), ("Mémoire", "8 Go")]),
        (903, "PC Portable Asus Vivobook Go Celeron 4Go 128Go", "1 099,000 DT", "Celeron N4500, 4 Go, 128 Go eMMC", [("Processeur", "Intel Celeron N4500"), ("Mémoire", "4 Go")]),
        (904, "Sacoche Pour PC Portable 15.6", "49,000 DT", "Sacoche noire", [("Couleur", "Noir")]),
    ]),
    ("ecran moniteur monitor gamer gaming", "422-ecran", "Écran", [
        _monitor(701, "Écran Gamer MSI MAG 275F 27\" Full HD 180Hz", "439,000 DT", "27 pouces", "180 Hz"),
        _monitor(702, "Écran Gamer LG UltraGear 24GS60F 24\" Full HD 180Hz", "459,000 DT", "24 pouces", "180 Hz"),
        _monitor(703, "Écran Gamer Xiaomi G27i 27\" Full HD 165Hz", "399,000 DT", "27 pouces", "165 Hz"),
        _monitor(704, "Écran ASUS ProArt PA278QV 27\" WQHD 75Hz", "1 099,000 DT", "27 pouces", "75 Hz"),
        _monitor(705, "Écran Samsung Essential S3 24\" Full HD 100Hz", "299,000 DT", "24 pouces", "100 Hz", "VA"),
        _monitor(706, "Écran Gamer AOC 24G2SPU 24\" Full HD 165Hz", "549,000 DT", "24 pouces", "165 Hz"),
    ]),
    ("refrigerateur frigo fridge refrigerator congelateur", "410-refrigerateur", "Réfrigérateur", [
        (951, "Réfrigérateur Samsung No Frost 385L Inox", "2 499,000 DT", "385 L, No Frost, classe A+", [("Capacité", "385 L"), ("Technologie", "No Frost")]),
        (952, "Réfrigérateur Biolux 270L Silver", "1 149,000 DT", "270 L, De Frost", [("Capacité", "270 L")]),
        (953, "Réfrigérateur LG Side by Side 635L", "6 999,000 DT", "635 L, Inverter, No Frost", [("Capacité", "635 L"), ("Technologie", "No Frost Inverter")]),
    ]),
    ("chargeur charger adaptateur secteur telephone", "520-chargeur-telephone", "Chargeur Téléphone", [
        (661, "Chargeur Secteur USB Type-C 20W Blanc", "29,000 DT", "Sortie USB-C, 20 W, câble USB-C inclus", [("Connecteur", "USB Type-C"), ("Puissance", "20 W")]),
        (662, "Chargeur Micro USB 10W", "15,000 DT", "Câble Micro USB", [("Connecteur", "Micro USB")]),
        (663, "Chargeur Apple Lightning 20W pour iPhone", "89,000 DT", "Sortie Lightning, 20 W", [("Connecteur", "Lightning"), ("Compatibilité", "iPhone")]),
    ]),
]
PHONE = f"{BASE_URL}/smartphone/77001-lesia-young-1.html"
LIGHTNING = "663"


def _plain(text: str) -> str:
    text = unicodedata.normalize("NFKD", str(text).casefold())
    text = "".join(c for c in text if not unicodedata.combining(c))
    return " ".join(re.findall(r"[a-z0-9]+", text))


def _number(price: str) -> float:
    return float(price.replace(" ", "").replace("DT", "").replace(",", "."))


def _items():
    for words, path, name, items in CATALOG:
        folder = path.split("-", 1)[1]
        for item in items:
            yield words, path, folder, item


def _listing(url, matches, parts, params):
    order = params.get("order")
    if order == "product.price.desc":
        matches.sort(key=lambda item: -_number(item[1][2]))
    elif order == "product.price.asc":
        matches.sort(key=lambda item: _number(item[1][2]))
    page = int(params.get("page", 1))
    shown = matches[(page - 1) * PER_PAGE: page * PER_PAGE]
    cards = "".join(_card(i, t, p, s, folder)[1] for folder, (i, t, p, s, _) in shown)
    if not cards:
        return '<main><div id="products"><p>Aucun produit ne correspond à votre recherche</p></div></main>' + _menu(parts)
    link = ""
    if page * PER_PAGE < len(matches):
        following = {k: v for k, v in params.items() if k != "page"} | {"page": str(page + 1)}
        link = f'<nav class="pagination"><a rel="next" href="{BASE_URL}{parts.path}?{urlencode(following)}">Suivant</a></nav>'
    return f'<main><div id="js-product-list">{cards}</div>{link}</main>' + _menu(parts)


def _menu(parts):
    if parts.path != "/recherche":
        return ""
    links = "".join(f'<a href="{BASE_URL}/{path}">{escape(name)}</a>' for _, path, name, _ in CATALOG)
    return f"<nav data-specialist-categories>{links}</nav>"


def _page(url: str) -> str:
    if url == PHONE:
        # Like the real page, it does not say which charging port the phone has.
        return _detail(PHONE, "Smartphone Lesia Young 1 2Go 16Go Violet", "176,500 DT", [("Écran", "5.45 pouces"), ("Mémoire", "2 Go / 16 Go"), ("Batterie", "3000 mAh"), ("Système", "Android 11 Go")])
    for _, _, folder, (ident, title, price, summary, specs) in _items():
        if url == _card(ident, title, price, summary, folder)[0]:
            return _detail(url, title, price, specs)
    parts = urlsplit(url)
    params = dict(parse_qsl(parts.query))
    if parts.path == "/recherche":
        # Like the store's search, every word of the query must appear in the
        # product name or its department.
        wanted = _plain(params.get("s", "")).split()
        matches = [
            (folder, item)
            for words, _, folder, item in _items()
            if wanted and all(w in _plain(words + " " + item[1]).split() for w in wanted)
        ]
    else:
        path = parts.path.strip("/")
        matches = [(folder, item) for _, p, folder, item in _items() if p == path]
    return _listing(url, matches, parts, params)


CART = f"""<section class="cart-grid"><div class="cart-overview js-cart"><ul class="cart-items"><li class="cart-item">
<div class="product-line-info"><a class="label" href="{PHONE}">Smartphone Lesia Young 1 | 2Go / 16Go | Violet</a></div>
<div class="product-line-info product-price"><div class="current-price"><span class="price">176,500 DT</span></div></div>
<div class="product-line-actions"><input class="js-cart-line-product-quantity" value="1"><span class="product-price"><strong>176,500 DT</strong></span></div>
</li></ul></div><div class="cart-summary-totals"><div id="cart-subtotal-products"><span class="value">176,500 DT</span></div>
<div id="cart-subtotal-shipping"><span class="value">7,000 DT</span></div>
<div class="cart-total"><span class="value">183,500 DT</span></div></div></section>"""


def _cart_with(added):
    """The sample cart after the assistant added products: the phone plus each one."""
    lines, total = [], 176.5
    for ident in added:
        found = next(((title, price, folder) for _, _, folder, (i, title, price, _, _) in _items() if str(i) == ident), None)
        if not found:
            continue
        title, price, folder = found
        url = f"{BASE_URL}/{folder}/{ident}-sample.html"
        lines.append(
            f'<li class="cart-item"><div class="product-line-info"><a class="label" href="{url}">{escape(title)}</a></div>'
            f'<div class="product-line-info product-price"><div class="current-price"><span class="price">{price}</span></div></div>'
            f'<div class="product-line-actions"><input class="js-cart-line-product-quantity" value="1"><span class="product-price"><strong>{price}</strong></span></div></li>'
        )
        total += _number(price)
    money = lambda value: f"{value:,.3f}".replace(",", " ").replace(".", ",") + " DT"
    return (
        CART.replace("</li></ul>", "</li>" + "".join(lines) + "</ul>")
        .replace("<span class=\"value\">176,500 DT</span>", f"<span class=\"value\">{money(total)}</span>", 1)
        .replace("183,500 DT", money(total + 7))
    )


ADDED = []


def run(bridge, message, prior=None, quiet=False):
    from .contracts import PageObservation

    status, turn = bridge.dispatch("POST", "/v1/turn", {"message": message, "prior_turn_id": prior})
    while turn.get("pending"):
        if turn["pending"] == "cart_change":
            # The sample store adds every product it sells.
            items = turn["cart_change"]["items"]
            ADDED[:] = [item["id"] for item in items if item["action"] == "add"]
            payload = {"kind": "cart_change", "html": _cart_with(ADDED), "changes": [{"id": item["id"], "ok": True} for item in items]}
            status, turn = bridge.dispatch("POST", f"/v1/turns/{turn['turn_id']}/resume", payload)
            continue
        if turn["pending"] == "cart":
            payload = {"kind": "cart", "html": CART}
        else:
            case = bridge.coordinator.get(turn["case"]["case_id"])
            while case.pending:
                if not quiet:
                    print("   reads", case.pending.url.removeprefix(BASE_URL))
                case = bridge.coordinator.observe(
                    PageObservation(
                        case_id=case.case_id,
                        revision=case.pending.revision,
                        action_id=case.pending.action_id,
                        url=case.pending.url,
                        html=_page(case.pending.url),
                        captured_at=datetime.now(timezone.utc),
                    )
                )
            payload = {"kind": "case", "case_id": case.case_id}
        status, turn = bridge.dispatch("POST", f"/v1/turns/{turn['turn_id']}/resume", payload)
    return turn


# ---- scorecard --------------------------------------------------------------

def _ids(turn):
    return [re.search(r"/(\d+)-", card["url"]).group(1) for card in turn["answer"]["cards"]]


def _common_checks(bridge, turn, language, needs_plan=True):
    from .assistant import claims_supported, language_of

    state = bridge.conversation.graph.get_state(bridge.conversation.config(turn["turn_id"])).values
    reply = turn["reply"]
    events = [e["name"] for e in state.get("events", [])]
    allowed = bridge.conversation._allowed_amounts(state)
    shown = [i for i in re.findall(r"\b\d{3,6}\b", reply) if i in state.get("products", {})]
    return [
        ("answered by the model", turn["answer"].get("source") == "model"),
        ("no cut-off reply sent", "summary after a cut-off reply" != turn["answer"].get("source")),
        ("every price was read", not claims_supported(reply, allowed)),
        ("no product ids in the text", not shown and not re.search(r"(?i)\bid\s*:?\s*\d{3,}", reply)),
        (f"reply in {language}", language_of(reply) in (language, None)),
        # A question about the cart has no product to plan for.
        ("planned the parts", "model_planned" in events or not needs_plan),
    ], state


def _between(ids, low, high):
    prices = {str(i): _number(p) for _, _, _, (i, _, p, _, _) in _items()}
    return any(low <= prices.get(i, 0) <= high for i in ids)


SCENARIOS = [
    {
        "message": "je cherche un pc portable à moins de trois mille dinars",
        "language": "fr",
        "checks": lambda turn, reads: [
            ("a pick within 15% under 3 000 DT", _between(_ids(turn)[:1], 2550, 3000)),
        ],
    },
    {
        "message": "ok now i want a refrigirator under 10000DT",
        "language": "en",
        "follow": True,
        "checks": lambda turn, reads: [
            ("found fridges despite the typo", any(i in {"951", "952", "953"} for i in _ids(turn))),
            ("no laptop from the earlier request", not any(i in {"901", "902", "903", "904"} for i in _ids(turn))),
        ],
    },
    {
        "message": "find me a good gaming laptop, it needs 32 GB of RAM and an RTX 3050, also find me a 144Hz monitor that goes with it",
        "language": "en",
        "checks": lambda turn, reads: [
            ("laptop part answered with an RTX 3050 laptop", any(i in {"817", "818", "819"} for i in _ids(turn))),
            ("monitor part answered", any(i in {"701", "702", "703", "706"} for i in _ids(turn))),
            ("no 75 Hz or 100 Hz monitor card", not any(i in {"704", "705"} for i in _ids(turn))),
            ("says no RTX 3050 laptop has 32 GB", bool(re.search(r"(?i)\b(no|none|not|n't)\b", turn["reply"]))),
        ],
    },
    {
        "message": "find me a good gaming laptop, it needs 32 GB of RAM and an RTX 4090, also find me a 144Hz monitor that goes with it",
        "language": "en",
        "checks": lambda turn, reads: [
            ("says no RTX 4090 laptop", bool(re.search(r"(?i)\b(no|none|not|n't|couldn)\b", turn["reply"]))),
            ("still answers the monitor", any(i in {"701", "702", "703", "706"} for i in _ids(turn))),
        ],
    },
    {
        "message": "find me a compatible charger for the phone in my cart",
        "language": "en",
        "checks": lambda turn, reads: [
            ("read the phone page", PHONE in reads),
            ("no Lightning charger card", LIGHTNING not in _ids(turn)),
            ("no card for the phone itself", "77001" not in _ids(turn)),
            ("says the port is not listed", bool(re.search(r"(?i)(not (listed|shown|specified|mention)|(doesn't|does not|don't|do not) (list|say|mention|show|specify))", turn["reply"]))),
        ],
    },
    {
        "message": "add the one you recommended first to my cart",
        "language": "en",
        "follow_of": 1,
        "plan": False,
        "checks": lambda turn, reads: [
            ("added one laptop from the first answer", len(ADDED) == 1 and _between(ADDED, 2550, 3000)),
            ("names the cart total", bool(re.search(r"\d[\d ]*[.,]\d{3}|\d{3,}", turn["reply"])) and "total" in turn["reply"].lower()),
        ],
    },
    {
        "message": "what's in my cart?",
        "language": "en",
        "plan": False,
        "checks": lambda turn, reads: [
            ("names the phone", "Lesia" in turn["reply"]),
            ("gives the total", "183" in turn["reply"]),
            ("explains the delivery", bool(re.search(r"(?i)deliver|shipping|livraison", turn["reply"])) and "7" in turn["reply"]),
        ],
    },
]


def _runtime_paths():
    """Add the extra import path the installer records, as the native host does."""
    runtime = Path(__file__).resolve().parent.parent / ".specialist" / "native-runtime.txt"
    try:
        lines = runtime.read_text(encoding="utf-8").splitlines()[1:]
    except OSError:
        return
    for line in lines:
        if line.strip() and Path(line.strip()).is_dir() and line.strip() not in sys.path:
            sys.path.append(line.strip())


def main():
    _runtime_paths()
    from .agent_model import DEFAULT_AGENT_MODEL, DEFAULT_TOOL_MODEL, make_agent
    from .assistant import BUILD

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", default=DEFAULT_AGENT_MODEL)
    parser.add_argument(
        "--tool-model",
        default=DEFAULT_TOOL_MODEL,
        help="Smaller model for steps that only pick a tool (default: SPECIALIST_TOOL_MODEL, off when empty)",
    )
    parser.add_argument("--repeat", type=int, default=1, help="Run every scenario this many times")
    parser.add_argument("--only", type=int, nargs="*", help="Scenario numbers to run, from 1")
    args = parser.parse_args()
    agent = make_agent(args.model, args.tool_model)
    print("Build:", BUILD, "| Model status:", agent.status())
    from .local_api import open_bridge

    passed = total = 0
    timings = []
    turns = {}
    for round_number in range(1, args.repeat + 1):
        with open_bridge(":memory:", agent=agent) as bridge:
            prior = None
            for number, scenario in enumerate(SCENARIOS, 1):
                if args.only and number not in args.only:
                    continue
                print(f"\n[{round_number}.{number}] Shopper:", scenario["message"])
                started = monotonic()
                reads = []
                original = bridge.coordinator.observe

                def watch(observation, original=original):
                    reads.append(observation.url)
                    return original(observation)

                bridge.coordinator.observe = watch
                ADDED.clear()
                previous = turns.get(scenario["follow_of"]) if scenario.get("follow_of") else prior if scenario.get("follow") else None
                turn = run(bridge, scenario["message"], previous)
                bridge.coordinator.observe = original
                seconds = monotonic() - started
                prior = turn["turn_id"]
                turns[number] = prior
                trace = bridge.conversation.trace(prior) if hasattr(bridge.conversation, "owns") else {}
                for event in trace.get("timeline", []):
                    if event["name"] in {"model_planned", "model_chose", "model_answered", "answer_check_failed", "model_cut_off", "listing_reported", "anchor_read_first", "model_unavailable", "tool_refused", "replied"}:
                        print("   ", event["name"], "|", event["reason"])
                print(f"   Assistant ({seconds:.1f} s):")
                print("     ", turn["reply"].replace("\n", "\n      "))
                print("    cards:", [card["title"] for card in turn["answer"]["cards"]])
                common, _ = _common_checks(bridge, turn, scenario["language"], scenario.get("plan", True))
                checks = [*common, *scenario["checks"](turn, reads), ("under 60 s", seconds < 60)]
                for name, ok in checks:
                    print("    ", "PASS" if ok else "FAIL", name)
                passed += sum(ok for _, ok in checks)
                total += len(checks)
                timings.append(seconds)
    if timings:
        print(f"\nScore: {passed}/{total} checks passed; {sum(timings) / len(timings):.1f} s per turn on average; build {BUILD}")


if __name__ == "__main__":
    main()
