"""The tracked spreadsheet: merge a run into it without losing typed work.

Rules, per column (see COLUMNS):
  yours   - what is on the sheet always wins; a run only fills a blank cell
  live    - always replaced, even by a blank (dates, prices, computed numbers)
  record  - replaced by a new value, kept when the run found nothing
"""
from __future__ import annotations

import csv
import logging
import os
import re
import shutil
from collections import Counter
from copy import copy
from dataclasses import dataclass, field, replace
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Callable

from openpyxl import Workbook, load_workbook
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.comments import Comment
from openpyxl.formatting.rule import FormulaRule
from openpyxl.formula.translate import Translator, TranslatorError
from openpyxl.styles import Font, PatternFill
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.datavalidation import DataValidation
from openpyxl.worksheet.formula import ArrayFormula

from .models import address_key, zip5
from .parse import day, web_url

log = logging.getLogger(__name__)

RESERVED = ("Archived On", "Archive Reason")
SETTINGS_TAB = "_columns"     # hidden; remembers what each tab and header is
_LOG_HEADERS = ("run", "read", "matched", "passed", "rejected", "waiting", "added", "updated",
                "archived", "skipped", "total", "complete")
_STATUS_REASON = "status: "
# Kept even when unlisted in the settings, because only people fill them.
_TYPED = ("Phone", "Notes")

_FORMATS = {"money": "$#,##0", "pct": "0.0", "int": "0", "decimal": "0.#", "number": "#,##0.####", "zip": "@"}


class WorkbookError(Exception):
    """A problem with the spreadsheet file, worded for the user."""


@dataclass(frozen=True)
class Column:
    get: Callable
    kind: str = "text"       # text | money | pct | int | decimal | link | zip
    rule: str = "record"     # yours | live | record
    width: int = 14


def _attr(name, **options):
    return Column(lambda deal: getattr(deal, name), **options)


COLUMNS: dict[str, Column] = {
    "Status": Column(lambda d: "", rule="yours", width=13),
    "Owner": Column(lambda d: "; ".join(d.owners), rule="yours", width=28),
    "Phone": _attr("phone", rule="yours", width=16),
    "Address": _attr("address", width=30),
    "City": _attr("city", width=16),
    "State": _attr("state", width=7),
    "Zip": _attr("zip_code", kind="zip", width=8),
    "County": _attr("county"),
    "APN": _attr("apn", width=18),
    "Days Out": _attr("days_out", kind="int", rule="live", width=9),
    "Auction Date": _attr("auction_date", rule="live", width=12),
    "Opening Bid": _attr("opening_bid", kind="money", rule="live"),
    "Value": _attr("value", kind="money", rule="live"),
    "Margin": _attr("margin", kind="money", rule="live"),
    "Max Offer": _attr("max_offer", kind="money", rule="live"),
    "Suggested Offer": _attr("suggested_offer", kind="money", rule="live", width=15),
    "Flags": Column(lambda d: "; ".join(d.flags), rule="live", width=34),
    "Notes": Column(lambda d: "", rule="yours", width=36),
    "Auction Value": _attr("auction_value", kind="money", rule="live"),
    "Zestimate": _attr("zestimate", kind="money", rule="live"),
    "Value Sources": Column(lambda d: (d.auction_value is not None) + (d.zestimate is not None),
                            kind="int", rule="live"),
    "Value Low": _attr("value_low", kind="money"),
    "Value High": _attr("value_high", kind="money"),
    "Placeholder Bid": _attr("nominal_bid", kind="money", rule="live", width=16),
    "Value Spread %": _attr("value_spread_pct", kind="pct", rule="live"),
    "Est. Debt": _attr("debt", kind="money"),
    "Est. Equity %": _attr("equity_pct", kind="pct"),
    "Loan Margin": _attr("loan_margin", kind="money", rule="live"),
    "Loan Principal": _attr("loan_principal", kind="money"),
    "Lender": _attr("lender", width=26),
    "Last Sale Price": _attr("last_sale_price", kind="money", width=15),
    "Last Sale Date": _attr("last_sale_date"),
    "Sales History": _attr("sales_history", width=40),
    "Assessed Value": _attr("assessed_value", kind="money", width=15),
    "Assessed Year": _attr("assessed_year", kind="int"),
    "Land Value": _attr("land_value", kind="money"),
    "Improvement Value": _attr("improvement_value", kind="money", width=18),
    "Annual Tax": _attr("annual_tax", kind="money", width=12),
    "Rent Estimate": _attr("rent_estimate", kind="money"),
    "Occupancy": _attr("occupancy", width=12),
    "Type": _attr("property_type", width=22),
    "Beds": _attr("beds", kind="decimal", width=7),
    "Baths": _attr("baths", kind="decimal", width=7),
    "Sqft": _attr("sqft", kind="int", width=8),
    "Year Built": _attr("year_built", kind="int", width=10),
    "Trustee": _attr("trustee", width=26),
    "Trustee Phone": _attr("trustee_phone", width=16),
    "Auction Link": _attr("auction_url", kind="link", width=30),
    "Zillow Link": _attr("zillow_url", kind="link", width=30),
    "Report PDF": _attr("report_url", kind="link", width=30),
    "Auction Type": _attr("auction_type"),
    "Status Label": _attr("status_label", rule="live"),
    "Listing Status": _attr("status", rule="live", width=22),
    "Listing Id": _attr("listing_id", width=12),
    "Date Added": Column(lambda d: "", rule="yours", width=12),
    "Last Seen": Column(lambda d: "", rule="live", width=12),
    "Times Seen": Column(lambda d: "", kind="int", rule="yours", width=11),
}


class Columns(dict):
    """The columns as the settings describe them, plus the tab names. Any name
    that is not built in is a column of the user's own."""

    def __init__(self, cfg):
        super().__init__(COLUMNS)
        out = cfg["output"]
        self.sheet, self.archive = out["sheet"], out["archive_sheet"]
        self.automatic = {n for n, c in COLUMNS.items() if c.rule != "yours"} | {
            item["name"] for item in cfg["metrics"]}
        self.titles = {n: o["title"] for n, o in out["column_options"].items() if "title" in o}
        kinds = {"money": "money", "percent": "pct", "number": "number", "text": "text",
                 "link": "link"}
        for item in cfg["metrics"]:
            if item["name"] in COLUMNS:
                self[item["name"]] = replace(COLUMNS[item["name"]], rule="live")
            else:
                self[item["name"]] = Column(
                    lambda deal, name=item["name"]: deal.metrics.get(name),
                    kind=kinds[item["format"]], rule="live")
        for name, option in out["column_options"].items():
            changes = {"width": option["width"]} if "width" in option else {}
            if "format" in option:
                changes["kind"] = kinds[option["format"]]
            if "refresh" in option:
                changes["rule"] = {"never": "yours", "found": "record", "always": "live"}[
                    option["refresh"]]
            self[name] = replace(self[name], **changes)

    def title(self, name) -> str:
        return self.titles.get(name, name)

    def __missing__(self, name):
        return Column(lambda deal: deal.extra.get(name), rule="yours", width=18)


@dataclass
class Result:
    """What one run learned, as handed to ``update``."""
    deals: list = field(default_factory=list)      # houses that passed everything
    waiting: dict = field(default_factory=dict)    # key -> deal still listed but not checked this run
    rejected: dict = field(default_factory=dict)   # key -> (why it failed the filters, deal)
    tracked: dict = field(default_factory=dict)    # key -> deal, for worked rows the search missed
    skipped: int = 0                               # houses left out because you archived them
    scanned: int = 0
    matched: int = 0
    complete: bool = True                          # False = absence from the run proves nothing


@dataclass
class Summary:
    path: Path
    added: int = 0
    updated: int = 0
    archived: int = 0
    skipped: int = 0
    total: int = 0


@dataclass
class Sheet:
    """What a run needs to know about the existing workbook."""
    rows: set              # keys on the sheet
    tracked: dict          # key -> listing id, for rows someone is working
    never_again: set       # keys archived by status
    by_id: dict            # listing id -> key, archived rows included
    typed: dict            # key -> {your own column: what is in it}


class Row(dict):
    """Column name -> value, plus what a plain value cannot carry."""

    def __init__(self, *args):
        super().__init__(*args)
        self.formulas = {}    # column -> the cell the formula was in
        self.arrays = set()   # which of those are array formulas
        self.comments = {}
        self.links = {}       # hyperlinks in the user's own columns


# --- merge --------------------------------------------------------------------

def update(cfg, result, path, today=None, csv_path=None) -> Summary:
    out, path = cfg["output"], Path(path)
    cols = Columns(cfg)
    labels = out["labels"]
    not_found = labels["not_found"]
    today = today or date.today()
    stamp = today.isoformat()
    on_run = {s["name"]: s["on_run"] for s in out["statuses"]}
    fresh_status = next(s["name"] for s in out["statuses"] if s["on_run"] == "new")

    book, rows, on_sheet = _open(path, cols, out["columns"])
    incoming = {deal.key(): deal for deal in result.deals}
    never_again, past, _ = _archive_index(book, out["columns"], cols)
    returning = [past[key] for key in incoming if key in past]
    names = out["columns"] + [c for c in on_sheet if c not in out["columns"] and c not in COLUMNS]
    names = [c for c in names if c in out["columns"] or c not in cols.retired]
    names += [c for c in _TYPED if c not in names
              and any(not _blank(r.get(c)) for r in rows + returning)]
    if on_sheet and on_sheet != names and any(r.formulas for r in rows):
        log.warning("columns moved; check any formulas you typed on the sheet")
    summary, kept, archived = Summary(path, skipped=result.skipped), [], []
    unknown = set()

    for row in rows:
        key = address_key(row.get("Address"), row.get("Zip"))
        status = str(row.get("Status") or "").strip().upper() or fresh_status
        row["Status"] = status
        if status not in on_run:
            unknown.add(status)
        rule = on_run.get(status, "keep")   # a status typed by hand counts as worked
        why, rejected = result.rejected.get(key, ("", None))
        deal = incoming.pop(key, None)
        if rule == "archive":
            archived.append((_STATUS_REASON + status, row))
            never_again.add(key)
            continue
        if deal is None and rule == "keep":
            deal = result.tracked.get(key) or rejected
        if deal is not None:
            kept.append(_refresh(row, deal, names, stamp, cols, cfg))
            summary.updated += 1
            continue

        if key in result.waiting:
            row["Times Seen"] = _times_seen(row, stamp)
            row["Last Seen"] = stamp
            row["Auction Date"] = result.waiting[key].auction_date
        when = day(row.get("Auction Date"))
        if when:
            row["Days Out"] = (when - today).days
        # The search never returns a house outside the window; that is not "gone".
        aged_out = out["archive_outside_window"] == "none" and not _in_window(cfg, row)
        if key in result.waiting:
            pass
        elif rule == "new" and (rejected or result.complete and not aged_out):
            text = ": ".join(filter(None, (labels["rejected"], why))) if rejected else labels["gone"]
            archived.append((text or "", row))
            continue
        elif result.complete and not_found and not_found not in str(row.get("Flags") or ""):
            row["Flags"] = "; ".join(filter(None, (str(row.get("Flags") or ""), not_found)))
        kept.append(row)
    if unknown:
        log.warning("statuses not in your settings, treated as on_run: keep: %s",
                    ", ".join(sorted(unknown)))

    for key, deal in incoming.items():
        if key in never_again:
            continue
        row = Row({name: _value(name, deal, cols) for name in names})
        before = past.get(key, Row())     # work typed before it was archived
        for name in names:
            if cols[name].rule != "yours":
                continue
            if not _blank(before.get(name)):
                row[name] = before[name]
            for ours, theirs in ((row.comments, before.comments), (row.links, before.links)):
                if name in theirs:
                    ours[name] = theirs[name]
        row.update({"Status": fresh_status, "Last Seen": stamp})
        row["Date Added"] = row.get("Date Added") or stamp
        row["Times Seen"] = (row.get("Times Seen") or 0) + 1
        kept.append(row)
        summary.added += 1

    kept, aged = _split_window(cfg, kept, on_run)
    archived += aged
    groups = {s["name"]: i for i, s in enumerate(out["statuses"])}
    for item in reversed(out["sort"]):      # stable, so the first one listed matters most
        _sort(kept, item)
    kept.sort(key=lambda r: groups.get(r["Status"], len(groups)))
    summary.archived, summary.total = len(archived), len(kept)

    if path.exists():
        _backup(path, stamp, out["backups"])
    _write_sheet(book, names, kept, out["statuses"], cols)
    _append_archive(book, names, archived, stamp, cols)
    if out["run_log_sheet"]:
        _log_run(book, out["run_log_sheet"], {"run": stamp, **stats(result, summary)})
    _remember(book, names, cols)
    summary.path = _save(book, path, stamp)
    if csv_path:
        try:
            _write_csv(Path(csv_path), names, kept, cols)
        except OSError as exc:
            log.warning("could not write %s (%s); is it open in another program? "
                        "The spreadsheet was saved.", csv_path, exc)
    return summary


def stats(result, summary) -> dict:
    """Counts for the run log, and for plugins as cfg["stats"]."""
    return {"read": result.scanned, "matched": result.matched, "passed": len(result.deals),
            "rejected": len(result.rejected), "waiting": len(result.waiting),
            "added": summary.added, "updated": summary.updated, "archived": summary.archived,
            "skipped": summary.skipped, "total": summary.total,
            "complete": "yes" if result.complete else "no"}


def order(deals, columns, cfg) -> list:
    """Deals sorted by column names, "-" for largest first."""
    cols = Columns(cfg)
    rows = [{"deal": deal, **{c.lstrip("-"): _value(c.lstrip("-"), deal, cols) for c in columns}}
            for deal in deals]
    for item in reversed(columns):
        _sort(rows, item)
    return [row["deal"] for row in rows]


def read(cfg, path) -> Sheet:
    on_run = {s["name"]: s["on_run"] for s in cfg["output"]["statuses"]}
    cols = Columns(cfg)
    book, rows, _ = _open(Path(path), cols, cfg["output"]["columns"])
    never_again, _, by_id = _archive_index(book, cfg["output"]["columns"], cols)
    sheet = Sheet(set(), {}, never_again, by_id, {})
    # Only what a run would not replace; the rest is worked out afresh.
    own = [c for c in cfg["output"]["columns"] if c not in cols and cols[c].rule == "yours"]
    own += [c for c in cols if c not in COLUMNS and cols[c].rule == "yours"]
    for row in rows:
        key = address_key(row.get("Address"), row.get("Zip"))
        status = str(row.get("Status") or "").strip().upper()
        rule = on_run.get(status, "keep") if status else "new"
        sheet.rows.add(key)
        sheet.typed[key] = {c: row[c] for c in own
                            if not _blank(row.get(c)) and c not in row.formulas}
        listing_id = _listing_id(row)
        if listing_id:
            sheet.by_id[listing_id] = key
        if rule == "archive":
            sheet.never_again.add(key)
        elif rule == "keep" and listing_id:
            sheet.tracked[key] = listing_id
    return sheet


def _listing_id(row) -> str:
    """As text; a spreadsheet may have turned it into 123.0."""
    return re.sub(r"\.0+$", "", str(row.get("Listing Id") or "").strip())


def _value(name, deal, cols):
    col = cols[name]
    value = col.get(deal)
    return web_url(value) if col.kind == "link" else value


def _blank(value) -> bool:
    return value is None or not str(value).strip()


def _refresh(row, deal, names, stamp, cols, cfg) -> dict:
    merged = copy(row)
    for name in names:
        rule, new, old = cols[name].rule, _value(name, deal, cols), row.get(name)
        if rule == "live" or (_blank(old) if rule == "yours" else not _blank(new)):
            merged[name] = new
    value, debt = deal.value, row.get("Est. Debt") if deal.debt is None else deal.debt
    if (value and isinstance(debt, (int, float))   # kept debt, new value
            and "Est. Equity %" not in cfg["compiled"]["metrics"]):
        merged["Est. Equity %"] = round((value - debt) / value * 100, 1)
    merged["Times Seen"] = _times_seen(row, stamp)
    merged["Last Seen"] = stamp
    merged["Date Added"] = row.get("Date Added") or stamp
    return merged


def _sort(rows, item):
    """By one column, "-" for largest first. Blanks always go last."""
    name, down = item.lstrip("-"), item.startswith("-")

    def key(row):
        value = row[name]
        if isinstance(value, (int, float)):
            return 0, value, ""
        return 1, 0, str(value).casefold()

    blank = [r for r in rows if _blank(r.get(name))]
    full = sorted((r for r in rows if not _blank(r.get(name))), key=key, reverse=down)
    rows[:] = full + blank


def _in_window(cfg, row) -> bool:
    low, high = cfg["filters"]["days_out_min"], cfg["filters"]["days_out_max"]
    days = row.get("Days Out")
    return not isinstance(days, (int, float)) or (
        days >= (low or 0) and (high is None or days <= high))


def _times_seen(row, stamp) -> int:
    """How many days with a run this house has been seen on."""
    seen = row.get("Times Seen")
    seen = int(seen) if isinstance(seen, (int, float)) else 1
    return seen + (str(row.get("Last Seen") or "")[:10] != stamp)


def _split_window(cfg, rows, on_run):
    rule = cfg["output"]["archive_outside_window"]
    if rule == "none":
        return rows, []
    kept, aged = [], []
    for row in rows:
        if _in_window(cfg, row) or (rule == "new" and on_run.get(row["Status"], "keep") != "new"):
            kept.append(row)
        else:
            aged.append((": ".join(filter(None, (cfg["output"]["labels"]["outside_window"],
                                                 f"{row['Days Out']:g} days out"))), row))
    return kept, aged


# --- reading ------------------------------------------------------------------

def _open(path, cols, names):
    """(workbook, rows, column names in sheet order)."""
    if not path.exists():
        book = Workbook()
        book.active.title = cols.sheet
        return book, [], []
    try:
        book = load_workbook(path)
    except Exception as exc:   # zipfile, XML and permission errors alike
        raise WorkbookError(f"could not open {path}: {exc}") from exc
    _recall(book, cols)
    if cols.sheet not in book.sheetnames:
        raise WorkbookError(f"{path} has no '{cols.sheet}' sheet; rename it back, or set "
                            "output.workbook to a new file")
    rows, headers = _read(book[cols.sheet], names, cols)
    if rows and not {"Address", "Zip"} <= set(headers):
        raise WorkbookError(f"{path}: the '{cols.sheet}' sheet needs its Address and Zip headers "
                            "to match rows; put them back and run again")
    repeats = [h for h, n in Counter(headers).items() if h and n > 1]
    if repeats:
        raise WorkbookError(f"{path}: two columns would both be '{repeats[0]}'; rename the one you "
                            "added, or change its title or metric name in the settings")
    _protect_typed(path, book[cols.sheet], headers, rows, cols)
    taken = [h for h in headers if h in RESERVED]
    if taken:
        raise WorkbookError(f"{path}: '{taken[0]}' is used by the Archive sheet; rename that column")
    return book, rows, [h for h in headers if h]


def _recall(book, cols):
    """Read the hidden tab: which header is which column, so that titles, tab
    names and letter case can change without losing track."""
    cols.known, cols.automatic_before, cols.retired = {}, None, set()
    tabs = {}
    if SETTINGS_TAB in book.sheetnames:
        cols.automatic_before = set()
        for kind, label, name, auto in book[SETTINGS_TAB].iter_rows(max_col=4, values_only=True):
            if kind == "tab":
                tabs[name] = str(label)
            elif kind == "column":
                cols.known[str(label).casefold()] = str(name)
                if auto:
                    cols.automatic_before.add(str(name))
        # Metrics since removed from the settings.
        cols.retired = {n for n in cols.automatic_before if n not in cols}
    for name, wanted in (("sheet", cols.sheet), ("archive", cols.archive)):
        for title in (wanted, tabs.get(name)):
            match = next((t for t in book.sheetnames if title and t.casefold() == title.casefold()), "")
            if match:
                if match != wanted:
                    book[match].title = wanted
                break


def _remember(book, names, cols):
    if SETTINGS_TAB in book.sheetnames:
        del book[SETTINGS_TAB]
    sheet = book.create_sheet(SETTINGS_TAB)
    sheet.sheet_state = "hidden"
    sheet.append(["tab", cols.sheet, "sheet"])
    sheet.append(["tab", cols.archive, "archive"])
    for name in [*names, *RESERVED]:
        sheet.append(["column", cols.title(name), name, "auto" if name in cols.automatic else None])
    for row in sheet.iter_rows():
        for cell in row:
            if isinstance(cell.value, str):
                cell.data_type = "s"


def _protect_typed(path, sheet, headers, rows, cols):
    """Stop before a new metric or title takes over a column someone typed in."""
    before = cols.automatic_before
    if before is None:       # first run, or the hidden tab was removed by another program
        return
    present = {str(c.value or "").strip().casefold() for c in sheet[1]}
    for cell, name in zip(sheet[1], headers):
        header = str(cell.value or "").strip()
        if not name or name not in cols.automatic or name in before and (
                header.casefold() in cols.known
                or not any(h in present for h, n in cols.known.items() if n == name)):
            continue
        if any(not _blank(row.get(name)) for row in rows):
            raise WorkbookError(f"{path}: your settings now use '{header}' for an automatic column, "
                                "but you have typed in a column with that name; rename one of them")


def _read(sheet, names, cols):
    """Headers match whatever their letter case, so "notes" is still Notes."""
    known = {n.casefold(): n for n in (*names, *COLUMNS, *RESERVED)}
    known.update({title.casefold(): name for name, title in cols.titles.items()})
    current = {n.casefold(): n for n in names}
    known.update({h: current.get(n.casefold(), n) for h, n in cols.known.items()})
    headers = [str(c.value).strip() if c.value is not None else "" for c in sheet[1]]
    headers = [known.get(h.casefold(), h) for h in headers]
    rows = []
    for cells in sheet.iter_rows(min_row=2):
        row = Row()
        for header, cell in zip(headers, cells):
            value = cell.value
            if not header:
                if not _blank(value):
                    raise WorkbookError(f"cell {cell.coordinate} on the '{sheet.title}' sheet is in a "
                                        "column with no header; name the column in row 1")
                continue
            link = cell.hyperlink.target if cell.hyperlink else None
            if link and cols[header].kind == "link" and cols[header].rule != "yours":
                value = link
            elif link:
                row.links[header] = link
            if isinstance(value, ArrayFormula):
                value = value.text
                row.arrays.add(header)
            if cell.data_type == "f" and isinstance(value, str):
                row.formulas[header] = cell.coordinate
            if cell.comment:
                row.comments[header] = cell.comment
            row[header] = zip5(value) if header == "Zip" else value
        if any(not _blank(v) for v in row.values()):
            rows.append(row)
    return rows, headers


def _archive_index(book, names, cols):
    """(keys archived by status, key -> the latest row archived for another
    reason, listing id -> key)."""
    never_again, past, by_id = set(), {}, {}
    for row in _read(book[cols.archive], names, cols)[0] if cols.archive in book.sheetnames else ():
        key = address_key(row.get("Address"), row.get("Zip"))
        if str(row.get("Archive Reason") or "").startswith(_STATUS_REASON):
            never_again.add(key)
        else:
            past[key] = row
        if _listing_id(row):
            by_id[_listing_id(row)] = key
    return never_again, past, by_id


# --- writing ------------------------------------------------------------------

def _put(cell, name, row, cols, formulas=True):
    col, value = cols[name], row.get(name)
    if name in row.comments:
        comment = row.comments[name]
        cell.comment = Comment(comment.text, comment.author)
    if _blank(value):
        return
    if not isinstance(value, (str, int, float, date, datetime, time, timedelta)):
        value = str(value)
    origin = row.formulas.get(name)
    if origin and formulas and isinstance(value, str) and value.startswith("="):
        # Follow the row: "=D5/2" becomes "=D9/2" when the house moves to row 9.
        here = re.sub(r"\d+", "", origin) + str(cell.row)
        try:
            value = Translator(value, origin=origin).translate_formula(here)
        except TranslatorError:
            log.warning("the formula in '%s' for %s points above the sheet after sorting; "
                        "please check it", name, row.get("Address"))
        cell.value = ArrayFormula(cell.coordinate, value) if name in row.arrays else value
    else:
        if isinstance(value, str):
            value = ILLEGAL_CHARACTERS_RE.sub("", value)
        cell.value = value
        if isinstance(value, str):
            cell.data_type = "s"     # only a formula someone typed is a formula
    if col.kind in _FORMATS:
        cell.number_format = _FORMATS[col.kind]
    link = row.links.get(name) or (value if col.kind == "link" else None)
    if web_url(link):
        cell.hyperlink = link
        cell.font = Font(color="0563C1", underline="single")


def _header(sheet, names, cols):
    for i, name in enumerate(names, 1):
        cell = sheet.cell(row=1, column=i, value=cols.title(name))
        cell.font = Font(bold=True)
        sheet.column_dimensions[get_column_letter(i)].width = cols[name].width


def _write_sheet(book, names, rows, statuses, cols):
    index = book.sheetnames.index(cols.sheet)
    del book[cols.sheet]
    sheet = book.create_sheet(cols.sheet, index)
    book.active = index
    for other in book.worksheets:    # two selected tabs would be edited together
        other.sheet_view.tabSelected = other is sheet
    _header(sheet, names, cols)
    for r, row in enumerate(rows, 2):
        for c, name in enumerate(names, 1):
            _put(sheet.cell(row=r, column=c), name, row, cols)

    last_row, last_col = max(2, len(rows) + 1), get_column_letter(len(names))
    sheet.freeze_panes = "B2"
    sheet.auto_filter.ref = f"A1:{last_col}{last_row}"
    status_col = get_column_letter(names.index("Status") + 1)
    dropdown = DataValidation(type="list", allow_blank=True,
                              formula1='"' + ",".join(s["name"] for s in statuses) + '"')
    dropdown.add(f"{status_col}2:{status_col}{last_row}")
    sheet.add_data_validation(dropdown)
    for status in statuses:
        fill = PatternFill("solid", start_color=status["color"], end_color=status["color"])
        sheet.conditional_formatting.add(
            f"A2:{last_col}{last_row}",
            FormulaRule(formula=[f'${status_col}2="{status["name"]}"'], fill=fill))


def _append_archive(book, names, archived, stamp, cols):
    """Append-only. Columns added since the archive began go at its right edge."""
    if cols.archive in book.sheetnames:
        sheet = book[cols.archive]
        headers = _read(sheet, names, cols)[1]
    else:
        sheet, headers = book.create_sheet(cols.archive), []
        sheet.freeze_panes = "A2"
    headers += [n for n in [*RESERVED, *names] if n not in headers]
    _header(sheet, headers, cols)
    for reason, row in archived:
        row = copy(row)
        row.update({"Archived On": stamp, "Archive Reason": reason})
        r = sheet.max_row + 1
        for c, name in enumerate(headers, 1):
            _put(sheet.cell(row=r, column=c), name, row, cols, formulas=False)


def _log_run(book, title, counts):
    if title in book.sheetnames:
        sheet = book[title]
    else:
        sheet = book.create_sheet(title)
        sheet.append([h.capitalize() for h in _LOG_HEADERS])
        for cell in sheet[1]:
            cell.font = Font(bold=True)
    sheet.append([counts[h] for h in _LOG_HEADERS])


def _backup(path, stamp, keep):
    if not keep:
        return
    folder = path.parent / "backups"
    folder.mkdir(exist_ok=True)
    n = 1
    while (target := folder / f"{path.stem}-before-{stamp}-{n:02d}{path.suffix}").exists():
        n += 1
    shutil.copy2(path, target)
    ours = re.compile(re.escape(path.stem) + r"-before-\d{4}-\d\d-\d\d-\d+" + re.escape(path.suffix))
    copies = sorted((p for p in folder.iterdir() if ours.fullmatch(p.name)),
                    key=lambda p: (p.stat().st_mtime_ns, p.name))
    # copy2 keeps the original's time, so protect the one just written by name.
    for old in [p for p in copies if p != target][:max(0, len(copies) - keep)]:
        old.unlink()


def _save(book, path, stamp) -> Path:
    """Write beside the target, then swap, so a crash cannot leave half a file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f".{path.stem}-{os.getpid()}.tmp.xlsx")
    try:
        book.save(temp)
        try:
            os.replace(temp, path)
            return path
        except PermissionError:    # Windows locks a workbook that is open in Excel
            other = path.with_name(f"{path.stem}-{stamp}-{os.getpid()}{path.suffix}")
            os.replace(temp, other)
            log.warning("%s is open in another program; saved to %s instead", path, other)
            return other
    finally:
        temp.unlink(missing_ok=True)


def _write_csv(path, names, rows, cols):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.writer(handle)
        writer.writerow([cols.title(name) for name in names])
        for row in rows:
            writer.writerow([_csv_cell(row.get(name)) for name in names])


def _csv_cell(value):
    if value is None:
        return ""
    # Spreadsheet programs run text starting with these as a formula.
    return "'" + value if isinstance(value, str) and value[:1] in ("=", "+", "-", "@") else value
