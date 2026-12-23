import csv
import os
from datetime import timedelta

import pytest
from openpyxl import load_workbook
from openpyxl.comments import Comment
from openpyxl.worksheet.formula import ArrayFormula

from foreclosure_finder import valuation, workbook
from foreclosure_finder.workbook import Result, WorkbookError

from .helpers import TODAY, cfg, deal


@pytest.fixture
def path(tmp_path):
    return tmp_path / "out" / "p.xlsx"


def update(path, deals=(), day=0, settings=None, csv_path=None, **result):
    c = settings or cfg()
    for d in deals:
        valuation.compute(d, c)
    return workbook.update(c, Result(deals=list(deals), **result), path, TODAY + timedelta(days=day),
                           csv_path)


def rows(path, sheet="Prospects"):
    values = list(load_workbook(path)[sheet].values)
    return [dict(zip(values[0], row)) for row in values[1:]]


def edit(path, row=2, **cells):
    book = load_workbook(path)
    sheet = book["Prospects"]
    headers = [c.value for c in sheet[1]]
    for name, value in cells.items():
        name = name.replace("_", " ")
        if name not in headers:
            headers.append(name)
            sheet.cell(row=1, column=len(headers), value=name)
        sheet.cell(row=row, column=headers.index(name) + 1, value=value)
    book.save(path)


def test_first_run(path):
    s = update(path, [deal()])
    row = rows(path)[0]
    assert (s.added, s.total) == (1, 1)
    assert (row["Status"], row["Value"], row["Zip"]) == ("NEW", 300000, "77002")
    assert row["Date Added"] == TODAY.isoformat()


def test_typed_work_survives_and_numbers_refresh(path):
    update(path, [deal()])
    edit(path, Status="INTERESTED", Notes="call back", Owner="Jane Corrected", Phone="555-0100",
         Agent="Sam", My_Column="mine")
    update(path, [deal(auction_value=320000.0, opening_bid=None)], day=1)
    row = rows(path)[0]
    assert [row[k] for k in ("Status", "Notes", "Owner", "Phone", "Agent", "My Column")] == [
        "INTERESTED", "call back", "Jane Corrected", "555-0100", "Sam", "mine"]
    assert row["Value"] == 320000 and row["Opening Bid"] is None and row["Margin"] is None


def test_blank_lookup_keeps_public_records(path):
    update(path, [deal(assessed_value=210000.0)])
    update(path, [deal()], day=1)
    assert rows(path)[0]["Assessed Value"] == 210000


def test_vanished_listings(path):
    update(path, [deal(1), deal(2)])
    edit(path, row=2, Status="CONTACTED")
    s = update(path, [deal(3)], day=1)
    assert {r["Address"]: r["Status"] for r in rows(path)} == {
        "1 Example St": "CONTACTED", "3 Example St": "NEW"}
    assert "NOT IN LAST SEARCH" in rows(path)[0]["Flags"]
    assert s.archived == 1 and "no longer listed" in rows(path, "Archive")[0]["Archive Reason"]


def test_incomplete_scan_or_waiting_house_archives_nothing(path):
    update(path, [deal(1), deal(2)])
    update(path, day=1, complete=False)
    assert len(rows(path)) == 2
    update(path, day=1, waiting={deal(1).key(): deal(1)})
    assert [r["Address"] for r in rows(path)] == ["1 Example St"]


def test_rejected_house(path):
    update(path, [deal()])
    update(path, day=1, rejected={deal().key(): ("value $1", deal())})
    assert rows(path) == [] and rows(path, "Archive")[0]["Archive Reason"].endswith("value $1")


def test_archived_by_status_never_returns(path):
    update(path, [deal()])
    edit(path, Status="closed", Notes="not selling")
    s = update(path, [deal()], day=1)
    assert (s.archived, s.total) == (1, 0)
    s = update(path, [deal()], day=2)
    assert (s.archived, s.added, s.total) == (0, 0, 0)
    archive = rows(path, "Archive")
    assert len(archive) == 1 and archive[0]["Notes"] == "not selling"


@pytest.mark.parametrize("rule, left", [("new", {"INTERESTED"}), ("all", set()), ("none", {"NEW", "INTERESTED"})])
def test_window_rule(path, rule, left):
    settings = cfg(output={"archive_outside_window": rule})
    update(path, [deal(1), deal(2)], settings=settings)
    edit(path, row=2, Status="INTERESTED")
    update(path, day=15, settings=settings, complete=False)
    assert {r["Status"] for r in rows(path)} == left


def test_letter_case_of_columns_does_not_matter(path):
    update(path, [deal()], settings=cfg(output={"columns": ["notes", "Agent"]}))
    edit(path, Notes="call back", Agent="Sam")
    update(path, [deal()], day=1, settings=cfg(output={"columns": ["NOTES", "agent"]}))
    assert (rows(path)[0]["Notes"], rows(path)[0]["agent"]) == ("call back", "Sam")


def test_notes_stay_when_unlisted(path):
    update(path, [deal()])
    edit(path, Notes="gate code")
    update(path, [deal()], day=1, settings=cfg(output={"columns": ["Value"]}))
    assert rows(path)[0]["Notes"] == "gate code" and "Phone" not in rows(path)[0]


def test_typed_work_returns_with_the_house(path):
    update(path, [deal()])
    edit(path, Notes="left voicemail")
    update(path, [deal(2)], day=1)
    update(path, [deal()], day=2)
    assert rows(path)[0]["Notes"] == "left voicemail"
    assert rows(path)[0]["Date Added"] == TODAY.isoformat()


def test_worked_house_refreshes_outside_the_filters(path):
    update(path, [deal(1), deal(2)])
    edit(path, row=2, Status="INTERESTED")
    edit(path, row=3, Status="INTERESTED")
    c = cfg()
    tracked, rejected = deal(1, auction_value=200000.0), deal(2, auction_value=210000.0)
    for d in (tracked, rejected):
        valuation.compute(d, c)
    update(path, day=1, tracked={tracked.key(): tracked}, rejected={rejected.key(): ("x", rejected)})
    assert [r["Value"] for r in rows(path)] == [200000, 210000]


def test_formulas_comments_and_links_follow_their_row(path):
    update(path, [deal(1), deal(2)])
    edit(path, row=2, Half="=K2/2")
    edit(path, row=3, Half="=K3/2", Status="INTERESTED", Photos="album")
    book = load_workbook(path)
    sheet = book["Prospects"]
    sheet["B3"].comment = Comment("spoke to owner", "me")
    next(c for c in sheet[3] if c.value == "album").hyperlink = "https://example.com/a"
    book.save(path)
    update(path, [deal(1), deal(2)], day=1)
    sheet = load_workbook(path)["Prospects"]
    assert rows(path)[0]["Address"] == "2 Example St"
    assert [rows(path)[i]["Half"] for i in (0, 1)] == ["=K2/2", "=K3/2"]
    assert sheet["B2"].comment.text == "spoke to owner" and sheet["B3"].comment is None
    assert next(c for c in sheet[2] if c.value == "album").hyperlink.target == "https://example.com/a"


def test_metric_columns_refresh_and_are_placed(path):
    settings = cfg(metrics=[{"name": "Ratio", "formula": "margin / value", "format": "percent"},
                            {"name": "Twice", "formula": "value * 2", "format": "money"}],
                   output={"columns": ["ratio", "Value"]})
    assert settings["output"]["columns"][:3] == ["Status", "Ratio", "Value"]
    update(path, [deal()], settings=settings)
    assert (rows(path)[0]["Ratio"], rows(path)[0]["Twice"]) == (0.4, 600000)
    update(path, [deal(opening_bid=None)], day=1, settings=settings)
    assert rows(path)[0]["Ratio"] is None
    update(path, [deal()], day=2)       # metric removed from the settings


def test_titles_formats_and_tab_names(path, tmp_path):
    settings = cfg(output={
        "columns": ["Notes", "Zestimate", "Lot Size"], "sheet": "Houses", "archive_sheet": "Old",
        "column_options": {"Notes": {"title": "Remarks", "width": 50}, "address": {"title": "House"},
                           "Lot Size": {"format": "money"}}})
    update(path, [deal(1, extra={"Lot Size": 9000}), deal(2)], settings=settings)
    book = load_workbook(path)
    sheet = book["Houses"]
    assert [c.value for c in sheet[1]][:5] == ["Status", "Remarks", "Zestimate", "Lot Size", "House"]
    assert sheet.column_dimensions["B"].width == 50 and sheet["D2"].number_format == "$#,##0"
    sheet["B2"] = "typed"
    book.save(path)
    out = tmp_path / "p.csv"
    update(path, [deal(1)], day=1, settings=settings, csv_path=out)
    assert rows(path, "Houses")[0]["Remarks"] == "typed" and rows(path, "Old")[0]["House"][0] == "2"
    assert out.read_text(encoding="utf-8-sig").startswith("Status,Remarks")


def test_labels_can_be_turned_off(path):
    settings = cfg(output={"labels": {"not_found": None}})
    update(path, [deal()], settings=settings)
    edit(path, Status="INTERESTED")
    update(path, [deal(2)], day=1, settings=settings)
    assert rows(path)[0]["Flags"] == "ONE VALUE SOURCE"


def test_sort_and_times_seen(path):
    settings = cfg(output={"columns": ["Value", "Beds", "Times Seen", "Last Seen"], "sort": ["-Beds", "Value"]})
    deals = [deal(1, beds=None), deal(2, beds=2.0), deal(3, beds=4.0),
             deal(4, beds=4.0, auction_value=200000.0)]
    for day in (0, 1, 1):
        update(path, deals, day=day, settings=settings)
    assert [r["Address"][0] for r in rows(path)] == ["4", "3", "2", "1"]
    assert {r["Times Seen"] for r in rows(path)} == {2}


def test_awkward_formulas_do_not_break_a_run(path):
    update(path, [deal(1), deal(2), deal(3)])
    edit(path, row=4, Status="INTERESTED", Mine="=K4-K2")
    book = load_workbook(path)
    sheet = book["Prospects"]
    cell = next(c for c in sheet[4] if c.value == "=K4-K2")
    sheet.cell(row=3, column=cell.column).value = ArrayFormula(f"{cell.column_letter}3", "=SUM(K3:L3*2)")
    book.save(path)
    for day in (1, 2):
        update(path, [deal(1), deal(2), deal(3)], day=day)
    found = [r["Mine"] for r in rows(path)]
    assert found[0] == "=K4-K2" and found[2].text == "=SUM(K4:L4*2)"


def test_only_one_tab_is_selected(path):
    update(path, [deal()])
    book = load_workbook(path)
    book.active = 1
    book.save(path)
    update(path, [deal()], day=1)
    assert [s.sheet_view.tabSelected for s in load_workbook(path).worksheets
            if s.sheet_state == "visible"] == [True, False]


def test_text_without_a_header_is_refused(path):
    update(path, [deal()])
    book = load_workbook(path)
    book["Prospects"].cell(row=2, column=60, value="lost?")
    book.save(path)
    with pytest.raises(WorkbookError, match="no header"):
        update(path, [deal()])


def test_equity_follows_the_new_value(path):
    update(path, [deal(debt=90000.0)])
    update(path, [deal(auction_value=200000.0)], day=1)
    assert rows(path)[0]["Est. Equity %"] == 55


def test_unwritable_csv_does_not_lose_the_run(path, tmp_path):
    (tmp_path / "p.csv").mkdir()
    assert update(path, [deal()], csv_path=tmp_path / "p.csv").total == 1


def test_custom_columns_and_statuses(path):
    settings = cfg(output={
        "columns": ["Address", "Zip", "Rating", "Status"],
        "statuses": [{"name": "todo", "on_run": "new"}, {"name": "Hot", "color": "ff0000"}]})
    update(path, [deal(extra={"Rating": 5})], settings=settings)
    assert rows(path)[0] == {"Address": "1 Example St", "Zip": "77002", "Rating": 5, "Status": "TODO",
                              "Listing Id": "id1"}
    sheet = load_workbook(path)["Prospects"]
    dropdown = sheet.data_validations.dataValidation[0]
    assert dropdown.formula1 == '"TODO,HOT"' and str(dropdown.sqref).startswith("D2")


def test_website_text_is_never_a_formula(path, tmp_path):
    out = tmp_path / "p.csv"
    for day in (0, 1):      # also after the text has been read back from the file
        update(path, [deal(city="=1+1", owners=["=1+1\x02"], auction_url="javascript:alert(1)")],
               day=day, csv_path=out)
        cells = [c for c in load_workbook(path)["Prospects"][2] if c.value == "=1+1"]
        assert [c.data_type for c in cells] == ["s", "s"]
    assert rows(path)[0]["Auction Link"] is None
    with open(out, encoding="utf-8-sig") as handle:
        assert next(csv.DictReader(handle))["City"] == "'=1+1"


def test_backups_are_limited_to_our_own(path):
    settings = cfg(output={"backups": 2})
    update(path, [deal()], settings=settings)
    other = path.parent / "backups" / "p-before-my-own-copy.xlsx"
    other.parent.mkdir()
    other.write_text("mine")
    for _ in range(4):
        update(path, [deal()], settings=settings)
    names = {p.name for p in other.parent.iterdir()}
    assert other.name in names and len(names) == 3


def test_unusable_workbooks_are_left_alone(path):
    path.parent.mkdir()
    path.write_text("not a workbook")
    with pytest.raises(WorkbookError):
        update(path, [deal()])
    assert path.read_text() == "not a workbook"


def test_missing_address_header_is_refused(path):
    update(path, [deal()])
    book = load_workbook(path)
    for cell in book["Prospects"][1]:
        if cell.value == "Address":
            cell.value = "House"
    book.save(path)
    with pytest.raises(WorkbookError, match="Address and Zip"):
        update(path, [deal()])


def test_open_in_excel_saves_beside(path, monkeypatch):
    update(path, [deal()])
    real, calls = os.replace, []

    def locked(src, dst):
        calls.append(dst)
        if len(calls) == 1:
            raise PermissionError
        real(src, dst)

    monkeypatch.setattr(os, "replace", locked)
    s = update(path, [deal(2)], day=1)
    assert s.path != path and s.path.exists() and len(rows(path)) == 1


def test_new_metrics_and_titles_do_not_take_over_typed_columns(path):
    update(path, [deal()])
    book = load_workbook(path)
    sheet = book["Prospects"]
    sheet.cell(row=1, column=sheet.max_column + 1, value="Repairs")
    sheet.cell(row=2, column=sheet.max_column, value=12345)
    book.save(path)
    before = path.read_bytes()
    for settings in (cfg(metrics=[{"name": "Repairs", "formula": "value"}]),
                     cfg(output={"column_options": {"Land Value": {"title": "Repairs"}},
                                 "columns": ["Land Value"]})):
        with pytest.raises(WorkbookError, match="typed in"):
            update(path, [deal()], day=1, settings=settings)
    assert path.read_bytes() == before
    update(path, [deal()], day=1)
    assert rows(path)[0]["Repairs"] == 12345


def test_tabs_and_titles_can_be_renamed_later(path):
    update(path, [deal(1), deal(2)])
    edit(path, Status="CLOSED", Notes="typed")
    update(path, [deal(1), deal(2)], day=1)
    settings = cfg(output={"sheet": "Houses", "archive_sheet": "Done",
                           "column_options": {"Notes": {"title": "Remarks"}}})
    summary = update(path, [deal(1), deal(2)], day=2, settings=settings)
    assert summary.added == 0 and summary.total == 1
    assert rows(path, "Done")[0]["Remarks"] == "typed" and "Notes" not in rows(path, "Houses")[0]
    update(path, [deal(1), deal(2)], day=3)       # and back again
    assert "Notes" in rows(path)[0] and len(rows(path, "Archive")) == 1


def test_removed_metrics_leave_the_sheet(path):
    update(path, [deal()], settings=cfg(metrics=[{"name": "Half", "formula": "value / 2"}]))
    assert rows(path)[0]["Half"] == 150000
    update(path, [deal()], day=1)
    assert "Half" not in rows(path)[0]


@pytest.mark.parametrize("refresh, expected", [
    ("never", [1, 1, 1]), ("found", [1, 2, 2]), ("always", [1, 2, None])])
def test_refresh_is_a_setting(path, refresh, expected):
    settings = cfg(output={"columns": ["Score"], "column_options": {"Score": {"refresh": refresh}}})
    seen = []
    for day, value in enumerate((1, 2, None)):
        update(path, [deal(extra={"Score": value})], day=day, settings=settings)
        seen.append(rows(path)[0]["Score"])
    assert seen == expected
