import pytest

from foreclosure_finder import config
from foreclosure_finder.config import ConfigError

from .helpers import cfg


def test_defaults_are_valid_and_overridable():
    c = config.build({"filters": {"value_min": 1}, "valuation": None})
    assert c["filters"]["value_min"] == 1
    assert c["filters"]["value_max"] == config.defaults()["filters"]["value_max"]
    assert c["valuation"] == config.defaults()["valuation"]


@pytest.mark.parametrize("user, message", [
    ({"filters": {"valu_min": 1}}, "did you mean 'filters.value_min'"),
    ({"filters": {"value_min": "lots"}}, "should be a number"),
    ({"filters": {"value_min": float("nan")}}, "should be a number"),
    ({"filters": {"value_min": 9, "value_max": 1}}, "larger than"),
    ({"filters": {"states": ["Texas"]}}, "two-letter"),
    ({"filters": {"zip_codes": [7030]}}, "in quotes"),
    ({"filters": {"cities": [False]}}, "put quotes"),
    ({"filters": []}, "is a section"),
    ({"output": {"columns": ["archive reason"]}}, "Archive sheet"),
    ({"output": {"statuses": [{"name": "A", "on_run": "new", "color": 0}]}}, "in quotes"),
    ({"scan": {"delay_seconds": 0}}, "at least 1 second"),
    ({"valuation": {"method": "guess"}}, "should be one of"),
    ({"valuation": {"method": "zillow"}, "sources": {"zillow": False}}, "sources.zillow is false"),
    ({"output": {"workbook": "a.txt"}}, ".xlsx"),
    ({"output": {"columns": ["Notes", "notes"]}}, "twice"),
    ({"output": {"statuses": [{"name": "A", "on_run": "keep"}]}}, "on_run: new"),
    ({"output": {"statuses": [{"name": False}]}}, "needs a name"),
])
def test_mistakes_are_explained(user, message):
    with pytest.raises(ConfigError, match=message):
        cfg(**user)


def test_required_columns_are_added():
    assert cfg(output={"columns": ["Owner"]})["output"]["columns"] == [
        "Status", "Owner", "Address", "Zip", "Listing Id"]


@pytest.mark.parametrize("user, message", [
    ({"metrics": [{"name": "X"}]}, "needs name and formula"),
    ({"metrics": [{"name": "X", "formula": "valu + 1"}]}, "unknown name 'valu'"),
    ({"metrics": [{"name": "X", "formula": "value +"}]}, "not a valid formula"),
    ({"metrics": [{"name": "Address", "formula": "value"}]}, "holds data from the listing"),
    ({"metrics": [{"name": "Max Offer", "formula": "suggested_offer"}]}, "in a circle"),
    ({"metrics": 5}, "should be a list"),
    ({"scan": {"user_agent": "Bob\u2019s"}}, "plain text"),
    ({"output": {"columns": ["Value"], "sort": ["-Margin"]}}, "add 'Margin'"),
    ({"metrics": [{"name": "X", "formula": "1", "format": "euro"}]}, "should be one of"),
    ({"flags": [{"name": "X", "when": True}]}, "as text"),
    ({"filters": {"rules": ["__import__('os')"]}}, "can only call"),
    ({"filters": {"rules": ["value.real > 1"]}}, "do not support"),
    ({"output": {"sort": ["Nope"]}}, "no column"),
    ({"output": {"column_options": {"Nope": {"width": 9}}}}, "not one of your columns"),
    ({"output": {"column_options": {"Owner": {"size": 9}}}}, "format and refresh"),
    ({"output": {"column_options": {"Owner": {"title": "Notes"}}}}, "another column"),
    ({"output": {"column_options": {"Owner": {"title": "Est. Debt"}}, "columns": ["Owner"]}}, "another column"),
    ({"output": {"sheet": "a/b"}}, "tab name"),
    ({"output": {"sheet": "archive"}}, "different names"),
    ({"output": {"labels": {"not_found": 5}}}, "plain text"),
])
def test_formula_mistakes_are_explained(user, message):
    with pytest.raises(ConfigError, match=message):
        cfg(**user)


def test_lists_and_column_names_are_forgiving():
    c = cfg(filters={"states": "tx, ga"}, output={"columns": ["notes", "PHONE", "My Own"]})
    assert c["filters"]["states"] == ["TX", "GA"]
    assert c["output"]["columns"][:4] == ["Status", "Notes", "Phone", "My Own"]


def test_load_with_command_line_overrides(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text("filters:\n  states: [GA]\n")
    c = config.load(path, ["filters.states=tx", "scan.max_pages=2"])
    assert c["filters"]["states"] == ["TX"] and c["scan"]["max_pages"] == 2
    assert config.resolve(c, "out/a.xlsx") == tmp_path / "out/a.xlsx"
    with pytest.raises(ConfigError, match="section.key=value"):
        config.load(path, ["oops"])
    with pytest.raises(ConfigError, match="init"):
        config.load(tmp_path / "missing.yaml")
