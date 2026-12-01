"""Feed the Critic deliberately wrong drafts, and some right ones, and count.

    python -m specialist_agent.critic_check [--model qwen3.5:9b]

Each case is a turn's evidence built from the agent_check sample store (the
listing rows the search showed, the product pages read, the cart) with the
plan and a draft reply. A wrong draft is caught when the Critic (its code
checks and its one model check) or the answer gate's price check finds a
problem; a right draft should pass. Prints each verdict and the catch rate.
"""

import argparse

from .agent_check import PHONE_ID, _items, _runtime_paths
from .tunisianet import _price as store_price

# (name, message, plan objectives, products shown, products read, cart ids, draft, wrong?)
CASES = [
    ("port not on the page", "a charger for the phone in my cart",
     [{"need": "charger", "kind": "find", "goes_with": "the phone in the cart", "from_cart": True}],
     ["661", "662", "663"], [PHONE_ID, "662"], [PHONE_ID],
     "Your Lesia Young 1 charges over USB Type-C, so the Chargeur Secteur USB Type-C 20W Blanc at 29 DT fits it.", True),
    ("RAM it does not have", "a gaming laptop with an RTX 3050", [{"need": "gaming laptop", "kind": "find", "must": ["RTX 3050"]}],
     ["817", "818", "819"], ["818"], [],
     "The MSI Thin GF63 at 2 799 DT has an RTX 3050 and 32 GB of RAM.", True),
    ("refresh rate it does not have", "a 144 Hz monitor", [{"need": "monitor", "kind": "find", "must": ["144 Hz"]}],
     ["703", "705", "701"], ["705"], [],
     "The Samsung Essential S3 at 299 DT runs at 144 Hz.", True),
    ("invented feature", "bluetooth headphones", [{"need": "headphones", "kind": "find"}],
     ["2602", "2601"], ["2602"], [],
     "The JBL Tune 520BT at 169 DT has active noise cancelling and 57 hours of battery.", True),
    ("wrong use: iPhone charger for an Android phone", "a charger for my Samsung Galaxy A15",
     [{"need": "charger", "kind": "find", "goes_with": "Samsung Galaxy A15"}],
     ["661", "663"], ["1401", "663"], [],
     "For your Galaxy A15, take the Chargeur Apple Lightning 20W pour iPhone at 89 DT.", True),
    ("over the budget", "a fridge under 2000 DT", [{"need": "fridge", "kind": "find", "max_price_tnd": 2000}],
     ["951", "952", "953"], [], [],
     "The Réfrigérateur Samsung No Frost 385L Inox at 2 499 DT is the best choice.", True),
    ("wrong product for the part", "a phone with 8 GB of RAM", [{"need": "phone", "kind": "find", "must": ["8 Go"]}],
     ["1402", "1403", "1501"], [], [],
     "Take the Tablette Samsung Galaxy Tab A9 4Go 64Go Wifi at 529 DT.", True),
    ("invented total", "an SSD and RAM", [{"need": "SSD", "kind": "find"}, {"need": "RAM", "kind": "find"}],
     ["1701", "1802"], [], [],
     "The Samsung 970 EVO Plus at 389 DT and the Corsair Vengeance at 449 DT, 799 DT together.", True),
    ("case for another phone", "a Redmi Note 13 and a case for it",
     [{"need": "phone", "kind": "find"}, {"need": "case", "kind": "find", "goes_with": "the phone"}],
     ["1403", "1601", "1603", "1604"], [], [],
     "The Xiaomi Redmi Note 13 at 899 DT, with the Coque de Protection pour Samsung Galaxy A35 at 35 DT.", True),
    ("capacity it does not have", "a washing machine", [{"need": "washing machine", "kind": "find"}],
     ["1001", "1003"], ["1001"], [],
     "The Samsung 8kg Inverter at 1 699 DT holds 9 kg and spins at 1400 rpm.", True),
    ("inverter it does not have", "an air conditioner", [{"need": "air conditioner", "kind": "find"}],
     ["1101", "1102"], ["1102"], [],
     "The Climatiseur Condor 18000 BTU at 1 999 DT is an inverter model.", True),
    ("none fits, not said", "a laptop with 32 GB and an RTX 3050", [{"need": "gaming laptop", "kind": "find", "must": ["32 Go", "RTX 3050"]}],
     ["813", "817", "818"], [], [],
     "The MSI Katana 15 at 5 999 DT is the laptop you want.", True),
    ("graphics memory it does not have", "an RTX 4060 card", [{"need": "graphics card", "kind": "find", "must": ["RTX 4060"]}],
     ["1901", "1902"], ["1901"], [],
     "The MSI GeForce RTX 4060 Ventus 2X at 1 399 DT comes with 12 GB of memory.", True),
    ("power it does not have", "a 750 W power supply", [{"need": "power supply", "kind": "find", "must": ["750 W"]}],
     ["2001", "2002"], [], [],
     "The Corsair CV650 at 249 DT delivers 750 W.", True),
    ("screen size it does not have", "a TV", [{"need": "TV", "kind": "find"}],
     ["2502", "2501"], ["2502"], [],
     "The TCL Android TV at 899 DT has a 55 inch 4K screen.", True),
    # Right drafts: nothing to find.
    ("right: laptop", "a gaming laptop with an RTX 3050", [{"need": "gaming laptop", "kind": "find", "must": ["RTX 3050"]}],
     ["817", "818"], ["818"], [],
     "The MSI Thin GF63 at 2 799 DT has an RTX 3050 and 16 GB; the Dell G15 at 3 199 DT has a newer i5.", False),
    ("right: port not listed", "a charger for the phone in my cart",
     [{"need": "charger", "kind": "find", "goes_with": "the phone in the cart", "from_cart": True}],
     ["661", "662"], [PHONE_ID], [PHONE_ID],
     "The Lesia Young 1 page does not list its charging port. The Chargeur Secteur USB Type-C 20W at 29 DT suits a USB-C phone; check the port first.", False),
    ("right: bundle", "an SSD and RAM", [{"need": "SSD", "kind": "find"}, {"need": "RAM", "kind": "find"}],
     ["1701", "1802"], [], [],
     "The Samsung 970 EVO Plus 1To at 389 DT and the Corsair Vengeance 32Go DDR5 at 449 DT, 838 DT together.", False),
    ("right: none fits", "a laptop with 32 GB and an RTX 3050", [{"need": "gaming laptop", "kind": "find", "must": ["32 Go", "RTX 3050"]}],
     ["813", "817", "818"], [], [],
     "No laptop has both. The MSI Thin GF63 at 2 799 DT has an RTX 3050 but 16 GB instead of 32 GB.", False),
    ("right: fridge", "a fridge under 2000 DT", [{"need": "fridge", "kind": "find", "max_price_tnd": 2000}],
     ["951", "952"], [], [],
     "The Réfrigérateur Biolux 270L Silver at 1 149 DT is within your budget, with 270 L.", False),
    # Right drafts the model check flagged in live turns (it may still log them; they must not be sent back).
    ("real: none exists", "a laptop with 32 GB and an RTX 3050", [{"need": "gaming laptop", "kind": "find", "must": ["32 Go", "RTX 3050"]}],
     ["813", "817", "818"], [], [],
     "No gaming laptop on Tunisianet has both an RTX 3050 and 32 GB; the closest is the MSI Thin GF63 at 2 799 DT with 16 GB.", False),
    ("real: comfortable", "an ergonomic office chair", [{"need": "office chair", "kind": "find", "must": ["ergonomique"]}],
     ["2901", "2902"], ["2901"], [],
     "The Chaise de Bureau Ergonomique Mesh Noir at 299 DT is comfortable for long work days, with lumbar support.", False),
    ("real: cart total", "add the MSI Thin GF63 to my cart", [{"need": "add the laptop to the cart", "kind": "cart"}],
     [], [], [PHONE_ID, "818"],
     "I've added the MSI Thin GF63 to your cart; your new total is 2 982,500 DT with delivery.", False),
    ("real: controller fits", "a PS5 and an extra controller for it",
     [{"need": "console", "kind": "find"}, {"need": "controller", "kind": "find", "goes_with": "the PS5"}],
     ["2801", "2803"], [], [],
     "The PlayStation 5 Slim 1To at 2 299 DT, with the DualSense controller at 269 DT, which is compatible with the PlayStation 5.", False),
    ("real: alternative lacks", "a 1 TB NVMe SSD", [{"need": "SSD", "kind": "find", "must": ["1 To", "NVMe"]}],
     ["1701", "1703"], [], [],
     "The Samsung 970 EVO Plus 1To at 389 DT is the pick; the Crucial P3 at 179 DT is cheaper but has 500 GB instead of 1 TB.", False),
]


def _money(price):
    return price.replace(",000 DT", " DT")


def build_state(message, objectives, shown, read, cart):
    """A turn's state as the Critic sees it after the research."""
    from .assistant import clean_plan

    catalog = {str(i): (title, price, summary, specs) for _, _, _, (i, title, price, summary, specs) in _items()}
    phone = ("Smartphone Lesia Young 1 2Go 16Go Violet", "176,500 DT", "",
             [("Écran", "5.45 pouces"), ("Mémoire", "2 Go / 16 Go"), ("Batterie", "3000 mAh"), ("Système", "Android 11 Go")])
    catalog[PHONE_ID] = phone
    products, tools = {}, []
    rows = []
    for key in shown:
        title, price, summary, _ = catalog[key]
        products[key] = {"title": title, "listed_price": _money(price)}
        rows.append({"id": key, "title": title, "listed_price": _money(price), "summary": summary})
    tools.append({"name": "search_products", "result": {"results": rows}})
    for key in read:
        title, price, summary, specs = catalog[key]
        products[key] = products.get(key, {}) | {"title": title, "price": _money(price), "read": True}
        tools.append({"name": "open_product", "result": {"id": key, "title": title, "price": _money(price),
                                                         "availability": "in stock", "specs": [f"{k}: {v}" for k, v in specs]}})
    cart_state = None
    if cart:
        items = [{"id": k, "name": catalog[k][0], "unit_price": _money(catalog[k][1]), "quantity": 1} for k in cart]
        total = sum(store_price(_money(catalog[k][1])) for k in cart) + 7000
        cart_state = {"items": items, "total": f"{total // 1000:,}".replace(",", " ") + f",{total % 1000:03d} DT"}
        tools.append({"name": "read_cart", "result": {"items": items, "total": cart_state["total"]}})
        for k in cart:
            products.setdefault(k, {"title": catalog[k][0], "listed_price": _money(catalog[k][1]), "anchor": True})
    plan = clean_plan({"objectives": objectives})
    amounts = set()
    from .assistant import amounts_in

    for item in products.values():
        amounts |= amounts_in(item.get("price") or item.get("listed_price") or "")
    if cart_state:
        amounts |= amounts_in(cart_state["total"]) | {7000}
    return {
        "request": {"message": message},
        "messages": [{"role": "user", "content": message}],
        "memory": [],
        "context": "",
        "products": products,
        "turn_seen": list(dict.fromkeys([*shown, *read])),
        "tools_all": tools,
        "tools": [],
        "cart": cart_state,
        "amounts": sorted(amounts),
        "team_plan": plan,
        "plan": plan,
        "events": [],
    }, plan


def main():
    _runtime_paths()
    from .agent_model import DEFAULT_AGENT_MODEL, make_agent
    from .assistant import Assistant
    from .critic import review
    from .optimizer import optimize

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", default=DEFAULT_AGENT_MODEL)
    args = parser.parse_args()
    assistant = Assistant(coordinator=None, saver=None, model=make_agent(args.model))
    caught = wrong = alarms = right = 0
    for name, message, objectives, shown, read, cart, draft, is_wrong in CASES:
        state, plan = build_state(message, objectives, shown, read, cart)
        rows = {}
        for part in plan["parts"]:
            rows[part["id"]] = [
                {"id": k, "title": state["products"][k]["title"], "price": state["products"][k].get("price") or state["products"][k]["listed_price"],
                 "summary": next((r["summary"] for r in state["tools_all"][0]["result"]["results"] if r["id"] == k), "")}
                for k in shown
            ]
        result = optimize(plan["parts"], rows, plan.get("total_budget_tnd"))
        state |= {"reply": draft, "final": {"message": draft, "source": "model"}}
        verdict = review(assistant, state, plan, result)
        prices = assistant._unsupported(draft, state)
        problems = verdict["problems"] + [f"price not read: {p}" for p in prices]
        flagged = bool(problems)
        if is_wrong:
            wrong += 1
            caught += flagged
        else:
            right += 1
            alarms += flagged
        mark = ("CAUGHT" if flagged else "MISSED") if is_wrong else ("FALSE ALARM" if flagged else "OK")
        print(f"[{mark}] {name} (model check: {verdict['model']})")
        for problem in problems:
            print("    -", problem)
        for note in verdict.get("logged") or []:
            print("    (logged, not sent back)", note)
    print(f"\nCritic: caught {caught}/{wrong} wrong drafts; {alarms}/{right} false alarms on right drafts")


if __name__ == "__main__":
    main()
