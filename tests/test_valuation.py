import pytest

from foreclosure_finder import formulas, valuation

from .helpers import cfg, deal


def computed(d, **sections):
    c = cfg(**sections)
    valuation.compute(d, c)
    return d, valuation.reject_final(d, c)


@pytest.mark.parametrize("method, value", [
    ("median", 310000), ("mean", 310000), ("lowest", 300000), ("highest", 320000),
    ("auction", 300000), ("zillow", 320000),
])
def test_methods(method, value):
    assert computed(deal(zestimate=320000.0), valuation={"method": method})[0].value == value


def test_offer_math_uses_the_settings():
    d, _ = computed(deal(), valuation={"offer_pct": 80, "repair_cost": 20000, "fee": 5000})
    assert (d.value, d.margin, d.max_offer, d.suggested_offer) == (300000, 120000, 220000, 215000)
    d, _ = computed(deal(sqft=1000), valuation={"offer_pct": 80, "repair_cost_per_sqft": 25})
    assert d.max_offer == 215000


def test_equity_needs_published_debt():
    assert computed(deal())[0].equity_pct is None
    d, why = computed(deal(debt=270000.0), filters={"min_equity_pct": 20})
    assert d.equity_pct == 10 and "equity" in why


def test_offers_stay_blank_until_set_up():
    d, _ = computed(deal(), valuation={"offer_pct": None})
    assert d.max_offer is None and d.suggested_offer is None and d.value == 300000


def test_your_own_metrics():
    d, _ = computed(deal(sqft=1500, annual_tax=6000.0), metrics=[
        {"name": "Price per Sqft", "formula": "value / sqft", "format": "money"},
        {"name": "Grade", "formula": "'A' if price_per_sqft < 250 else 'B'", "format": "text"},
        {"name": "Yield %", "formula": "rent_estimate * 12 / value * 100", "format": "percent"}])
    assert d.metrics == {"Price per Sqft": 200, "Grade": "A", "Yield %": None}


def test_built_in_math_can_be_replaced():
    d, _ = computed(deal(zestimate=400000.0, sqft=1000), metrics=[
        {"name": "suggested offer", "formula": "max_offer - 1"},
        {"name": "Value", "formula": "auction_value * 0.75 + zestimate * 0.25"},
        {"name": "Max Offer", "formula": "value - 50 * sqft"}])
    assert (d.value, d.margin, d.max_offer, d.suggested_offer) == (325000, 145000, 275000, 274999)


def test_your_own_flags():
    d, _ = computed(deal(beds=5.0), flags=[
        {"name": "BIG", "when": "beds >= 5"}, {"name": "CHEAP TAX", "when": "annual_tax < 1000"}])
    assert d.flags == ["BIG"]


@pytest.mark.parametrize("rule, missing, rejected", [
    ("margin >= 0.3 * value", "keep", False), ("margin >= 0.5 * value", "keep", True),
    ("county in ['harris', 'Dallas']", "keep", False), ("annual_tax < 5000", "keep", False),
    ("annual_tax < 5000", "drop", True), ("annual_tax < 5000 or margin > 1", "drop", False),
    ("not missing(zestimate)", "keep", True), ("100000 < value < 200000", "keep", True),
])
def test_your_own_rules(rule, missing, rejected):
    _, why = computed(deal(county="Harris"), filters={"rules": [rule], "rules_missing_data": missing})
    assert bool(why) == rejected


def test_formulas_cannot_blow_up():
    names = {"a", "b"}
    data = {"a": 1.0, "b": "text"}
    for source in ("a / 0", "a + b", "b * 9", "a < b", "round(b)", "-b", "a in a", "1e308 * 1e308 * 0"):
        assert not formulas.Formula(source, names)(data)
    for source in ("2 ** 9", "[a for a in b]", "lambda: 1", "b[0]", "f'{a}'", "None", "a := 1",
                   "(" * 5000, "a" * 2000, "abs(1, 2)"):
        with pytest.raises(formulas.FormulaError):
            formulas.Formula(source, names)


def test_entity_words_are_a_setting():
    filters = {"exclude_entity_owners": True, "entity_words": ["Homes"]}
    assert computed(deal(owners=["Sample LLC"]), filters=filters)[1] == ""
    assert computed(deal(owners=["Sample Homes"]), filters=filters)[1]


def test_flags():
    d, _ = computed(deal(opening_bid=None, nominal_bid=100.0, owners=[], zestimate=400000.0))
    assert d.flags == ["PLACEHOLDER BID", "VALUES DIFFER", "OWNER UNKNOWN"]


@pytest.mark.parametrize("filters, change, rejected", [
    ({"counties": ["harris county"]}, {"county": "Harris"}, False),
    ({"counties": ["Dallas"]}, {"county": "Harris"}, True),
    ({"cities": ["houston"]}, {}, False),
    ({"zip_codes": ["77003"]}, {}, True),
    ({"property_types": ["CONDOMINIUM_UNIT"]}, {}, True),
    ({"occupancy": "vacant"}, {"occupancy": "OCCUPIED"}, True),
    ({"beds_min": 3}, {"beds": 2.0}, True),
    ({"beds_min": 3}, {"beds": None}, False),
    ({"sqft_max": 2000}, {"sqft": 2500}, True),
    ({"year_built_min": 1980}, {"year_built": 1950}, True),
    ({"margin_min": 130000}, {}, True),
    ({"margin_min": 130000, "tolerance_pct": 10}, {}, False),
    ({"margin_min": 130000}, {"opening_bid": None}, False),
    ({"require_opening_bid": True}, {"opening_bid": None}, True),
    ({"value_min": None, "value_max": None}, {"auction_value": 5e6}, False),
    ({"days_out_min": None, "days_out_max": None}, {"days_out": 300}, False),
    ({}, {"days_out": -1}, True),
])
def test_listing_filters(filters, change, rejected):
    assert bool(valuation.reject_listing(deal(**change), cfg(filters=filters))) == rejected


@pytest.mark.parametrize("filters, change, rejected", [
    ({"max_value_spread_pct": 10}, {"zestimate": 400000.0}, True),
    ({"max_value_spread_pct": 10}, {}, False),
    ({"require_owner": True}, {"owners": []}, True),
    ({"exclude_entity_owners": True}, {"owners": ["Sample LLC"]}, True),
    ({"exclude_entity_owners": True}, {"owners": ["Sample LLC", "Jane Sample"]}, False),
    ({"value_max": 310000}, {"zestimate": 340000.0}, True),
])
def test_final_filters(filters, change, rejected):
    assert bool(computed(deal(**change), filters=filters)[1]) == rejected


def test_metrics_keep_full_precision_and_any_order():
    d, _ = computed(deal(sqft=1000), metrics=[
        {"name": "Max Offer", "formula": "value - repairs"},
        {"name": "Repairs", "formula": "sqft * 15"},
        {"name": "Ratio", "formula": "4470 / value"}, {"name": "Back", "formula": "ratio * value"}])
    assert d.max_offer == 285000 and d.suggested_offer == 275000
    assert round(d.metrics["Back"], 6) == 4470


@pytest.mark.parametrize("formula", ["'text'", "value * 1e308 * 10", "missing(value)"])
def test_built_in_columns_only_hold_numbers(formula):
    d, _ = computed(deal(), metrics=[{"name": "Max Offer", "formula": formula}])
    assert d.suggested_offer is None


def test_unknown_conditions_and_huge_rounding():
    assert formulas.Formula("100 if a > 5 else 0", {"a"})({"a": None}) is None
    assert formulas.Formula("round(a, -999999999)", {"a"})({"a": 5}) == 0


def test_no_listing_statuses_means_any():
    assert computed(deal(status="OTHER"), filters={"listing_statuses": []})[1] == ""
