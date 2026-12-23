"""Foreclosure listings and per-listing detail from auction.com's public search.

The search cannot filter by date or price on the server. It can sort by
auction date, so the scan jumps to the start of the wanted window, reads
forward until it is past the end, and filters everything else here.
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from datetime import date, timedelta

from . import owners, valuation
from .http import Blocked, json_body
from .models import Deal, zip5
from .parse import day, number, positive, record, records, text, web_url, whole

log = logging.getLogger(__name__)

SITE = "https://www.auction.com"
API = "https://graph.auction.com/graphql"
PAGE_SIZE = 200
DETAIL_BATCH = 6          # the most listings the server accepts in one request

_SEARCH_OP = "resiSearch_blueprint_seekListingsFromFilters"
_LISTING_FIELDS = """
        listing_id
        listing_status
        listing_status_group
        listing_status_label
        listing_page_path
        listing_summary { show_opening_bid }
        listing_configuration { occupancy_status principal_original_amount }
        auction { start_date auction_date starting_bid is_online }
        parties { party_role party_name }
        primary_property {
          summary {
            valuation structure_type_code total_bedrooms total_bathrooms
            living_size year_built apn street_address
            address {
              municipality country_primary_subdivision
              country_secondary_subdivision postal_code
            }
          }
        }
        valuation { seller_current_value_amount }
"""
_SEARCH = f"""
query {_SEARCH_OP}($filters: ListingCompatabilityFilters!) {{
  seek_listings_from_filters(filters: $filters) {{
    total_count
    content {{ ... on Listing {{{_LISTING_FIELDS}}} }}
  }}
}}
""".strip()

_DETAIL_OP = "resiPdp_blueprint_listingDetails"
_DETAIL_FIELDS = """
    listing_configuration { total_estimated_debt }
    parties { party_role party_name party_phone }
    primary_property { vendor_report_url }
    external_information(resolvePolicy: ORIGIN_ONLY) {
      collateral {
        summary { low high estimated type }
        property {
          historicaltransactions { type amount date }
          info { taxvalue assessedvalue landvalue improvementvalue assessedyear }
        }
      }
    }
"""


@dataclass
class Scan:
    deals: list[Deal] = field(default_factory=list)
    scanned: int = 0
    pages: int = 0
    complete: bool = True   # False = part of the window was never read


# --- search -------------------------------------------------------------------

def search(client, cfg, today=None) -> Scan:
    """Every listing that passes the listing-stage filters."""
    filt = cfg["filters"]
    today = today or date.today()
    start = today + timedelta(days=filt["days_out_min"] or 0)
    end = today + timedelta(days=filt["days_out_max"]) if filt["days_out_max"] is not None else None
    states = [s for s in filt["states"] if s not in filt["excluded_states"]]
    scan, found = Scan(), {}
    if filt["states"] and not states:
        log.warning("every state in filters.states is also in filters.excluded_states")
        return scan
    try:
        for state in states or [None]:
            _scan_one(client, cfg, state, today, start, end, scan, found)
    except Blocked as exc:
        scan.complete = False
        log.warning("auction.com refused the request (%s); stopping the scan here", exc)
    scan.deals = sorted(found.values(), key=lambda d: (d.auction_date, d.state, d.address))
    return scan


def _scan_one(client, cfg, state, today, start, end, scan, found):
    where = state or "nationwide"
    max_pages = cfg["scan"]["max_pages"]
    offset, first = 0, True
    while True:
        if scan.pages >= max_pages:
            scan.complete = False
            log.warning("stopped at scan.max_pages (%d) before finishing %s; raise it to see "
                        "every listing", max_pages, where)
            return
        page = _page(client, offset, PAGE_SIZE, state, cfg["scan"]["product_type"])
        if page is None:
            scan.complete = False
            log.warning("auction.com did not return a usable page for %s", where)
            return
        scan.pages += 1
        raw, total = page["content"], page.get("total_count")
        dates = []
        for item in records(raw):
            deal = to_deal(item, today, cfg["filters"]["placeholder_bid_max"])
            if deal is None:
                continue
            scan.scanned += 1
            if deal.auction_date:
                dates.append(day(deal.auction_date))
            why = valuation.reject_listing(deal, cfg)
            if why:
                log.debug("skip %s: %s", deal.label(), why)
            else:
                found.setdefault(deal.listing_id or deal.key(), deal)
        log.info("%s: page %d, %d listings read, %d match", where, scan.pages, scan.scanned, len(found))
        if not isinstance(total, int):
            total = offset + len(raw) + (len(raw) == PAGE_SIZE)
        if offset + len(raw) >= total:
            return
        if not raw:
            scan.complete = False
            log.warning("auction.com returned an empty page before the end of %s", where)
            return

        if first:
            first = False
            if dates and _mostly_before(dates, start):
                # Aim a little early: the site's date order is only roughly right.
                target = _seek(client, state, start - timedelta(days=3), len(raw), total,
                               cfg["scan"]["product_type"])
                offset = max(len(raw), target - PAGE_SIZE // 2)
                continue
        elif end is not None and dates and min(dates) > end:
            # Not judged on page one, where the site's sort order is loosest.
            return
        offset += len(raw)


def _mostly_before(dates, start) -> bool:
    """Judged at the 90th percentile, so a stray far-off date cannot hide a
    page that is otherwise entirely too early."""
    ordered = sorted(dates)
    return ordered[int(0.9 * (len(ordered) - 1))] < start


def _seek(client, state, start, low, total, product) -> int:
    """Binary search for the first position whose auction date is >= start."""
    first, high = low, total - 1
    while low <= high:
        middle = (low + high) // 2
        page = _page(client, middle, 1, state, product)
        items = records((page or {}).get("content"))
        when = _auction_day(record(items[0].get("auction"))) if items else None
        if when is None:
            log.debug("could not read the listing at position %d; reading from the last known "
                      "early position", middle)
            return max(first, low - 1)
        if when >= start:
            high = middle - 1
        else:
            low = middle + 1
    return low


def _page(client, offset, limit, state, product="resi_ft"):
    filters = {
        "version": 1,
        "listing_type": "active",
        "usecode_product_type": product,
        "sort": "auction_date_order",
        "limit": str(limit),
        "offset": str(offset),
    }
    if state:
        filters["property_state"] = state
    payload = {"operationName": _SEARCH_OP, "query": _SEARCH, "variables": {"filters": filters}}
    for _ in range(2):   # one retry, for a dropped connection
        body = _graphql(client, payload)
        node = record(body.get("data")).get("seek_listings_from_filters")
        if isinstance(node, dict) and isinstance(node.get("content"), list):
            return node
    return None


def _graphql(client, payload) -> dict:
    body = record(json_body(client.post(API, json=payload)))
    if not body.get("data"):
        messages = [text(e.get("message"))[:160] for e in records(body.get("errors"))[:3]]
        log.warning("auction.com returned no data%s", f": {'; '.join(messages)}" if messages else "")
    return body


def _auction_day(auction) -> date | None:
    # auction_date is the local calendar day; start_date is a UTC timestamp.
    return day(auction.get("auction_date")) or day(auction.get("start_date"))


def to_deal(item, today, placeholder_max=0) -> Deal | None:
    summary = record(record(item.get("primary_property")).get("summary"))
    place = record(summary.get("address"))
    auction = record(item.get("auction"))
    config = record(item.get("listing_configuration"))
    parties = records(item.get("parties"))

    deal = Deal(
        listing_id=text(item.get("listing_id")),
        address=text(summary.get("street_address")),
        city=text(place.get("municipality")),
        state=text(place.get("country_primary_subdivision")).upper(),
        zip_code=zip5(place.get("postal_code")),
        county=text(place.get("country_secondary_subdivision")),
        apn=text(summary.get("apn")),
        status=text(item.get("listing_status")).upper(),
        status_group=text(item.get("listing_status_group")).upper(),
        status_label=text(item.get("listing_status_label")),
        auction_type={True: "Online", False: "In person"}.get(auction.get("is_online"), ""),
        auction_value=positive(summary.get("valuation"))
        or positive(record(item.get("valuation")).get("seller_current_value_amount")),
        loan_principal=positive(config.get("principal_original_amount")),
        lender=_party(parties, "BENEFICIARY") or _party(parties, "SERVICER"),
        property_type=text(summary.get("structure_type_code")).upper(),
        occupancy=text(config.get("occupancy_status")).upper(),
        beds=positive(summary.get("total_bedrooms")),
        baths=positive(summary.get("total_bathrooms")),
        sqft=whole(summary.get("living_size")),
        year_built=whole(summary.get("year_built")),
        owners=owners.split_owners(_party(parties, "TRUSTOR")),   # the borrower
    )
    if not deal.address:
        return None
    path = text(item.get("listing_page_path"))
    if path:
        deal.auction_url = web_url(path) or f"{SITE}/{path.lstrip('/')}"
    when = _auction_day(auction)
    if when:
        deal.auction_date = when.isoformat()
        deal.days_out = (when - today).days
    bid = positive(auction.get("starting_bid"))
    if bid is not None and bid <= placeholder_max:
        deal.nominal_bid = bid
    else:
        deal.opening_bid = bid
    expected = record(item.get("listing_summary")).get("show_opening_bid")
    deal.bid_expected = expected if isinstance(expected, bool) else None
    return deal


def is_scheduled(deal, cfg) -> bool:
    """The sale is still on the calendar: not sold, cancelled or unknown."""
    wanted = cfg["filters"]["listing_statuses"]
    return deal.status_group == "ACTIVE" and (not wanted or deal.status in wanted)


def _party(parties, role, key="party_name") -> str:
    for party in parties:
        if text(party.get("party_role")).upper() == role and text(party.get(key)):
            return text(party.get(key))
    return ""


# --- lookups by listing id ----------------------------------------------------

def lookup(client, listing_ids, today=None, placeholder_max=0) -> dict[str, Deal]:
    """The current state of listings the search did not return, by id."""
    today = today or date.today()
    found = {}
    for listing_id, node in _by_id(client, listing_ids, _LISTING_FIELDS, "tracked houses"):
        deal = to_deal(node, today, placeholder_max)
        if deal is not None:
            found[listing_id] = deal
    return found


def add_details(client, deals):
    """Fill sales history, assessed value, trustee and debt."""
    by_id = {d.listing_id: d for d in deals}
    for listing_id, node in _by_id(client, by_id, _DETAIL_FIELDS, "listing details"):
        apply_detail(by_id[listing_id], node)


def _by_id(client, listing_ids, fields, label):
    """Yield (id, data) for each listing that answers."""
    ids = [i for i in dict.fromkeys(listing_ids) if re.fullmatch(r"[A-Za-z0-9_-]{1,40}", i)]
    for start in range(0, len(ids), DETAIL_BATCH):
        batch = ids[start:start + DETAIL_BATCH]
        parts = "\n".join(f'q{n}: listing(listingId: "{i}") {{{fields}}}' for n, i in enumerate(batch))
        try:
            body = _graphql(client, {"operationName": _DETAIL_OP,
                                     "query": f"query {_DETAIL_OP} {{\n{parts}\n}}"})
        except Blocked as exc:
            log.warning("auction.com refused the request for %s (%s); skipping the rest", label, exc)
            return
        for n, listing_id in enumerate(batch):
            node = record(record(body.get("data")).get(f"q{n}"))
            if node:
                yield listing_id, node
        log.info("%s: %d of %d", label, min(start + DETAIL_BATCH, len(ids)), len(ids))


def apply_detail(deal, node):
    before = vars(deal).copy()
    _read_detail(deal, node)
    for name, value in before.items():      # a blank answer never erases what is known
        if getattr(deal, name) in (None, ""):
            setattr(deal, name, value)


def _read_detail(deal, node):
    deal.debt = positive(record(node.get("listing_configuration")).get("total_estimated_debt"))
    deal.report_url = web_url(record(node.get("primary_property")).get("vendor_report_url"))
    parties = records(node.get("parties"))
    roles = ("FORECLOSURE_ATTORNEY", "FORECLOSURE_ATTORNEY_CONTACT", "TRUSTEE")
    deal.trustee = next(filter(None, (_party(parties, r) for r in roles)), "")
    deal.trustee_phone = next(filter(None, (_party(parties, r, "party_phone") for r in roles)), "")

    collateral = record(record(node.get("external_information")).get("collateral"))
    for band in records(collateral.get("summary")):
        kind = text(band.get("type")).lower()
        if kind == "rental":
            deal.rent_estimate = positive(band.get("estimated"))
        elif kind == "composite":
            deal.value_low, deal.value_high = positive(band.get("low")), positive(band.get("high"))
    prop = record(collateral.get("property"))
    info = record(prop.get("info"))
    deal.assessed_value = positive(info.get("assessedvalue"))
    deal.annual_tax = positive(info.get("taxvalue"))
    deal.land_value = positive(info.get("landvalue"))
    deal.improvement_value = positive(info.get("improvementvalue"))
    deal.assessed_year = whole(info.get("assessedyear"))

    events = []
    for event in records(prop.get("historicaltransactions")):
        when = day(event.get("date"))
        entry = (when, text(event.get("type")).lower(), number(event.get("amount")) or None)
        if when and entry not in events:
            events.append(entry)
    events.sort(key=lambda e: e[0], reverse=True)
    deal.sales_history = "; ".join(
        when.isoformat() + (f" ${amount:,.0f}" if amount else "")
        + ("" if kind == "sold" else f" ({kind or 'unknown'})")
        for when, kind, amount in events
    )
    for when, kind, amount in events:
        if kind == "sold" and amount:
            deal.last_sale_price, deal.last_sale_date = amount, when.isoformat()
            break
