"""The record every module reads and fills."""
from __future__ import annotations

import re
from dataclasses import dataclass, field

_ABBREVIATIONS = {
    "STREET": "ST", "AVENUE": "AVE", "BOULEVARD": "BLVD", "DRIVE": "DR", "LANE": "LN",
    "ROAD": "RD", "COURT": "CT", "PLACE": "PL", "CIRCLE": "CIR", "TERRACE": "TER",
    "HIGHWAY": "HWY", "PARKWAY": "PKWY", "TRAIL": "TRL", "AV": "AVE", "TERR": "TER",
    "WY": "WAY", "COVE": "CV", "SQUARE": "SQ", "POINT": "PT", "CROSSING": "XING", "ALLEY": "ALY",
    "BEND": "BND", "RIDGE": "RDG", "HEIGHTS": "HTS", "HILL": "HL", "HILLS": "HLS", "VIEW": "VW",
    "NORTH": "N", "SOUTH": "S", "EAST": "E", "WEST": "W",
}


def zip5(value) -> str:
    """Five-digit ZIP text. Spreadsheets turn "01234" into 1234 or 1234.0."""
    text = re.sub(r"\.0+$", "", str(value if value is not None else "").strip())
    digits = re.sub(r"\D", "", text)[:5]
    return digits.zfill(5) if 3 <= len(digits) <= 4 else digits


def address_words(address) -> list[str]:
    words = re.sub(r"[^A-Z0-9 ]", " ", str(address or "").upper()).split()
    return [_ABBREVIATIONS.get(w, w) for w in words]


def address_key(address, zip_code) -> str:
    """The identity of a house across runs: "12 Oak Street" == "12 OAK ST."."""
    return " ".join(address_words(address)) + "|" + zip5(zip_code)


@dataclass
class Deal:
    # identity
    listing_id: str = ""
    address: str = ""
    city: str = ""
    state: str = ""
    zip_code: str = ""
    county: str = ""
    apn: str = ""

    # auction
    auction_url: str = ""
    auction_date: str = ""                 # YYYY-MM-DD
    days_out: int | None = None
    opening_bid: float | None = None
    nominal_bid: float | None = None       # a placeholder bid that hides a reserve
    bid_expected: bool | None = None       # the site says a bid will be published
    status: str = ""
    status_group: str = ""
    status_label: str = ""                 # the site's wording, e.g. Scheduled
    auction_type: str = ""                 # Online | In person
    auction_value: float | None = None     # the auction site's own value estimate
    loan_principal: float | None = None    # original loan amount
    lender: str = ""

    # house
    property_type: str = ""
    occupancy: str = ""
    beds: float | None = None
    baths: float | None = None
    sqft: int | None = None
    year_built: int | None = None

    # owner
    owners: list[str] = field(default_factory=list)
    phone: str = ""                        # never filled by the tool; for plugins and by hand

    # public-records detail
    last_sale_price: float | None = None
    last_sale_date: str = ""
    sales_history: str = ""
    assessed_value: float | None = None
    annual_tax: float | None = None
    rent_estimate: float | None = None
    value_low: float | None = None         # the auction site's own value range
    value_high: float | None = None
    land_value: float | None = None
    improvement_value: float | None = None
    assessed_year: int | None = None
    debt: float | None = None
    report_url: str = ""
    trustee: str = ""
    trustee_phone: str = ""

    # zillow
    zillow_url: str = ""
    zestimate: float | None = None

    # computed
    value: float | None = None
    value_spread_pct: float | None = None
    margin: float | None = None
    loan_margin: float | None = None       # value - original loan, when no bid is published
    max_offer: float | None = None
    suggested_offer: float | None = None
    equity_pct: float | None = None
    flags: list[str] = field(default_factory=list)

    metrics: dict = field(default_factory=dict)    # your own metrics, by name

    # column name -> value, for plugins that fill your own columns
    extra: dict = field(default_factory=dict)

    # the sheet row this listing belongs to, when the site respells the address
    row_key: str = ""

    def key(self) -> str:
        return self.row_key or address_key(self.address, self.zip_code)

    def label(self) -> str:
        tail = f"{self.state} {self.zip_code}".strip()
        return ", ".join(p for p in (self.address, self.city, tail) if p)
