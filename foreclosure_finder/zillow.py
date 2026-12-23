"""Second opinion on value from the public Zillow page of the same house.

A match needs the same house number, street and ZIP. No match leaves the
columns blank: a missing value is better than another house's value.
"""
from __future__ import annotations

import json
import logging
import re
from typing import NamedTuple

from .http import Blocked, json_body
from .models import address_words, zip5
from .parse import positive, record, records, text, whole

log = logging.getLogger(__name__)

_SUGGEST = "https://www.zillowstatic.com/autocomplete/v3/suggestions"
_PAGE = "https://www.zillow.com/homedetails/{}_zpid/"
_DATA = re.compile(r'<script[^>]+id="__NEXT_DATA__"[^>]*>(.*?)</script>', re.S)
_DIRECTIONS = {"N", "S", "E", "W", "NE", "NW", "SE", "SW"}
_SUFFIXES = set(
    "ST AVE BLVD DR LN RD CT PL CIR TER HWY PKWY TRL WAY LOOP RUN PASS PATH ROW SQ COVE CV "
    "PT XING ALY BND RDG HTS HL HLS VW".split())


class Zillow:
    """Stops asking for the rest of the run once the site refuses a request."""

    def __init__(self, client):
        self.client = client
        self.blocked = False

    def add_value(self, deal) -> bool:
        if self.blocked:
            return False
        try:
            return self._lookup(deal)
        except Blocked as exc:
            self.blocked = True
            log.warning("Zillow refused the request (%s); no more Zillow lookups this run", exc)
            return False

    def _lookup(self, deal) -> bool:
        response = self.client.get(
            _SUGGEST, params={"q": deal.label(), "resultTypes": "allAddress", "resultCount": 5})
        zpid = pick(json_body(response), deal)
        if not zpid:
            log.info("Zillow: no match for %s", deal.label())
            return False
        url = _PAGE.format(zpid)
        response = self.client.get(url)
        if response is None or response.status_code != 200:
            return False
        if "px-captcha" in response.text:
            raise Blocked("captcha page")
        home = parse_home(response.text)
        place = record(home.get("address"))
        if not home or not same_house(place.get("streetAddress"), place.get("zipcode"), deal):
            log.info("Zillow: no usable page for %s", deal.label())
            return False
        deal.zillow_url = url
        deal.zestimate = positive(home.get("zestimate")) or deal.zestimate
        deal.sqft = deal.sqft or whole(home.get("livingArea"))
        deal.beds = deal.beds or positive(home.get("bedrooms"))
        deal.baths = deal.baths or positive(home.get("bathrooms"))
        return deal.zestimate is not None


def pick(body, deal) -> str:
    """The id of the suggestion that is this house, or "". When only looser
    matches exist ("Main St" for "N Main St"), there must be exactly one."""
    exact, loose = [], []
    for item in records(record(body).get("results")):
        meta = record(item.get("metaData"))
        unit = text(meta.get("unitNumber"))
        street = " ".join(filter(None, (text(meta.get("streetNumber")), text(meta.get("streetName")),
                                        unit and f"# {unit}")))
        zpid = text(meta.get("zpid"))
        if zpid.isdigit() and same_house(street, meta.get("zipCode"), deal):
            (exact if _parts(street) == _parts(deal.address) else loose).append(zpid)
    matches = set(exact or loose)
    return matches.pop() if len(matches) == 1 else ""


def same_house(street, zip_code, deal) -> bool:
    """Same ZIP, number, street name and unit. A missing suffix or direction
    on one side is fine; a different one is another street."""
    if not deal.zip_code or zip5(zip_code) != zip5(deal.zip_code):
        return False
    theirs, ours = _parts(street), _parts(deal.address)
    return (bool(ours.number and ours.name)
            and (theirs.number, theirs.name, theirs.unit) == (ours.number, ours.name, ours.unit)
            and all(not a or not b or a == b for a, b in (
                (theirs.suffix, ours.suffix), (theirs.direction, ours.direction))))


class _Address(NamedTuple):
    number: str = ""
    direction: str = ""
    name: str = ""
    suffix: str = ""
    unit: str = ""


def _parts(address) -> _Address:
    line = str(address or "").upper()
    unit = ""
    match = re.search(r"(?:#|\b(?:APT|UNIT|STE|SUITE)\b\.?)\s*#?\s*([A-Z0-9-]+)\s*$", line)
    if match:
        unit, line = re.sub(r"(?<=\d)-(?=[A-Z])|(?<=[A-Z])-(?=\d)", "", match.group(1)), line[:match.start()]
    words = address_words(line)
    if len(words) < 2 or not words[0][0].isdigit():
        return _Address()
    number, words = words[0], words[1:]
    direction = suffix = ""
    if len(words) > 1 and words[0] in _DIRECTIONS and words[1] not in _SUFFIXES:
        direction, words = words[0], words[1:]
    if len(words) > 1 and words[-1] in _DIRECTIONS and words[-2] in _SUFFIXES and len(words) > 2:
        direction, words = direction + words[-1], words[:-1]
    if (not unit and len(words) > 2 and words[-2] in _SUFFIXES
            and re.fullmatch(r"\d+[A-Z]?|[A-Z]", words[-1])):
        unit, words = words[-1], words[:-1]      # "12 Oak St 3", "12 Oak St B"
    if len(words) > 1 and words[-1] in _SUFFIXES:
        suffix, words = words[-1], words[:-1]
    return _Address(number, direction, " ".join(words), suffix, unit)


def parse_home(html) -> dict:
    match = _DATA.search(html or "")
    if not match:
        return {}
    try:
        props = record(record(json.loads(match.group(1)).get("props")).get("pageProps"))
        cache = record(props.get("componentProps")).get("gdpClientCache")
        cache = json.loads(cache) if isinstance(cache, str) else cache
    except (ValueError, AttributeError):
        return {}
    for entry in record(cache).values():
        home = record(record(entry).get("property"))
        if home:
            return home
    return {}
