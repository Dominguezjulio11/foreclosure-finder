"""Command line."""
from __future__ import annotations

import argparse
import logging
import sys
import textwrap
from pathlib import Path

from . import __version__, config, demo, formulas, parse, pipeline, plugins, workbook


def _parser():
    ap = argparse.ArgumentParser(
        prog="foreclosure-finder",
        description="Find upcoming foreclosure auctions and track them in a spreadsheet.")
    ap.add_argument("--version", action="version", version=__version__)
    sub = ap.add_subparsers(dest="command", required=True)

    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("-c", "--config", default="config.yaml", help="settings file (default: %(default)s)")
    common.add_argument("--set", action="append", default=[], metavar="KEY=VALUE",
                        help="change one setting for this command, e.g. --set filters.states=TX")

    p = sub.add_parser("init", help="create a settings file to edit")
    p.add_argument("-c", "--config", default="config.yaml", help="where to write it (default: %(default)s)")
    sub.add_parser("check", parents=[common], help="check the settings file")
    p = sub.add_parser("run", parents=[common], help="search and update the spreadsheet")
    p.add_argument("--limit", type=_count, metavar="N", help="check at most N houses (for a quick try)")
    p.add_argument("--dry-run", action="store_true", help="print the houses; do not touch the spreadsheet")
    p.add_argument("-v", "--verbose", action="store_true", help="also show why listings were skipped")
    sub.add_parser("demo", parents=[common], help="write a sample spreadsheet with invented houses")
    sub.add_parser("columns", help="list the built-in columns")
    return ap


def _count(value):
    if not value.isdigit() or int(value) < 1:
        raise argparse.ArgumentTypeError("should be a whole number, 1 or more")
    return int(value)


def main(argv=None) -> int:
    args = _parser().parse_args(argv)
    try:
        return globals()[f"_{args.command}"](args) or 0
    except (config.ConfigError, workbook.WorkbookError, pipeline.RunFailed) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\nstopped", file=sys.stderr)
        return 130


def _init(args):
    path = Path(args.config).expanduser()
    if path.exists():
        raise config.ConfigError(f"{path} already exists")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(config.EXAMPLE.read_text(encoding="utf-8"), encoding="utf-8")
    option = "" if args.config == "config.yaml" else f" -c {args.config}"
    print(f"Created {path}. Edit it, then run: foreclosure-finder run{option}")


def _check(args):
    cfg = config.load(args.config, args.set)
    plugins.load(cfg)
    filt, val = cfg["filters"], cfg["valuation"]

    def span(low, high, unit=""):
        def show(n):
            return f"{unit}{n:,}"
        if low is None and high is None:
            return "any"
        if high is None:
            return f"{show(low)} or more"
        return f"up to {show(high)}" if low is None else f"{show(low)} to {show(high)}"

    metrics = [m["name"] for m in cfg["metrics"]]
    own = [c for c in cfg["output"]["columns"] if c not in workbook.COLUMNS and c not in metrics]
    print("Settings are valid.")
    print(f"  States:       {', '.join(filt['states']) or 'all'}"
          + (f" except {', '.join(filt['excluded_states'])}" if filt["excluded_states"] else ""))
    print(f"  Days out:     {span(filt['days_out_min'], filt['days_out_max'])}")
    print(f"  Value:        {span(filt['value_min'], filt['value_max'], '$')}")
    print(f"  Margin:       {span(filt['margin_min'], filt['margin_max'], '$')}")
    if "Max Offer" not in metrics:
        print("  Max offer:    " + ("not set (valuation.offer_pct)" if val["offer_pct"] is None
                                    else f"{val['offer_pct']}% of value, minus repairs"))
    print(f"  Extra rules:  {'; '.join(r.source for r in cfg['compiled']['rules']) or 'none'}")
    print(f"  Metrics:      {', '.join(metrics) or 'none of your own'}")
    print(f"  Flags:        {', '.join(f['name'] for f in cfg['flags']) or 'none'}")
    print(f"  Your columns: {', '.join(own) or 'none'}")
    print(f"  Workbook:     {config.resolve(cfg, cfg['output']['workbook'])}")


def _run(args):
    logging.basicConfig(level=logging.INFO, format="%(message)s", stream=sys.stderr)
    logging.getLogger("foreclosure_finder").setLevel(logging.DEBUG if args.verbose else logging.INFO)
    cfg = config.load(args.config, args.set)
    deals, summary = pipeline.run(cfg, limit=args.limit, dry_run=args.dry_run)
    if summary is None:
        for d in deals:
            offer = "" if d.suggested_offer is None else f"  offer ${d.suggested_offer:,.0f}"
            print(f"{d.auction_date}  value {parse.money(d.value)}{offer}  {d.label()}")
        print(f"{len(deals)} house(s). Dry run: the spreadsheet was not touched.")
        return
    print(f"{summary.path}: {summary.total} houses ({summary.added} new, {summary.updated} updated, "
          f"{summary.archived} archived, {summary.skipped} skipped because you archived them)")


def _demo(args):
    use_file = Path(args.config).expanduser().exists() or args.config != "config.yaml"
    if use_file:
        cfg = config.load(args.config, args.set)
    else:
        user = {}
        for item in args.set:
            config._override(user, item)
        cfg = config.build(user, Path.cwd())
    path, csv_path = (
        name and (p := config.resolve(cfg, name)).with_name(f"{p.stem}-demo{p.suffix}")
        for name in (cfg["output"]["workbook"], cfg["output"]["csv"]))
    demo.write(cfg, path, csv_path)
    print(f"Wrote {path} with invented houses. Change a Status and run it again to see the merge.")


def _columns(args):
    for name, col in workbook.COLUMNS.items():
        print(f"{name:<18}{'keeps what you type' if col.rule == 'yours' else ''}".rstrip())
    print("\nAny other name in output.columns becomes a column of your own.")
    print("\nNames you can use in formulas (metrics, flags and filters.rules):")
    print(textwrap.fill(", ".join(sorted(formulas.NAMES)), 78, initial_indent="  ",
                        subsequent_indent="  "))
    print("  and your own metrics: \"Price per Sqft\" is written price_per_sqft")
