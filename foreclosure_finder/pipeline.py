"""One run: search, look up details, value, filter, update the workbook."""
from __future__ import annotations

import logging
from dataclasses import fields
from datetime import date

from . import auction_com, plugins, valuation, workbook
from .config import resolve
from .http import Client
from .models import Deal
from .parse import day, money
from .zillow import Zillow

log = logging.getLogger(__name__)


class RunFailed(Exception):
    """The run could not finish; the workbook was not touched."""


def run(cfg, limit=None, dry_run=False, client=None, today=None):
    """Returns (houses that passed, workbook summary or None for a dry run)."""
    path = resolve(cfg, cfg["output"]["workbook"])
    mods = plugins.load(cfg)
    sheet = workbook.read(cfg, path)           # also fails early on an unusable file
    scan_cfg = cfg["scan"]
    client = client or Client(scan_cfg["delay_seconds"], scan_cfg["timeout_seconds"],
                              user_agent=scan_cfg["user_agent"])

    use_site = cfg["sources"]["auction_com"]
    if not use_site and not any(callable(getattr(m, "find", None)) for m in mods):
        raise RunFailed("sources.auction_com is false and no plugin has a find() function, so "
                        "there is nowhere to look")
    scan = auction_com.search(client, cfg, today) if use_site else auction_com.Scan()
    _find_more(scan, mods, cfg, today or date.today())
    if not scan.scanned:
        raise RunFailed("no listings came back, so nothing was changed. Try again later; if it "
                        "keeps happening the site may have changed.")
    for deal in scan.deals:
        if deal.key() not in sheet.rows:     # same listing, address spelled differently
            deal.row_key = sheet.by_id.get(deal.listing_id, "")
    found = {deal.key(): deal for deal in scan.deals}
    log.info("%d listings read, %d houses match your filters", scan.scanned, len(found))

    # A run cut short by --limit proves nothing about the houses it did not reach.
    result = workbook.Result(complete=scan.complete and limit is None)
    result.skipped = len(found.keys() & sheet.never_again)
    current = [d for k, d in found.items() if k in sheet.rows]
    new = workbook.order(
        [d for k, d in found.items() if k not in sheet.rows and k not in sheet.never_again],
        scan_cfg["new_first"], cfg)
    result.waiting = {d.key(): d for d in current + new}

    # Rows you are working stay up to date even when the search misses them.
    missed = {listing_id: key for key, listing_id in sheet.tracked.items() if key not in found}
    if use_site and limit is None and missed:
        looked_up = auction_com.lookup(
            client, missed, today, cfg["filters"]["placeholder_bid_max"])
        result.tracked = {missed[i]: deal for i, deal in looked_up.items()}

    room = _Room(limit)
    check = _Checker(cfg, client, mods, sheet)
    batch = room.take(current)
    for key, deal in result.tracked.items():
        deal.row_key = key
    check(batch + list(result.tracked.values()))
    for deal in batch:
        _record(result, deal, check)
    for key, deal in result.tracked.items():
        if id(deal) in check.rejected:
            _add_flag(deal, cfg)

    # New houses are checked in groups until enough of them pass.
    wanted = scan_cfg["max_new_per_run"]
    added = 0
    while new and (wanted is None or added < wanted):
        batch = room.take(new if wanted is None else new[:wanted - added])
        if not batch:
            break
        new = new[len(batch):]
        check(batch)
        for deal in batch:
            added += _record(result, deal, check)
    if result.waiting:
        log.info("%d matching houses left for a later run", len(result.waiting))

    if dry_run:
        return result.deals, None
    result.scanned, result.matched = scan.scanned, len(found)
    csv_path = cfg["output"]["csv"]
    summary = workbook.update(cfg, result, path, today, csv_path and resolve(cfg, csv_path))
    cfg["stats"] = workbook.stats(result, summary)
    for _ in plugins.call(mods, "finish", summary.path, result.deals, cfg):
        pass
    return result.deals, summary


class _Room:
    """Hands out at most ``limit`` houses in total."""

    def __init__(self, limit):
        self.left = limit

    def take(self, deals):
        if self.left is None:
            return list(deals)
        taken = deals[:self.left]
        self.left -= len(taken)
        return taken


class _Checker:
    """Looks up, values and filters houses. ``rejected`` maps id(deal) -> why."""

    def __init__(self, cfg, client, mods, sheet):
        self.cfg, self.client, self.mods, self.sheet = cfg, client, mods, sheet
        self.zillow = Zillow(client)
        self.rejected = {}

    def __call__(self, deals):
        if self.cfg["sources"]["listing_details"]:
            auction_com.add_details(self.client, deals)
        for i, deal in enumerate(deals, 1):
            if self.cfg["sources"]["zillow"] and auction_com.is_scheduled(deal, self.cfg):
                self.zillow.add_value(deal)
            for _ in plugins.call(self.mods, "enrich", deal, self.cfg):
                pass
            plugins.tidy(deal)
            # What you typed in your own columns is there for your formulas.
            deal.extra.update(self.sheet.typed.get(deal.key(), {}))
            valuation.compute(deal, self.cfg)
            why = valuation.reject_listing(deal, self.cfg) or valuation.reject_final(deal, self.cfg)
            if not why and any(
                    answer is False for answer in plugins.call(self.mods, "keep", deal, self.cfg)):
                why = "plugin"
            if why:
                self.rejected[id(deal)] = why
            log.info("[%d/%d] %s: %s", i, len(deals), deal.label(), why or money(deal.value))


def _record(result, deal, check) -> bool:
    result.waiting.pop(deal.key(), None)
    why = check.rejected.get(id(deal))
    if why:
        result.rejected[deal.key()] = (why, deal)
        _add_flag(deal, check.cfg)
    else:
        result.deals.append(deal)
    return not why


def _add_flag(deal, cfg):
    labels = cfg["output"]["labels"]
    if auction_com.is_scheduled(deal, cfg):
        if labels["outside_filters"]:
            deal.flags.append(labels["outside_filters"])
    elif labels["not_scheduled"]:
        deal.flags.append(f"{labels['not_scheduled']} ({deal.status.replace('_', ' ') or 'UNKNOWN'})")


def _find_more(scan, mods, cfg, today):
    """Add houses from plugins that have a find() function."""
    houses, worked = plugins.find(mods, cfg)
    scan.complete = scan.complete and worked     # else a missing house proves nothing
    listed = {deal.key(): deal for deal in scan.deals}
    for deal in houses:
        scan.scanned += 1
        when = day(deal.auction_date)
        if when:
            deal.auction_date, deal.days_out = when.isoformat(), (when - today).days
        # Unless the plugin says otherwise, the sale is on.
        deal.status = deal.status or next(iter(cfg["filters"]["listing_statuses"]), "")
        deal.status_group = deal.status_group or "ACTIVE"
        if deal.key() in listed:                 # same house: only fill the gaps
            first = listed[deal.key()]
            for f in fields(Deal):
                if getattr(first, f.name) in (None, "", [], {}):
                    setattr(first, f.name, getattr(deal, f.name))
            continue
        why = valuation.reject_listing(deal, cfg)
        if why:
            log.debug("skip %s: %s", deal.label(), why)
        else:
            scan.deals.append(deal)
            listed[deal.key()] = deal
