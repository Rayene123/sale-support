"""The Optimizer: exact choice of picks per objective and of the whole set."""

from specialist_agent.optimizer import describe, must_terms, optimize, pareto, rank

LAPTOPS = [
    {"id": "811", "title": "PC Portable Gamer MSI Raider i9 32Go RTX 4080", "price": "12 999,000 DT"},
    {"id": "813", "title": "PC Portable Gamer MSI Katana 15 i7 32Go RTX 4070", "price": "5 999,000 DT"},
    {"id": "817", "title": "PC Portable Gamer Dell G15 i5 16Go RTX 3050", "price": "3 199,000 DT"},
    {"id": "818", "title": "PC Portable Gamer MSI Thin GF63 i5 16Go RTX 3050", "price": "2 799,000 DT"},
    {"id": "819", "title": "PC Portable Gamer Lenovo IdeaPad Gaming 3 8Go RTX 3050", "price": "2 499,000 DT"},
]


def _part(pid, need, must=(), budget=None):
    part = {"id": pid, "need": need, "must": list(must), "kind": "find"}
    if budget:
        part["max_price_tnd"] = budget
    return part


def test_must_terms_keep_measured_specs_model_numbers_and_plain_words():
    assert must_terms(["32 GB RAM", "RTX 3050", "No Frost", "under 3000 DT", "compatible with Lesia Young 1"]) == ["32 go", "rtx 3050", "No Frost"]


def test_a_near_miss_that_keeps_the_asked_for_spec_ranks_first():
    ranked = rank(LAPTOPS, ["32 Go", "RTX 3050"])
    # 16 GB with the RTX 3050 beats 32 GB with another card, and 16 GB beats 8 GB.
    assert [r["id"] for r in ranked[:3]] == ["818", "817", "819"] or [r["id"] for r in ranked[:2]] == ["817", "818"]
    assert ranked[0]["misses"] == ["32 go"] and ranked[-1]["misses"] == ["rtx 3050"]
    assert {r["id"] for r in ranked[:2]} == {"817", "818"} and ranked[2]["id"] == "819"


def test_ties_break_on_budget_then_id():
    rows = [{"id": "2", "title": "Écran 27 pouces 165 Hz", "price": "400 DT"}, {"id": "1", "title": "Écran 27 pouces 165 Hz", "price": "400 DT"}]
    assert [r["id"] for r in rank(rows, ["165 Hz"], 500)] == ["1", "2"]
    # With a budget, the closest under it comes first; over it comes last.
    rows = [{"id": "a", "title": "x", "price": "300 DT"}, {"id": "b", "title": "x", "price": "480 DT"}, {"id": "c", "title": "x", "price": "520 DT"}]
    assert [r["id"] for r in rank(rows, [], 500)] == ["b", "a", "c"]
    # Without one, the cheapest first.
    assert [r["id"] for r in rank(rows, [])] == ["a", "b", "c"]


def test_a_single_part_picks_the_best_match_within_its_budget():
    result = optimize([_part("o1", "laptop", ["RTX 3050"], 3000)], {"o1": LAPTOPS})
    pick = result["parts"]["o1"]["pick"]
    assert pick["id"] == "818" and result["feasible"] and result["parts"]["o1"]["matches"] == ["818", "819"]


def test_with_nothing_feasible_the_closest_set_is_named_with_what_it_lacks():
    result = optimize([_part("o1", "laptop", ["32 Go", "RTX 4090"])], {"o1": LAPTOPS})
    pick = result["parts"]["o1"]["pick"]
    assert not result["feasible"] and pick["misses"] == ["rtx 4090"]
    assert pick["id"] in {"811", "813"} and "lacks rtx 4090" in describe(result)
    assert result["parts"]["o1"]["matches"] == []


def test_a_bundle_stays_within_the_total_budget_exactly():
    gpus = [{"id": "g1", "title": "RTX 4060 8Go", "price": "1 399 DT"}, {"id": "g2", "title": "RTX 4070 12Go", "price": "2 799 DT"}]
    psus = [{"id": "p1", "title": "Alimentation 650W", "price": "249 DT"}, {"id": "p2", "title": "Alimentation 750W", "price": "399 DT"},
            {"id": "p3", "title": "Alimentation 500W", "price": "119 DT"}]
    parts = [_part("o1", "graphics card", ["RTX 4060"]), _part("o2", "power supply", ["650 W"])]
    result = optimize(parts, {"o1": gpus, "o2": psus}, 1800)
    # 1 399 + 399 = 1 798 uses the budget best and meets every must-have.
    assert result["feasible"] and result["total"] == 1_798_000
    assert result["parts"]["o1"]["pick"]["id"] == "g1" and result["parts"]["o2"]["pick"]["id"] == "p2"
    # One dinar less, and the 750 W no longer fits with the card.
    result = optimize(parts, {"o1": gpus, "o2": psus}, 1797)
    assert result["feasible"] and result["parts"]["o2"]["pick"]["id"] == "p1" and result["total"] == 1_648_000


def test_a_three_part_bundle_over_any_budget_is_closest_and_flagged():
    a = [{"id": "a1", "title": "Imprimante wifi", "price": "699 DT"}, {"id": "a2", "title": "Imprimante wifi", "price": "449 DT"}]
    b = [{"id": "b1", "title": "Encre", "price": "35 DT"}]
    c = [{"id": "c1", "title": "Papier A4", "price": "17 DT"}]
    parts = [_part("o1", "printer", ["wifi"]), _part("o2", "ink"), _part("o3", "paper")]
    result = optimize(parts, {"o1": a, "o2": b, "o3": c}, 400)
    assert not result["feasible"] and result["total"] == 501_000
    assert [result["parts"][k]["pick"]["id"] for k in ("o1", "o2", "o3")] == ["a2", "b1", "c1"]
    assert "not every must-have or budget is met" in describe(result)


def test_a_part_with_nothing_found_does_not_stop_the_others():
    result = optimize([_part("o1", "laptop"), _part("o2", "mouse")], {"o1": LAPTOPS[:1], "o2": []})
    assert result["parts"]["o1"]["pick"]["id"] == "811" and result["parts"]["o2"]["pick"] is None
    assert not result["feasible"] and "mouse: nothing found" in describe(result)


def test_the_pareto_set_keeps_products_nothing_beats_on_price_and_must_haves():
    ranked = rank(LAPTOPS, ["RTX 3050"])
    points = pareto(ranked)
    # The cheapest 3050 laptop dominates the dearer ones; no laptop without a 3050 is cheaper.
    assert [p["id"] for p in points] == ["819"]
    ranked = rank(LAPTOPS, ["32 Go"])
    assert [p["id"] for p in pareto(ranked)] == ["819", "813"]


def test_another_kind_of_product_and_one_made_for_another_device_are_misses():
    rows = [{"id": "c", "title": "Console Sony PlayStation 5 Slim 1To", "price": "2 299 DT"},
            {"id": "m", "title": "Manette Sans Fil Sony DualSense PS5", "price": "269 DT", "summary": "compatible PlayStation 5"}]
    ranked = rank(rows, [], None, "console")
    assert ranked[0]["id"] == "c" and ranked[1]["misses"] == ["is not a console"]
    cases = [{"id": "a", "title": "Coque pour Samsung Galaxy A35", "price": "35 DT"},
             {"id": "x", "title": "Coque Antichoc pour Xiaomi Redmi Note 13", "price": "29 DT"}]
    phones = [{"id": "p", "title": "Smartphone Xiaomi Redmi Note 13 8Go 256Go", "price": "899 DT"}]
    parts = [{"id": "o1", "need": "phone", "must": [], "kind": "find"},
             {"id": "o2", "need": "case", "category": "coque", "must": [], "kind": "find", "goes_with": "the phone"}]
    result = optimize(parts, {"o1": phones, "o2": cases})
    assert result["parts"]["o2"]["pick"]["id"] == "x"
    assert dict((c["id"], c["misses"]) for c in [result["parts"]["o2"]["pick"], *result["parts"]["o2"]["alternatives"]])["a"] == ["made for another product"]
