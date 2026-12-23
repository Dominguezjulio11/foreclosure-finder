"""Invented houses, for trying the spreadsheet without touching any website."""
from __future__ import annotations

from datetime import date, timedelta

from . import valuation, workbook
from .models import Deal

_HOUSES = [
    ("100 Example St", "Houston", "TX", "77002", ["Jane Sample"], 182000, 291000, 298000),
    ("22 Placeholder Ave", "Atlanta", "GA", "30303", ["John Sample", "Ann Sample"], None, 310000, 335000),
    ("305 Demo Ln", "Phoenix", "AZ", "85003", ["Sample Holdings LLC"], 140000, 262000, None),
    ("4100 Test Ct", "Columbus", "OH", "43215", [], 121000, 233000, 301000),
    ("57 Fictional Rd", "Tampa", "FL", "33602", ["Pat Sample"], None, 345000, 339000),
]


def deals(cfg, today=None) -> list[Deal]:
    today = today or date.today()
    low = cfg["filters"]["days_out_min"] or 0
    high = cfg["filters"]["days_out_max"]
    out = []
    for i, (address, city, state, zip_code, owners, bid, value, zestimate) in enumerate(_HOUSES):
        days = low + i * 3 if high is None else min(high, low + i * 3)
        deal = Deal(
            listing_id=f"demo-{i + 1}", address=address, city=city, state=state, zip_code=zip_code,
            owners=owners, opening_bid=bid, auction_value=value, zestimate=zestimate,
            auction_date=(today + timedelta(days=days)).isoformat(), days_out=days,
            status="SALE_PENDING", status_group="ACTIVE", property_type="SINGLE_FAMILY_HOME",
            beds=3, baths=2, sqft=1400 + 150 * i, year_built=1975 + 8 * i,
        )
        valuation.compute(deal, cfg)
        out.append(deal)
    return out


def write(cfg, path, csv_path=None):
    return workbook.update(cfg, workbook.Result(deals=deals(cfg)), path, csv_path=csv_path)
