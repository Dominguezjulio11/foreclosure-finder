"""Example plugin. Copy it next to your config.yaml and list it there:

    plugins: [my_plugin.py]

Define any of the four functions below; leave out the ones you do not need.
`deal` has every field in foreclosure_finder/models.py, and `cfg` is your
settings.
"""


def find(cfg):
    """Return houses from anywhere else: a county website, a CSV, an API. They
    go through your filters and formulas like the others. To use only these, set
    sources.auction_com to false. This one adds nothing.

    A house looks like this:
        from foreclosure_finder.models import Deal
        Deal(listing_id="1", address="100 Example St", city="Houston", state="TX",
             zip_code="77002", auction_date="2030-01-31", auction_value=300000)
    """
    return []


def enrich(deal, cfg):
    """Add data to a house that passed the listing filters, before its final
    value and filter check.

    `deal.extra` fills your own columns. This one needs "Price per Sqft" in
    output.columns; formulas can then use it as price_per_sqft. A column keeps
    what is already in it unless you tell it to refresh:
        column_options:
          Price per Sqft: {refresh: always}
    """
    if deal.auction_value and deal.sqft:
        deal.extra["Price per Sqft"] = round(deal.auction_value / deal.sqft)


def keep(deal, cfg):
    """Return False to drop a house. Runs after your normal filters."""
    return "MOBILE" not in deal.property_type


def finish(path, deals, cfg):
    """Runs once at the end, with the spreadsheet's path and the houses that
    passed. A good place to send an email or copy the file somewhere.
    cfg["stats"] has the counts of the run."""
    print(f"{len(deals)} house(s) checked out; spreadsheet at {path}")
