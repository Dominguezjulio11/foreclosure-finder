# foreclosure-finder

Finds upcoming foreclosure auctions across the US, estimates what each house is
worth, works out an offer, and keeps it all in a spreadsheet you can call from.
Run it as often as you like: it refreshes the numbers and keeps what you typed.

- **No accounts, API keys or browser.** It reads public pages.
- **Everything is a setting:** filters, metrics, offer math, flags, columns,
  statuses, colors and sort order.
- **Bring your own numbers.** It ships with no strategy built in: you set the
  price range, the margins and the offer formula.
- **Extendable:** add your own data sources with a short Python file.

## Install

Needs Python 3.10 or newer.

```bash
git clone https://github.com/Dominguezjulio11/foreclosure-finder.git
cd foreclosure-finder
python3 -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install .
```

## Use

```bash
foreclosure-finder demo          # sample spreadsheet with invented houses
foreclosure-finder init          # creates config.yaml
foreclosure-finder check         # checks your settings
foreclosure-finder run --limit 5 # quick try with 5 houses
foreclosure-finder run           # the real thing
```

A run adds up to 50 new houses at a time (`scan.max_new_per_run`). Results go to `output/prospects.xlsx`. With the Zillow check on, allow about 10
seconds per house; `states` is the best way to keep a run short.

| Option | What it does |
|---|---|
| `--set filters.states=TX,GA` | change any setting for one command (repeatable) |
| `--dry-run` | print the houses without touching the spreadsheet |
| `-c other.yaml` | use another settings file, for example one per market |
| `-v` | also show why listings were skipped |

## Customize

Every setting is explained in
[`config.example.yaml`](foreclosure_finder/config.example.yaml), which is what
`init` copies. Your file only needs the lines you change:

```yaml
filters:
  states: [TX, GA]
  days_out_min: 14
  days_out_max: 45
  value_min: 150000
  value_max: 400000
  beds_min: 3

valuation:
  offer_pct: 75
  repair_cost_per_sqft: 25
  fee: 8000

output:
  workbook: output/texas-georgia.xlsx
```

**Metrics.** Write your own as formulas. Each gets a column. Using a built-in name
such as `Value`, `Margin` or `Max Offer` replaces the built-in math:

```yaml
metrics:
  - {name: Price per Sqft, formula: value / sqft, format: money}
  - {name: Max Offer, formula: value * 0.8 - sqft * 15, format: money}
```

**Filter rules and flags** use the same formulas:

```yaml
filters:
  rules:
    - margin >= 0.25 * value
    - county in ["Harris", "Dallas"] or beds >= 4

flags:
  - {name: HIGH TAX, when: annual_tax > 0.03 * value}
```

`foreclosure-finder columns` lists every name a formula can use. Your `flags`
list replaces the default one.

**Columns.** List the ones you want in `output.columns`, in order.
`foreclosure-finder columns` shows what is available. Any other name becomes
your own column.

Change any column's title, width, number format or refresh rule under
`output.column_options`, and the tab names with `output.sheet` and
`output.archive_sheet`.

**Statuses.** Rename them, recolor them, and choose what a run does with each:
`keep` it, `archive` it for good, or treat it as `new`. The sheet groups rows in
the order you list them.

**Plugins.** For anything else, write a Python file with any of `find`
(add houses from another source), `enrich` (add data), `keep` (filter) and
`finish` (runs at the end). Start from
[`examples/plugin_example.py`](examples/plugin_example.py). Plugins run as
normal Python code, so only use ones you trust.

## How the spreadsheet behaves

- **Your work is safe.** Status, Owner, Phone, Notes and your own columns are
  never overwritten unless you ask for it; a run only fills them when blank.
  Formulas can use the numbers you type in your own columns.
- **Houses you are working** (`CONTACTED`, `INTERESTED`) stay and keep refreshing, even
  outside your filters. `Flags` says so, or that the sale is off the calendar.
- **`NEW` houses** that drop off the site or out of your filters are archived.
  If one comes back, so does anything you typed on it.
- **Archived with a status** such as `CLOSED` means never added again. Delete
  the row from the Archive sheet to allow it back.
- **Every run makes a backup** in the `backups` folder first.
- **A failed search** changes nothing. A partial one never archives a house just
  for being missing.

Searching several markets? Give each settings file its own `output.workbook`, so
one market's run does not archive the other's houses.

Keep the header row, and close the file in Excel before a run.

## Where the data comes from

| Data | Source |
|---|---|
| Listing, auction date, opening bid, borrower, value | auction.com |
| Sales history, assessed value, taxes, trustee, debt | auction.com listing details |
| Second value estimate | Zillow |

`Max Offer` is value × `offer_pct` − repairs, and `Suggested Offer` also subtracts
`fee`; both stay blank until you set `offer_pct` or your own formula. Most listings have no opening bid until close to the sale, so `Margin`
is often blank, and about one listing in seven has no owner name. Phone numbers are not looked up; the `Phone` column is for you
or a plugin.

## Run it on a schedule

macOS or Linux, Mondays at 7:00 (`crontab -e`):

```
0 7 * * 1 cd /path/to/foreclosure-finder && .venv/bin/foreclosure-finder run
```

On Windows, point Task Scheduler at `.venv\Scripts\foreclosure-finder.exe` with
the argument `run`, starting in the project folder.

## Please note

Estimates can be wrong; verify a house before making an offer. You are
responsible for following the terms of the sites you use and the laws on
contacting homeowners, including do-not-call and state foreclosure rules. The
tool waits between requests and stops when a site refuses. This project is not
affiliated with auction.com or Zillow.

## Development

```bash
pip install -e ".[dev]"
pytest
```

[MIT license](LICENSE)
