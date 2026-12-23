"""The watchlist UI: the scan pages' star column and the symbol rule."""

import pandas as pd

from cloud_signal.mvc.html_creator import TableGenerator
from cloud_signal.paths import PROJECT_ROOT


def test_scan_pages_get_the_star_column(tmp_path):
    csv = tmp_path / "Test-sum-cloud-tkx-merged.csv"
    pd.DataFrame(
        {"Symbol": ["AAPL"], "Name": ["Apple"], "Close": [1.0], "Total Score Sum": [3]}
    ).to_csv(csv, index=False)
    page = TableGenerator(str(csv)).generate_tabulator_html_table("Test")
    assert '<script src="../../assets/watchlist.js"></script>' in page
    # Before the table is built, after the header filters are set up.
    star = page.index("Watchlist.starColumn()")
    assert page.index("headerFilterFunc") < star < page.index('new Tabulator("#dataTableTabulator"')
    # The initial sort still uses the last column, not the star.
    assert "tableColumns[tableColumns.length - 1].field" in page


def test_watchlist_symbol_rule_matches_the_database():
    # assets/watchlist.js and the migration must accept the same symbols.
    script = (PROJECT_ROOT / "assets" / "watchlist.js").read_text(encoding="utf-8")
    migration = next((PROJECT_ROOT / "supabase" / "migrations").glob("*watchlists*.sql"))
    assert "const SYMBOL = /^[A-Za-z0-9._=^-]{1,24}$/;" in script
    assert "check (symbol ~ '^[A-Za-z0-9._=^-]{1,24}$')" in migration.read_text(encoding="utf-8")
    symbols = set()
    for asset_list in (PROJECT_ROOT / "asset_list").glob("*.csv"):
        symbols |= set(pd.read_csv(asset_list)["symbol"].dropna().astype(str).str.replace("/", ""))
    bad = sorted(s for s in symbols if not pd.Series([s]).str.fullmatch(r"[A-Za-z0-9._=^-]{1,24}").iloc[0])
    assert bad == []
