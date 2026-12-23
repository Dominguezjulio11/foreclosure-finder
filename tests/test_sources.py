import json

import pytest

from foreclosure_finder import auction_com, http, owners, zillow
from foreclosure_finder.models import address_key

from .helpers import TODAY, FakeSite, Response, cfg, deal, listing


def search(listings, site=None, **sections):
    site = site or FakeSite(listings)
    return auction_com.search(site, cfg(**sections), TODAY), site


# --- search ---

def test_listing_is_read():
    scan, _ = search([listing()])
    d = scan.deals[0]
    assert (d.address, d.state, d.county, d.days_out) == ("1 Example St", "TX", "Harris", 20)
    assert (d.opening_bid, d.auction_value, d.owners) == (180000, 300000, ["JANE SAMPLE"])
    assert d.auction_url == "https://www.auction.com/details/1"
    assert scan.complete


def test_placeholder_bid_is_not_a_bid():
    d = search([listing(bid=100)])[0].deals[0]
    assert d.opening_bid is None and d.nominal_bid == 100
    d = search([listing(bid=100)], filters={"placeholder_bid_max": 50})[0].deals[0]
    assert d.opening_bid == 100 and d.nominal_bid is None


@pytest.mark.parametrize("change", [
    {"status": "SOLD"}, {"status": ""}, {"group": "INACTIVE"}, {"value": 900000},
    {"days": 3}, {"days": 90}, {"type": "LAND"}, {"address": ""},
])
def test_unwanted_listings_are_dropped(change):
    assert search([listing(**change)])[0].deals == []


def test_seeks_past_early_auctions_and_misses_nothing():
    listings = [listing(n, days=n // 100) for n in range(6000)]
    scan, site = search(listings, filters={"days_out_min": 40, "days_out_max": 45})
    assert len(scan.deals) == 600 and scan.complete
    assert scan.pages < 8                      # not the 30 pages that exist


def test_states_are_searched_one_by_one():
    listings = [listing(1), listing(2, state="GA"), listing(3, state="OH")]
    scan, site = search(listings, filters={"states": ["TX", "GA", "OH"], "excluded_states": ["OH"]})
    assert {d.state for d in scan.deals} == {"TX", "GA"}
    assert [r["property_state"] for r in site.requests] == ["TX", "GA"]


def test_partial_scans_say_so():
    many = [listing(n) for n in range(500)]
    assert not search(many, scan={"max_pages": 1})[0].complete
    assert not search(many, site=FakeSite(many, page_fails_at=200))[0].complete


@pytest.mark.parametrize("content", [[], "?"])
def test_a_bad_page_is_not_the_end(content):
    many = [listing(n) for n in range(500)]
    scan, _ = search(many, site=FakeSite(many, page_fails_at=200, bad_content=content))
    assert len(scan.deals) == 200 and not scan.complete


def test_loose_date_order_is_tolerated():
    order = [n // 100 + (n * 7 % 3) for n in range(6000)]
    listings = [listing(n, days=days) for n, days in enumerate(order)]
    scan, _ = search(listings, filters={"days_out_min": 40, "days_out_max": 42})
    assert len(scan.deals) == sum(40 <= d <= 42 for d in order)


def test_lookup_by_id():
    found = auction_com.lookup(FakeSite([listing(1), listing(2)]), ["id2", "id9", 'x"y'], TODAY)
    assert list(found) == ["id2"] and found["id2"].address == "2 Example St"


def test_refusal_stops_the_scan():
    class Refuses:
        calls = 0

        def post(self, *args, **kwargs):
            self.calls += 1
            raise http.Blocked("HTTP 403")

    site = Refuses()
    scan, _ = search([], site=site, filters={"states": ["TX", "GA"]})
    assert not scan.complete and site.calls == 1


# --- detail ---

def test_details_are_filled_and_sales_sorted():
    d = deal()
    auction_com.apply_detail(d, {
        "listing_configuration": {"total_estimated_debt": 90000},
        "primary_property": {"vendor_report_url": "https://example.com/r.pdf"},
        "parties": [{"party_role": "FORECLOSURE_ATTORNEY", "party_name": "Sample Law",
                     "party_phone": "555-0100"}],
        "external_information": {"collateral": {
            "summary": [{"type": "rental", "estimated": 1800}],
            "property": {"info": {"assessedvalue": 210000, "taxvalue": 0},
                         "historicaltransactions": [
                             {"type": "sold", "amount": 100000, "date": "2010-05-01"},
                             {"type": "list", "amount": 250000, "date": "2021-02-01"},
                             {"type": "sold", "amount": 240000, "date": "2021-03-01"}]}}}})
    assert (d.last_sale_price, d.last_sale_date) == (240000, "2021-03-01")
    assert d.sales_history == "2021-03-01 $240,000; 2021-02-01 $250,000 (list); 2010-05-01 $100,000"
    assert (d.debt, d.rent_estimate, d.assessed_value, d.annual_tax) == (90000, 1800, 210000, None)
    assert (d.trustee, d.trustee_phone) == ("Sample Law", "555-0100")


def test_empty_detail_is_harmless():
    auction_com.apply_detail(deal(), {"external_information": None, "parties": "?"})


# --- owners ---

@pytest.mark.parametrize("raw, names", [
    ("JANE SAMPLE, A SINGLE WOMAN", ["JANE SAMPLE"]),
    ("Jane Sample and John Sample, husband and wife", ["Jane Sample", "John Sample"]),
    ("Jane Sample; John Sample", ["Jane Sample", "John Sample"]),
    ("JaneSample", ["Jane Sample"]),
    ("Pat McSample", ["Pat McSample"]),
    ("Estate of Jane Sample and John Sample", ["Estate of Jane Sample and John Sample"]),
    ("Unknown", []), (None, []),
])
def test_owner_names(raw, names):
    assert owners.split_owners(raw) == names


def test_entities():
    assert owners.is_entity("Sample Homes LLC") and owners.is_entity("The Sample Trust")
    assert not owners.is_entity("Jane Banks") and not owners.is_entity("Trusty Sample")


# --- zillow ---

def suggestion(number="1", street="Example Street", zip_code="77002", unit=None, zpid=5):
    return {"metaData": {"streetNumber": number, "streetName": street, "zipCode": zip_code,
                         "unitNumber": unit, "zpid": zpid}}


@pytest.mark.parametrize("change", [
    {"number": "11"}, {"street": "Other St"}, {"zip_code": "77003"}, {"zip_code": None}, {"unit": "4"},
])
def test_zillow_never_accepts_another_house(change):
    assert zillow.pick({"results": [suggestion(**change)]}, deal()) == ""


def test_zillow_match_ignores_spelling():
    assert zillow.pick({"results": [suggestion()]}, deal()) == "5"
    condo = deal(address="1 N Example St Unit 4")
    assert zillow.pick({"results": [suggestion(unit="4")]}, condo) == "5"
    assert zillow.pick({"results": [suggestion()]}, condo) == ""


@pytest.mark.parametrize("ours, theirs, same", [
    ("100 San Jose St", "100 San Pedro Ave", False),
    ("100 Oak St", "100 Oak Ave", False),
    ("100 N Main St", "100 S Main St", False),
    ("100 Highway 6", "100 Highway 90", False),
    ("100 State Highway 6", "100 State Highway 71", False),
    ("100 Avenue J", "100 Avenue K", False),
    ("100 County Road 12", "100 County Road 14", False),
    ("12 Oak St B", "12 Oak St C", False),
    ("12 Oak St B", "12 Oak St # B", True),
    ("5 Oak St Unit 1-12", "5 Oak St # 11-2", False),
    ("5 Oak St Unit 3-B", "5 Oak St # 3B", True),
    ("100 5th St", "100 6th St", False),
    ("100 North Main Street", "100 N Main St", True),
    ("100 Main St NW", "100 Main St", True),
    ("100 Oak", "100 Oak Dr", True),
    ("100 N St", "100 N St", True),
    ("100 N St", "100 S St", False),
    ("100 Broadway", "100 Broadway", True),
])
def test_same_house(ours, theirs, same):
    assert zillow.same_house(theirs, "77002", deal(address=ours)) == same


def test_unclear_zillow_match_is_refused():
    north, south = suggestion(street="N Example St", zpid=1), suggestion(street="S Example St", zpid=2)
    assert zillow.pick({"results": [north, south]}, deal()) == ""
    assert zillow.pick({"results": [north, suggestion(zpid=3)]}, deal()) == "3"


def zillow_page(**home):
    home = {"address": {"streetAddress": "1 Example St", "zipcode": "77002"}, "zestimate": 310000,
            **home}
    cache = json.dumps({"query": {"property": home}})
    data = {"props": {"pageProps": {"componentProps": {"gdpClientCache": cache}}}}
    return f'<script id="__NEXT_DATA__" type="application/json">{json.dumps(data)}</script>'


class ZillowSite:
    def __init__(self, page):
        self.page, self.calls = page, 0

    def get(self, url, params=None):
        self.calls += 1
        return Response({"results": [suggestion()]}) if params else self.page


def test_zillow_value_is_read():
    d = deal()
    assert zillow.Zillow(ZillowSite(Response(text=zillow_page(livingArea=1500)))).add_value(d)
    assert (d.zestimate, d.sqft) == (310000, 1500)


def test_zillow_page_of_another_house_is_ignored():
    d = deal()
    page = zillow_page(address={"streetAddress": "9 Other St", "zipcode": "77002"})
    assert not zillow.Zillow(ZillowSite(Response(text=page))).add_value(d)
    assert d.zestimate is None and d.zillow_url == ""


def test_zillow_stops_after_a_refusal():
    site = ZillowSite(Response(text="<div id='px-captcha'>"))
    source = zillow.Zillow(site)
    source.add_value(deal())
    source.add_value(deal(2))
    assert source.blocked and site.calls == 2


# --- http ---

def test_client_paces_and_reports_refusals():
    class Session:
        headers = {}

        def request(self, method, url, **kwargs):
            return Response({}, status=429 if "no" in url else 200)

    waits = []
    client = http.Client((2, 4), session=Session(), sleep=waits.append)
    client.get("https://example.com/yes")
    assert waits == []
    with pytest.raises(http.Blocked):
        client.get("https://example.com/no")
    assert len(waits) == 1 and 2 <= waits[0] <= 4
    with pytest.raises(http.Blocked):
        client.get("https://example.com/yes")      # not asked again
    assert len(waits) == 1
    assert client.get("https://example.org/yes").status_code == 200


def test_address_key_survives_spreadsheets():
    assert address_key("12 North Oak Street.", "01234") == address_key("12 N OAK ST", 1234.0)
