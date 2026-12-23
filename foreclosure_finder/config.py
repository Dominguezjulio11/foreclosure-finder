"""Load, merge and validate the settings file.

``config.example.yaml`` is the single source of defaults. A user file only
needs the keys it changes. Lists are replaced, not merged.
"""
from __future__ import annotations

import copy
import difflib
import math
import re
from pathlib import Path

import yaml

from .formulas import NAMES, Formula, FormulaError, field_name
from .valuation import BUILT_IN, DEPENDS
from .workbook import COLUMNS, RESERVED, SETTINGS_TAB

EXAMPLE = Path(__file__).with_name("config.example.yaml")

STATES = frozenset(
    "AL AK AZ AR CA CO CT DE DC FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO "
    "MT NE NV NH NJ NM NY NC ND OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY".split()
)
METHODS = ("median", "mean", "lowest", "highest", "auction", "zillow")
OCCUPANCY = ("any", "vacant", "occupied")
ON_RUN = ("new", "keep", "archive")
WINDOW_RULES = ("new", "all", "none")
FORMATS = ("text", "number", "money", "percent", "link")
REQUIRED_COLUMNS = ("Status", "Address", "Zip", "Listing Id")

_RANGES = (
    ("days_out_min", "days_out_max"),
    ("value_min", "value_max"),
    ("margin_min", "margin_max"),
    ("sqft_min", "sqft_max"),
)


class ConfigError(Exception):
    """A settings problem, worded for the person who has to fix it."""


def defaults() -> dict:
    return yaml.safe_load(EXAMPLE.read_text(encoding="utf-8"))


def load(path, overrides=()) -> dict:
    """Settings from ``path`` on top of the defaults, then ``key=value``
    overrides. Adds ``base_dir``, which relative paths are resolved against."""
    path = Path(path).expanduser()
    try:
        user = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except FileNotFoundError:
        raise ConfigError(
            f"no settings file at {path} - create one with: foreclosure-finder init"
        ) from None
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as exc:
        raise ConfigError(f"could not read {path}: {exc}") from None
    if not isinstance(user, dict):
        raise ConfigError(f"{path} should contain settings such as 'filters:'")
    for item in overrides:
        _override(user, item)
    return build(user, path.resolve().parent)


def build(user=None, base_dir=".") -> dict:
    """Merge ``user`` onto the defaults and validate."""
    cfg = defaults()
    _merge(cfg, copy.deepcopy(user or {}), "")
    _validate(cfg)
    cfg["base_dir"] = Path(base_dir)
    return cfg


def resolve(cfg, value) -> Path:
    """A path setting, relative to the settings file's folder."""
    return cfg["base_dir"] / Path(str(value)).expanduser()


def _override(user, item):
    key, sep, raw = item.partition("=")
    parts = key.strip().split(".")
    if not sep or not all(parts):
        raise ConfigError(f"--set needs section.key=value, got {item!r}")
    try:
        value = yaml.safe_load(raw)
    except yaml.YAMLError as exc:
        raise ConfigError(f"--set {item!r}: {exc}") from None
    node = user
    for part in parts[:-1]:
        if node.get(part) is None:
            node[part] = {}
        node = node[part]
        if not isinstance(node, dict):
            raise ConfigError(f"--set {item!r}: {part!r} is not a section")
    node[parts[-1]] = value


def _merge(base, user, prefix):
    for key, value in user.items():
        if key not in base:
            near = difflib.get_close_matches(str(key), [str(k) for k in base], n=1)
            hint = f" - did you mean '{prefix}{near[0]}'?" if near else ""
            raise ConfigError(f"unknown setting '{prefix}{key}'{hint}")
        if prefix + str(key) == "output.column_options":     # free-form: any column name
            base[key] = value
        elif isinstance(base[key], dict):
            if value is None:       # a section header with nothing under it
                continue
            if not isinstance(value, dict):
                raise ConfigError(f"'{prefix}{key}' is a section and needs settings under it")
            _merge(base[key], value, f"{prefix}{key}.")
        else:
            base[key] = value


# --- validation ---------------------------------------------------------------

def _is_number(value) -> bool:
    return (isinstance(value, (int, float)) and not isinstance(value, bool)
            and math.isfinite(value))


def _number(section, name, key, optional=True, low=0, high=None, whole=False):
    value = section[key]
    if value is None and optional:
        return
    if not _is_number(value) or (whole and int(value) != value):
        kind = "a whole number" if whole else "a number"
        raise ConfigError(f"{name}.{key} should be {kind}{' or null' if optional else ''}, "
                          f"got {value!r}")
    if (low is not None and value < low) or (high is not None and value > high):
        limit = f"{low} or more" if high is None else f"between {low} and {high}"
        raise ConfigError(f"{name}.{key} should be {limit}, got {value!r}")


def _flag(section, name, key):
    if not isinstance(section[key], bool):
        raise ConfigError(f"{name}.{key} should be true or false, got {section[key]!r}")


def _choice(section, name, key, choices):
    value = str(section[key]).strip().lower()
    if value not in choices:
        raise ConfigError(f"{name}.{key} should be one of {', '.join(choices)}, got {section[key]!r}")
    section[key] = value


def _texts(section, name, key) -> list[str]:
    value = section[key]
    if value is None:
        value = []
    if isinstance(value, str):
        value = [part for part in value.split(",") if part.strip()]
    elif isinstance(value, int) and not isinstance(value, bool):
        value = [value]
    if not isinstance(value, list):
        raise ConfigError(f"{name}.{key} should be a list, e.g. [A, B]")
    for item in value:
        if isinstance(item, bool):
            # YAML 1.1 reads a bare NO / ON / YES as true/false.
            raise ConfigError(f"{name}.{key}: put quotes around words like \"NO\" or \"ON\"")
        if not isinstance(item, (str, int)) or not str(item).strip():
            raise ConfigError(f"{name}.{key} has an entry that is not text: {item!r}")
    section[key] = [str(item).strip() for item in value]
    return section[key]


def _validate(cfg):
    _validate_filters(cfg["filters"])

    val = cfg["valuation"]
    _choice(val, "valuation", "method", METHODS)
    _number(val, "valuation", "offer_pct", high=100)
    _number(val, "valuation", "repair_cost", optional=False)
    _number(val, "valuation", "repair_cost_per_sqft")
    _number(val, "valuation", "fee", optional=False)

    src = cfg["sources"]
    for key in src:
        _flag(src, "sources", key)
    if val["method"] == "zillow" and not src["zillow"]:
        raise ConfigError("valuation.method is zillow but sources.zillow is false")

    scan = cfg["scan"]
    _number(scan, "scan", "max_pages", optional=False, low=1, whole=True)
    _number(scan, "scan", "max_new_per_run", whole=True)
    _number(scan, "scan", "timeout_seconds", optional=False, low=1)
    _name(scan, "scan", "product_type")
    _name(scan, "scan", "user_agent", optional=True)
    delay = scan["delay_seconds"]
    if _is_number(delay):
        delay = scan["delay_seconds"] = [delay, delay]
    if (not isinstance(delay, list) or len(delay) != 2 or not all(map(_is_number, delay))
            or not 1 <= delay[0] <= delay[1]):
        raise ConfigError("scan.delay_seconds should be [shortest, longest] with at least 1 second")

    _validate_output(cfg["output"])
    _items(cfg, "metrics", ("name", "formula"), ("format",))
    cfg["compiled"] = {"metrics": _metrics(cfg), "flags": [], "rules": []}
    names = NAMES | _own_fields(cfg) | {field_name(name) for name in cfg["compiled"]["metrics"]}
    cfg["compiled"]["order"] = _order(cfg["compiled"]["metrics"])
    for item in _items(cfg, "flags", ("name", "when")):
        cfg["compiled"]["flags"].append(
            (item["name"], _formula(f"flags: {item['name']}", item["when"], names)))
    for rule in _rules(cfg["filters"]):
        cfg["compiled"]["rules"].append(_formula("filters.rules", rule, names))

    _place_metrics(cfg)
    _column_options(cfg)
    _texts(cfg, "settings", "plugins")


def _formula(where, source, names):
    if isinstance(source, bool) or not isinstance(source, (str, int, float)):
        raise ConfigError(f"{where}: write the formula as text, got {source!r}")
    try:
        return Formula(source, names)
    except FormulaError as exc:
        raise ConfigError(f"{where} {exc}") from None


def _items(cfg, section, needed, optional=()):
    """A list of {name: ..., other: ...} entries."""
    items = cfg[section] = cfg[section] or []
    if not isinstance(items, list):
        raise ConfigError(f"{section} should be a list")
    seen = set()
    for item in items:
        if not isinstance(item, dict) or not set(needed) <= set(item) <= {*needed, *optional}:
            raise ConfigError(f"{section}: each entry needs {' and '.join(needed)}, got {item!r}")
        if not isinstance(item["name"], str) or not item["name"].strip():
            raise ConfigError(f"{section}: a name should be text, got {item['name']!r}")
        item["name"] = item["name"].strip()
        if item["name"].casefold() in seen:
            raise ConfigError(f"{section} lists '{item['name']}' twice")
        seen.add(item["name"].casefold())
    return items


def _rules(filt):
    rules = filt["rules"] = filt["rules"] or []
    if not isinstance(rules, list):
        raise ConfigError('filters.rules should be a list, e.g. ["margin > 50000"]')
    _choice(filt, "filters", "rules_missing_data", ("keep", "drop"))
    return rules


def _own_fields(cfg) -> set[str]:
    """Your own columns, which plugins can fill, as formula names."""
    metrics = {item["name"].casefold() for item in cfg["metrics"]}
    return {field_name(c) for c in cfg["output"]["columns"]
            if c not in COLUMNS and c.casefold() not in metrics} - {""}


def _column_options(cfg):
    options = cfg["output"]["column_options"] = cfg["output"]["column_options"] or {}
    if not isinstance(options, dict):
        raise ConfigError("output.column_options should look like {Owner: {width: 30}}")
    columns = {c.casefold(): c for c in [*COLUMNS, *RESERVED, *cfg["output"]["columns"]]}
    clean = {}
    for name, option in options.items():
        real = columns.get(str(name).casefold())
        where = f"output.column_options: {name}"
        if real is None:
            raise ConfigError(f"{where} is not one of your columns")
        if not isinstance(option, dict) or not set(option) <= {
                "title", "width", "format", "refresh"}:
            raise ConfigError(f"{where} can have title, width, format and refresh")
        if "title" in option and (not isinstance(option["title"], str) or not option["title"].strip()):
            raise ConfigError(f"{where}: title should be text")
        if "width" in option:
            _number(option, where, "width", optional=False, low=1, high=255)
        if "format" in option:
            _choice(option, where, "format", FORMATS)
        if "refresh" in option:
            _choice(option, where, "refresh", ("never", "found", "always"))
        if real in (*REQUIRED_COLUMNS, *RESERVED, "Date Added", "Last Seen", "Times Seen") \
                and set(option) & {"format", "refresh"}:
            raise ConfigError(f"{where}: only the title and width of this column can be changed")
        clean[real] = {k: v.strip() if k == "title" else v for k, v in option.items()}
    cfg["output"]["column_options"] = clean
    titles = [clean.get(c, {}).get("title", c).casefold()
              for c in [*cfg["output"]["columns"], *RESERVED]]
    hidden = {c.casefold() for c in COLUMNS if c not in cfg["output"]["columns"]}
    renamed = {o["title"].casefold() for o in clean.values() if "title" in o}
    taken = renamed & hidden
    if len(set(titles)) != len(titles) or taken:
        raise ConfigError("output.column_options: a title is already the name of another column"
                          + (f" ({sorted(taken)[0]})" if taken else ""))


def _metrics(cfg):
    """Metric name -> formula."""
    built_in = {name.casefold(): name for name in COLUMNS}
    names = set(NAMES | _own_fields(cfg))
    for item in cfg["metrics"]:
        item["name"] = name = built_in.get(item["name"].casefold(), item["name"])
        if name in COLUMNS and name not in BUILT_IN:
            raise ConfigError(f"metrics: '{name}' holds data from the listing; pick another name")
        if name.casefold() in {r.casefold() for r in RESERVED}:
            raise ConfigError(f"metrics: '{name}' is used by the Archive sheet; pick another name")
        field = field_name(name)
        if name not in BUILT_IN and (not field or field in names):
            raise ConfigError(f"metrics: the name '{name}' is too close to a built-in one")
        item.setdefault("format", "number")
        _choice(item, f"metrics: {name}", "format", FORMATS)
        names.add(field)
    return {item["name"]: _formula(f"metrics: {item['name']}", item["formula"], names)
            for item in cfg["metrics"]}


def _order(metrics) -> list[str]:
    """Every computed column, each after the ones it depends on."""
    fields = {BUILT_IN.get(name) or field_name(name): name for name in [*BUILT_IN, *metrics]}
    order, open_ = [], []

    def visit(name):
        if name in order:
            return
        if name in open_:
            circle = " -> ".join([*open_[open_.index(name):], name])
            raise ConfigError(f"metrics refer to each other in a circle: {circle}")
        open_.append(name)
        for field in sorted(metrics[name].uses if name in metrics else DEPENDS[name]):
            if field in fields:
                visit(fields[field])
        open_.pop()
        order.append(name)

    for name in fields.values():
        visit(name)
    return order


def _place_metrics(cfg):
    """A metric you did not place yourself goes in the last column."""
    columns = cfg["output"]["columns"]
    listed = {c.casefold(): i for i, c in enumerate(columns)}
    for name in cfg["compiled"]["metrics"]:
        if name.casefold() in listed:
            columns[listed[name.casefold()]] = name
        else:
            columns.append(name)
    known = {c.casefold(): c for c in columns} | {c.casefold(): c for c in COLUMNS}
    for section, key in (("output", "sort"), ("scan", "new_first")):
        sort = _texts(cfg[section], section, key)
        for i, item in enumerate(sort):
            name = known.get(item.lstrip("-").strip().casefold())
            if name is None:
                raise ConfigError(f"{section}.{key}: there is no column '{item.lstrip('-')}'")
            sort[i] = ("-" if item.startswith("-") else "") + name
    sort, standard = cfg["output"]["sort"], defaults()["output"]["sort"]
    hidden = [item for item in sort if item.lstrip("-") not in columns]
    if hidden and sort != standard:
        raise ConfigError(f"output.sort: add '{hidden[0].lstrip('-')}' to output.columns to sort by it")
    cfg["output"]["sort"] = [item for item in sort if item not in hidden]


def _validate_filters(filt):
    for key in ("states", "excluded_states"):
        filt[key] = [s.upper() for s in _texts(filt, "filters", key)]
        bad = [s for s in filt[key] if s not in STATES]
        if bad:
            raise ConfigError(f"filters.{key}: use two-letter state codes, not {', '.join(bad)}")
    for key in ("counties", "cities"):
        filt[key] = [s.upper() for s in _texts(filt, "filters", key)]
    zips = _texts(filt, "filters", "zip_codes")
    if any(not re.fullmatch(r"\d{5}", z) for z in zips):
        # An unquoted 07030 is read by YAML as a number and loses its zero.
        raise ConfigError('filters.zip_codes: use five digits in quotes, e.g. ["07030"]')
    for key in ("property_types", "excluded_property_types", "listing_statuses"):
        filt[key] = [s.upper() for s in _texts(filt, "filters", key)]

    for key in ("days_out_min", "days_out_max"):
        _number(filt, "filters", key, whole=True)
    for key in ("value_min", "value_max", "max_value_spread_pct", "beds_min", "baths_min",
                "sqft_min", "sqft_max", "year_built_min"):
        _number(filt, "filters", key)
    for key in ("margin_min", "margin_max", "min_equity_pct"):
        _number(filt, "filters", key, low=None)
    _number(filt, "filters", "placeholder_bid_max", optional=False)
    _texts(filt, "filters", "entity_words")
    _number(filt, "filters", "tolerance_pct", optional=False, high=100)
    for lo, hi in _RANGES:
        if filt[lo] is not None and filt[hi] is not None and filt[lo] > filt[hi]:
            raise ConfigError(f"filters.{lo} is larger than filters.{hi}")
    _choice(filt, "filters", "occupancy", OCCUPANCY)
    for key in ("require_opening_bid", "require_owner", "exclude_entity_owners"):
        _flag(filt, "filters", key)


def _name(section, name, key, optional=False):
    value = section[key]
    if value is None and optional:
        return
    if (not isinstance(value, str) or not value.strip() or not value.isprintable()
            or key == "user_agent" and not value.isascii()):
        raise ConfigError(f"{name}.{key} should be plain text, got {value!r}")
    section[key] = value.strip()


def _validate_output(out):
    if not isinstance(out["workbook"], str) or not out["workbook"].lower().endswith(".xlsx"):
        raise ConfigError("output.workbook should be a file name ending in .xlsx")
    if out["csv"] is not None and (
        not isinstance(out["csv"], str) or not out["csv"].lower().endswith(".csv")
    ):
        raise ConfigError("output.csv should be null or a file name ending in .csv")
    tabs = ["sheet", "archive_sheet", "run_log_sheet"]
    for key in tabs:
        _name(out, "output", key, optional=key == "run_log_sheet")
        if out[key] is None:
            tabs = tabs[:2]
            break
        if len(out[key]) > 31 or re.search(r"[\\/*?:\[\]]", out[key]):
            raise ConfigError(f"output.{key}: a tab name has at most 31 characters and none of "
                              "\\ / * ? : [ ]")
    if len({out[key].casefold() for key in tabs} | {SETTINGS_TAB}) != len(tabs) + 1:
        raise ConfigError(f"output: the tabs {', '.join(tabs)} need different names")
    for key in out["labels"]:
        _name(out["labels"], "output.labels", key, optional=True)
    _number(out, "output", "backups", optional=False, whole=True)
    _choice(out, "output", "archive_outside_window", WINDOW_RULES)

    built_in = {name.casefold(): name for name in COLUMNS}
    columns = [built_in.get(c.casefold(), c) for c in _texts(out, "output", "columns")]
    out["columns"] = columns
    taken = [c for c in columns if c.casefold() in {r.casefold() for r in RESERVED}]
    if taken:
        raise ConfigError(f"output.columns: '{taken[0]}' is used by the Archive sheet; pick another name")
    for name in REQUIRED_COLUMNS:
        if name not in columns:
            columns.insert(0 if name == "Status" else len(columns), name)
    folded = [c.casefold() for c in columns]
    repeats = sorted({c for c in columns if folded.count(c.casefold()) > 1})
    if repeats:
        raise ConfigError(f"output.columns lists the same column twice: {', '.join(repeats)}")

    statuses = out["statuses"]
    if not isinstance(statuses, list) or not statuses:
        raise ConfigError("output.statuses should be a list of statuses")
    names = []
    for st in statuses:
        if not isinstance(st, dict) or not isinstance(st.get("name"), str) or not st["name"].strip():
            raise ConfigError('output.statuses: each one needs a name (put quotes around "NO" or "YES")')
        extra = set(st) - {"name", "on_run", "color"}
        if extra:
            raise ConfigError(f"output.statuses: unknown setting {sorted(map(str, extra))[0]!r}")
        st["name"] = st["name"].strip().upper()
        if "," in st["name"] or '"' in st["name"]:
            raise ConfigError(f"output.statuses: {st['name']!r} cannot contain a comma or a quote")
        st.setdefault("on_run", "keep")
        _choice(st, "output.statuses", "on_run", ON_RUN)
        color = str("FFFFFF" if st.get("color") is None else st["color"]).lstrip("#").upper()
        if not re.fullmatch(r"[0-9A-F]{6}", color):
            raise ConfigError(f"output.statuses: {st['name']} needs a color like C6EFCE, in quotes "
                              "if it is all digits")
        st["color"] = color
        names.append(st["name"])
    if len(set(names)) != len(names):
        raise ConfigError("output.statuses lists the same status twice")
    if len(",".join(names)) > 255:
        raise ConfigError("output.statuses: the names are too long for an Excel dropdown "
                          "(255 characters in total)")
    if not any(st["on_run"] == "new" for st in statuses):
        raise ConfigError("output.statuses needs one status with on_run: new, for fresh rows")
