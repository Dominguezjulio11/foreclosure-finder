"""Offer math and filters. Both read every number from the settings."""
from __future__ import annotations

from statistics import mean, median

from . import owners, parse
from .formulas import facts

# Built-in computed columns. A metric in the settings with one of these names
# replaces the built-in math.
BUILT_IN = {
    "Value": "value", "Value Spread %": "value_spread_pct", "Margin": "margin",
    "Loan Margin": "loan_margin", "Est. Equity %": "equity_pct", "Max Offer": "max_offer",
    "Suggested Offer": "suggested_offer",
}


# What each one's own math is based on.
DEPENDS = {name: {"value"} for name in BUILT_IN} | {"Value": set(), "Suggested Offer": {"max_offer"}}


def compute(deal, cfg):
    """Fill the computed columns, your metrics and the flags."""
    metrics = cfg["compiled"]["metrics"]
    for attr in BUILT_IN.values():
        setattr(deal, attr, None)
    deal.metrics = {}
    for name in cfg["compiled"]["order"]:
        attr = BUILT_IN.get(name)
        result = metrics[name](facts(deal)) if name in metrics else _built_in(attr, deal, cfg)
        if attr:
            setattr(deal, attr, _tidy(result, 1 if attr.endswith("_pct") else None))
        else:
            deal.metrics[name] = result
    data = facts(deal)
    deal.flags = [name for name, when in cfg["compiled"]["flags"] if when(data) is True]


def _tidy(value, places):
    return round(value, places) if parse.number(value) is not None and not isinstance(value, str) \
        else None


def _built_in(attr, deal, cfg):
    val, value = cfg["valuation"], deal.value
    sources = [v for v in (deal.auction_value, deal.zestimate) if v is not None]
    if attr == "value":
        return _value(val["method"], deal, sources)
    if not value:
        return None
    if attr == "value_spread_pct":
        return (max(sources) - min(sources)) / value * 100 if len(sources) > 1 else None
    if attr == "margin":
        return value - deal.opening_bid if deal.opening_bid is not None else None
    if attr == "loan_margin":
        return (value - deal.loan_principal
                if deal.opening_bid is None and deal.loan_principal is not None else None)
    if attr == "equity_pct":
        return (value - deal.debt) / value * 100 if deal.debt is not None else None
    if attr == "max_offer":
        if val["offer_pct"] is None:
            return None
        repairs = val["repair_cost"]
        if val["repair_cost_per_sqft"] is not None and deal.sqft:
            repairs = val["repair_cost_per_sqft"] * deal.sqft
        return value * val["offer_pct"] / 100 - repairs
    return deal.max_offer - val["fee"] if deal.max_offer is not None else None


def _value(method, deal, sources):
    if not sources:
        return None
    if method == "auction":      # a named source falls back to whatever is available
        return deal.auction_value or sources[0]
    if method == "zillow":
        return deal.zestimate or sources[0]
    return {"median": median, "mean": mean, "lowest": min, "highest": max}[method](sources)


# --- filters ------------------------------------------------------------------

def _outside(value, low, high) -> bool:
    """A missing value is not outside; the caller decides what missing means."""
    return value is not None and (
        (low is not None and value < low) or (high is not None and value > high))


def reject_listing(deal, cfg) -> str:
    """Why this listing fails the filters, or "". Uses search data only."""
    from .auction_com import is_scheduled

    filt = cfg["filters"]
    if not is_scheduled(deal, cfg):
        return f"not scheduled ({deal.status or 'no status'})"
    if deal.days_out is None or deal.days_out < 0:
        return "no upcoming auction date"
    if _outside(deal.days_out, filt["days_out_min"], filt["days_out_max"]):
        return f"auction is {deal.days_out} days out"
    if filt["states"] and deal.state not in filt["states"] or deal.state in filt["excluded_states"]:
        return f"state {deal.state or 'unknown'}"
    county = deal.county.upper().removesuffix(" COUNTY")
    if filt["counties"] and county not in {c.removesuffix(" COUNTY") for c in filt["counties"]}:
        return f"county {deal.county or 'unknown'}"
    if filt["cities"] and deal.city.upper() not in filt["cities"]:
        return f"city {deal.city or 'unknown'}"
    if filt["zip_codes"] and deal.zip_code not in filt["zip_codes"]:
        return f"ZIP {deal.zip_code or 'unknown'}"
    if filt["property_types"] and deal.property_type not in filt["property_types"] \
            or deal.property_type in filt["excluded_property_types"]:
        return f"property type {deal.property_type or 'unknown'}"
    if filt["occupancy"] != "any" and deal.occupancy != filt["occupancy"].upper():
        return f"occupancy {deal.occupancy or 'unknown'}"
    why = _reject_house(deal, filt)
    if why:
        return why
    if filt["require_opening_bid"] and deal.opening_bid is None:
        return "no opening bid"
    # Your own Value or Margin formula may need data that is not here yet, and so
    # may a house without a value. reject_final checks those.
    metrics = cfg["compiled"]["metrics"]
    if deal.auction_value is None or "Value" in metrics:
        return ""
    margin = None
    if deal.opening_bid is not None and "Margin" not in metrics:
        margin = deal.auction_value - deal.opening_bid
    return _reject_numbers(deal.auction_value, margin, filt)


def reject_final(deal, cfg) -> str:
    """Why this house fails once every source has been read, or ""."""
    filt = cfg["filters"]
    if deal.value is None and filt["require_value"]:
        return "no value estimate"
    if _outside(deal.value_spread_pct, None, filt["max_value_spread_pct"]):
        return f"value sources differ by {deal.value_spread_pct}%"
    if _outside(deal.equity_pct, filt["min_equity_pct"], None):
        return f"equity {deal.equity_pct}%"
    if filt["require_owner"] and not deal.owners:
        return "no owner name"
    if filt["exclude_entity_owners"] and deal.owners and all(
            owners.is_entity(name, filt["entity_words"]) for name in deal.owners):
        return "owner is not a person"
    why = _reject_house(deal, filt) or _reject_numbers(deal.value, deal.margin, filt)
    if why:
        return why
    data = facts(deal)
    for rule in cfg["compiled"]["rules"]:
        answer = rule(data)
        if answer is None and filt["rules_missing_data"] == "drop":
            return f"rule needs missing data: {rule.source}"
        if answer is not None and not answer:
            return f"rule: {rule.source}"
    return ""


def _reject_house(deal, filt) -> str:
    for label, value, low, high in (
        ("beds", deal.beds, filt["beds_min"], None),
        ("baths", deal.baths, filt["baths_min"], None),
        ("sqft", deal.sqft, filt["sqft_min"], filt["sqft_max"]),
        ("year built", deal.year_built, filt["year_built_min"], None),
    ):
        if _outside(value, low, high):
            return f"{label} {value:g}"
    return ""


def _reject_numbers(value, margin, filt) -> str:
    slack = filt["tolerance_pct"] / 100
    for label, amount, low, high in (
        ("value", value, filt["value_min"], filt["value_max"]),
        ("margin", margin, filt["margin_min"], filt["margin_max"]),
    ):
        low = low - abs(low) * slack if low is not None else None
        high = high + abs(high) * slack if high is not None else None
        if _outside(amount, low, high):
            return f"{label} ${amount:,.0f}"
    return ""
