import shutil
from datetime import timedelta
from pathlib import Path

import pytest
from openpyxl import load_workbook

from foreclosure_finder import cli, config, pipeline, plugins

from .helpers import TODAY, FakeSite, cfg, listing

EXAMPLE_PLUGIN = Path(__file__).parents[1] / "examples" / "plugin_example.py"


def run(tmp_path, listings, limit=None, dry_run=False, **sections):
    return pipeline.run(cfg(tmp_path, **sections), limit, dry_run, FakeSite(listings), TODAY)


def test_full_run(tmp_path):
    deals, summary = run(tmp_path, [listing(1), listing(2, value=9)], output={"csv": "p.csv"})
    assert len(deals) == 1 and summary.added == 1
    assert (tmp_path / "output/prospects.xlsx").exists() and (tmp_path / "p.csv").exists()


def test_failed_search_changes_nothing(tmp_path):
    run(tmp_path, [listing()])
    before = (tmp_path / "output/prospects.xlsx").read_bytes()
    with pytest.raises(pipeline.RunFailed):
        run(tmp_path, [])
    assert (tmp_path / "output/prospects.xlsx").read_bytes() == before


def test_new_house_limit_does_not_archive_the_rest(tmp_path):
    three = [listing(1, bid=None), listing(2), listing(3, bid=None)]
    _, first = run(tmp_path, three, scan={"max_new_per_run": 1, "new_first": ["-Opening Bid"]})
    assert load_workbook(first.path)["Prospects"]["D2"].value == "2 Example St"   # has a bid
    _, second = run(tmp_path, three, scan={"max_new_per_run": 1})
    assert (second.added, second.updated, second.archived) == (1, 1, 0)
    _, third = run(tmp_path, three, limit=1)
    assert third.total == 2 and third.archived == 0


def test_unsuitable_houses_do_not_use_up_the_limit(tmp_path):
    listings = [listing(1, owner="Sample LLC"), listing(2), listing(3)]
    settings = {"scan": {"max_new_per_run": 1}, "filters": {"exclude_entity_owners": True}}
    totals = [run(tmp_path, listings, **settings)[1].total for _ in range(3)]
    assert totals == [1, 2, 2]


def mark(path, status):
    book = load_workbook(path)
    book["Prospects"]["A2"] = status
    book.save(path)


def test_house_you_work_is_followed(tmp_path):
    _, summary = run(tmp_path, [listing()])
    mark(summary.path, "INTERESTED")

    def after(**changes):
        run(tmp_path, [listing(**changes), listing(2)])
        sheet = load_workbook(summary.path)["Prospects"]
        return dict(zip([c.value for c in sheet[1]], [c.value for c in sheet[2]]))

    row = after(days=80, value=280000)
    assert (row["Days Out"], row["Value"]) == (80, 280000) and "OUTSIDE YOUR FILTERS" in row["Flags"]
    assert "NOT SCHEDULED (CANCELED)" in after(status="CANCELED", group="INACTIVE")["Flags"]
    row = after()
    assert row["Status"] == "INTERESTED" and "OUTSIDE" not in row["Flags"] and "NOT" not in row["Flags"]


def test_respelled_address_is_the_same_house(tmp_path):
    _, summary = run(tmp_path, [listing(1), listing(2), listing(3)])
    book = load_workbook(summary.path)
    sheet = book["Prospects"]
    notes = [c.value for c in sheet[1]].index("Notes") + 1
    sheet["A2"], sheet["A4"] = "INTERESTED", "CLOSED"
    sheet.cell(row=3, column=notes, value="typed")
    book.save(summary.path)
    for _ in range(2):
        run(tmp_path, [listing(n, address=f"{n} Example St Apt A") for n in (1, 2, 3)])
    values = [(r[0], r[notes - 1]) for r in load_workbook(summary.path)["Prospects"].values][1:]
    assert values == [("INTERESTED", None), ("NEW", "typed")]


def test_window_rule_none_keeps_new_houses(tmp_path):
    settings = {"output": {"archive_outside_window": "none"}}
    run(tmp_path, [listing(1, days=10), listing(2)], **settings)
    later = pipeline.run(cfg(tmp_path, **settings), client=FakeSite([listing(2)]),
                         today=TODAY + timedelta(days=5))[1]
    assert later.total == 2


def test_limited_run_uses_the_new_date(tmp_path):
    run(tmp_path, [listing(1, days=10), listing(2)])
    _, summary = pipeline.run(cfg(tmp_path), 1, client=FakeSite([listing(2), listing(1, days=40)]),
                              today=TODAY + timedelta(days=5))
    assert summary.archived == 0


def test_archived_house_is_not_looked_up_again(tmp_path):
    _, summary = run(tmp_path, [listing()])
    mark(summary.path, "CLOSED")
    run(tmp_path, [listing(), listing(2)])
    deals, summary = run(tmp_path, [listing(), listing(2)])
    assert [d.address for d in deals] == ["2 Example St"] and summary.skipped == 1


def test_dry_run_writes_nothing(tmp_path):
    deals, summary = run(tmp_path, [listing()], dry_run=True)
    assert len(deals) == 1 and summary is None and list(tmp_path.iterdir()) == []


def test_example_plugin(tmp_path, capsys):
    shutil.copy(EXAMPLE_PLUGIN, tmp_path / "mine.py")
    columns = config.defaults()["output"]["columns"] + ["Price per Sqft"]
    listings = [listing(1), listing(2, type="MOBILE_HOME")]
    deals, summary = run(tmp_path, listings, plugins=["mine.py"], output={"columns": columns})
    sheet = load_workbook(summary.path)["Prospects"]
    assert len(deals) == 1 and sheet.cell(2, len(columns)).value == 200
    assert "1 house(s)" in capsys.readouterr().out


FINDER = """
from foreclosure_finder.models import Deal
def find(cfg):
    return [Deal(listing_id="id1", address=f"{n} Other St", state="TX", zip_code="77002",
                 auction_date="2030-01-30", auction_value=value)
            for n, value in ((7, 300000), (8, 5))]
def enrich(deal, cfg):
    deal.extra["Lot Size"] = 5000
"""


def test_other_sources_replace_the_built_in_one(tmp_path):
    (tmp_path / "f.py").write_text(FINDER)
    settings = {"plugins": ["f.py"], "output": {"columns": ["Lot Size"]},
                "metrics": [{"name": "Per Lot Foot", "formula": "value / lot_size"}]}
    deals, _ = run(tmp_path, [listing()], dry_run=True, **settings)
    assert {d.address for d in deals} == {"1 Example St", "7 Other St"}
    deals, summary = run(tmp_path, [listing()], sources={"auction_com": False}, **settings)
    assert [(d.address, d.days_out, d.metrics["Per Lot Foot"]) for d in deals] == [("7 Other St", 20, 60)]
    mark(summary.path, "INTERESTED")      # its id must not be looked up on the built-in site
    run(tmp_path, [listing()], **{**settings, "plugins": []})
    addresses = [r[2] for r in load_workbook(summary.path)["Prospects"].values]
    assert "7 Other St" in addresses

    (tmp_path / "f.py").write_text("def find(cfg):\n    return 1 / 0\n")
    _, summary = run(tmp_path, [listing(2)], **settings)
    assert summary.archived == 0


def test_listing_statuses_are_a_setting(tmp_path):
    listings = [listing(1), listing(2, status="AUCTION_IN_PROGRESS")]
    deals, _ = run(tmp_path, listings, filters={"listing_statuses": ["auction_in_progress"]})
    assert [d.address for d in deals] == ["2 Example St"]


def test_broken_plugins(tmp_path):
    (tmp_path / "bad.py").write_text("def keep(deal, cfg):\n    return 1 / 0\n")
    assert len(run(tmp_path, [listing()], plugins=["bad.py"])[0]) == 1    # logged, not fatal
    (tmp_path / "worse.py").write_text("import nothing_like_this\n")
    for name in ("worse.py", "missing.py"):
        with pytest.raises(config.ConfigError):
            plugins.load(cfg(tmp_path, plugins=[name]))


def test_command_line(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    assert cli.main(["check"]) == 1 and "init" in capsys.readouterr().err
    assert cli.main(["init"]) == 0 and cli.main(["init"]) == 1
    assert cli.main(["check", "--set", "filters.states=TX"]) == 0
    assert cli.main(["demo", "--set", "output.csv=x.csv"]) == 0
    assert (tmp_path / "x-demo.csv").exists()
    assert cli.main(["init", "-c", "tx.yaml"]) == 0 and "-c tx.yaml" in capsys.readouterr().out
    assert cli.main(["demo"]) == 0 and cli.main(["demo"]) == 0
    assert cli.main(["columns"]) == 0
    assert (tmp_path / "output/prospects-demo.xlsx").exists()
    assert not (tmp_path / "output/prospects.xlsx").exists()


def test_a_missing_value_can_come_from_a_plugin_or_be_allowed(tmp_path):
    (tmp_path / "v.py").write_text("def enrich(deal, cfg):\n    deal.zestimate = '$250,000'\n")
    listings = [listing(value=None)]
    assert run(tmp_path, listings, dry_run=True)[0] == []
    deals, _ = run(tmp_path, listings, dry_run=True, plugins=["v.py"])
    assert deals[0].value == 250000
    deals, summary = run(tmp_path, listings, filters={"require_value": False})
    assert deals[0].value is None and summary.added == 1


def test_your_own_margin_is_the_one_that_is_filtered(tmp_path):
    settings = {"metrics": [{"name": "Margin", "formula": "value - loan_principal"}],
                "filters": {"margin_min": 50000}}
    deals, _ = run(tmp_path, [listing(bid=290000)], dry_run=True, **settings)
    assert deals[0].margin == 100000


def test_plugin_houses_only_fill_gaps_in_known_ones(tmp_path):
    (tmp_path / "f.py").write_text("""
from foreclosure_finder.models import Deal
def find(cfg):
    return [Deal(address="1 Example St", zip_code="77002", auction_date="2030-01-30",
                 auction_value="1", trustee="Sample Trustee")]
""")
    deals, _ = run(tmp_path, [listing()], dry_run=True, plugins=["f.py"])
    assert [(d.listing_id, d.opening_bid, d.auction_value, d.trustee) for d in deals] == [
        ("id1", 180000, 300000, "Sample Trustee")]


@pytest.mark.parametrize("body", [
    "return Deal(address='x')", "return [5]", "return [Deal()]", "yield 1 / 0"])
def test_mistakes_in_find_do_not_stop_the_run(tmp_path, body):
    (tmp_path / "f.py").write_text(
        f"from foreclosure_finder.models import Deal\ndef find(cfg):\n    {body}\n")
    deals, _ = run(tmp_path, [listing()], dry_run=True, plugins=["f.py"])
    assert len(deals) == 1


def test_nowhere_to_look(tmp_path):
    with pytest.raises(pipeline.RunFailed, match="nowhere to look"):
        run(tmp_path, [listing()], sources={"auction_com": False})


def test_typed_numbers_work_in_formulas(tmp_path):
    settings = {"output": {"columns": ["Lot Size"], "run_log_sheet": "Run Log"},
                "metrics": [{"name": "Per Lot Foot", "formula": "value / lot_size"}]}
    _, summary = run(tmp_path, [listing()], **settings)
    book = load_workbook(summary.path)
    head = [c.value for c in book["Prospects"][1]]
    book["Prospects"].cell(row=2, column=head.index("Lot Size") + 1, value=5000)
    book.save(summary.path)
    deals, _ = run(tmp_path, [listing()], **settings)
    assert deals[0].metrics["Per Lot Foot"] == 60
    log = list(load_workbook(summary.path)["Run Log"].values)
    assert log[0][:2] == ("Run", "Read") and len(log) == 3
