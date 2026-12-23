"""Load the user's own Python files. See examples/plugin_example.py."""
from __future__ import annotations

import importlib.util
import logging
from dataclasses import fields
from pathlib import Path

from .config import ConfigError, resolve
from .models import Deal, zip5
from .parse import number, text

log = logging.getLogger(__name__)

HOOKS = ("find", "keep", "enrich", "finish")


def load(cfg) -> list:
    modules = []
    for i, name in enumerate(cfg["plugins"]):
        path = resolve(cfg, name)
        if not path.is_file():
            raise ConfigError(f"plugins: no file at {path}")
        spec = importlib.util.spec_from_file_location(f"foreclosure_finder_plugin_{i}", path)
        if spec is None:
            raise ConfigError(f"plugins: {path} is not a .py file")
        module = importlib.util.module_from_spec(spec)
        try:
            spec.loader.exec_module(module)
        except Exception as exc:
            raise ConfigError(f"plugins: {path} failed to load: {exc!r}") from exc
        if not any(callable(getattr(module, hook, None)) for hook in HOOKS):
            raise ConfigError(f"plugins: {path} defines none of {', '.join(HOOKS)}")
        modules.append(module)
    return modules


def find(modules, cfg):
    """(houses from every find(), whether all of them worked)."""
    houses, complete = [], True
    for module in modules:
        function = getattr(module, "find", None)
        if not callable(function):
            continue
        name = Path(module.__file__).stem
        try:
            found = [tidy(deal) for deal in function(cfg) or []]
            if not all(deal.address for deal in found):
                raise ValueError("a house has no address")
        except Exception:
            log.exception("plugin %s: find() failed; it should return a list of Deal objects",
                          module.__file__)
            complete = False
            continue
        for deal in found:
            if deal.listing_id:       # cannot be mistaken for another source's id
                deal.listing_id = f"plugin:{name}:{deal.listing_id}"
        houses += found
    return houses, complete


def tidy(deal) -> Deal:
    """Plugins often pass numbers as text, or None for no text."""
    if not isinstance(deal, Deal):
        raise TypeError(f"expected a Deal, got {type(deal).__name__}")
    for f in fields(Deal):
        value = getattr(deal, f.name)
        if f.type == "str":
            setattr(deal, f.name, zip5(value) if f.name == "zip_code" else text(value))
        elif f.type == "float | None":
            setattr(deal, f.name, number(value))
        elif f.type == "int | None":
            n = number(value)
            setattr(deal, f.name, None if n is None else int(n))
    if isinstance(deal.owners, str):
        deal.owners = [deal.owners]
    deal.owners = [name for name in map(text, deal.owners or []) if name]
    deal.state = deal.state.upper()
    return deal


def call(modules, hook, *args):
    """Run ``hook`` in every plugin that has it, yielding the results. A
    plugin that fails is logged and skipped; the run goes on."""
    for module in modules:
        function = getattr(module, hook, None)
        if callable(function):
            try:
                yield function(*args)
            except Exception:
                log.exception("plugin %s: %s() failed", module.__file__, hook)
