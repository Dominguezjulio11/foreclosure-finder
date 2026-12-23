"""Invented listings and a fake website. Nothing here touches the network."""
import json
import re
from datetime import date, timedelta

from foreclosure_finder import config
from foreclosure_finder.models import Deal

TODAY = date(2030, 1, 10)


SETTINGS = {
    "filters": {"days_out_min": 7, "days_out_max": 45, "value_min": 100000, "value_max": 500000,
                "excluded_property_types": ["LAND"]},
    "valuation": {"offer_pct": 70, "repair_cost": 30000, "fee": 10000},
    "scan": {"max_new_per_run": None},
}


def cfg(base_dir=".", **sections):
    for name, values in SETTINGS.items():
        if isinstance(sections.get(name, {}), dict):
            sections[name] = {**values, **sections.get(name, {})}
    return config.build(sections, base_dir)


def listing(n=1, days=20, **changes):
    """One search result, shaped like the site's response."""
    values = dict(value=300000, bid=180000, state="TX", owner="JANE SAMPLE", status="SALE_PENDING",
                  group="ACTIVE", type="SINGLE_FAMILY_HOME", address=f"{n} Example St", zip="77002",
                  beds=3)
    values.update(changes)
    return {
        "listing_id": f"id{n}", "listing_status": values["status"],
        "listing_status_group": values["group"], "listing_page_path": f"/details/{n}",
        "listing_summary": {"show_opening_bid": True},
        "listing_configuration": {"occupancy_status": "VACANT", "principal_original_amount": 200000},
        "auction": {"auction_date": (TODAY + timedelta(days=days)).isoformat(),
                    "starting_bid": values["bid"]},
        "parties": [{"party_role": "TRUSTOR", "party_name": values["owner"]}],
        "primary_property": {"summary": {
            "valuation": values["value"], "structure_type_code": values["type"],
            "total_bedrooms": values["beds"], "total_bathrooms": 2, "living_size": 1500,
            "year_built": 1990, "apn": "000-000", "street_address": values["address"],
            "address": {"municipality": "Houston", "country_primary_subdivision": values["state"],
                        "country_secondary_subdivision": "Harris", "postal_code": values["zip"]}}},
    }


def deal(n=1, **changes):
    values = dict(listing_id=f"id{n}", address=f"{n} Example St", city="Houston", state="TX",
                  zip_code="77002", auction_date=(TODAY + timedelta(days=20)).isoformat(),
                  days_out=20, status="SALE_PENDING", status_group="ACTIVE", opening_bid=180000.0,
                  auction_value=300000.0, owners=["JANE SAMPLE"], property_type="SINGLE_FAMILY_HOME")
    values.update(changes)
    return Deal(**values)


class Response:
    def __init__(self, body=None, text="", status=200, content=b""):
        self.status_code, self.content = status, content
        self.text = text or json.dumps(body)

    def json(self):
        return json.loads(self.text)


class FakeSite:
    """Answers the search the way the site does: sorted, paged, per state."""

    def __init__(self, listings, page_fails_at=None, bad_content=None):
        self.listings = listings
        self.bad_content = bad_content      # what a failing page holds; None = no answer
        self.page_fails_at = page_fails_at
        self.requests = []

    def post(self, url, json):
        filters = json.get("variables", {}).get("filters")
        if filters is None:
            by_id = {x["listing_id"]: x for x in self.listings}
            asked = re.findall(r'(q\d): listing\(listingId: "(\w+)"\)', json["query"])
            return Response({"data": {alias: by_id.get(i) for alias, i in asked}})
        self.requests.append(filters)
        offset, limit = int(filters["offset"]), int(filters["limit"])
        if self.page_fails_at is not None and limit > 1 and offset >= self.page_fails_at:
            if self.bad_content is None:
                return None
            return Response({"data": {"seek_listings_from_filters": {
                "total_count": len(self.listings), "content": self.bad_content}}})
        state = filters.get("property_state")
        rows = [x for x in self.listings if not state or state == x["primary_property"]["summary"]
                ["address"]["country_primary_subdivision"]]
        return Response({"data": {"seek_listings_from_filters": {
            "total_count": len(rows), "content": rows[offset:offset + limit]}}})

    def get(self, url, **kwargs):
        return None
