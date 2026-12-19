"""Scans built by filtering another market's results to a list of symbols.

* SPDR sector pages: the S&P 500 scans limited to each sector ETF's holdings.
* Dow Jones 30 from the Russell 1000: the Russell results for the Dow members.
"""

from __future__ import annotations

import logging
from pathlib import Path

import pandas as pd

from cloud_signal.mvc.html_creator import (
    TableGenerator,
    generate_cloud_and_tk_cross_pages,
)

logger = logging.getLogger(__name__)

ETF_SECTORS = (
    ("XLC", "Communication Services"),
    ("XLY", "Consumer Discretionary"),
    ("XLP", "Consumer Staples"),
    ("XLE", "Energy"),
    ("XLF", "Financials"),
    ("XLV", "Health Care"),
    ("XLI", "Industrials"),
    ("XLB", "Materials"),
    ("XLRE", "Real Estate"),
    ("XLK", "Technology"),
    ("XLU", "Utilities"),
)
SPX500_SUM = "output/sum/SPX500-sum-cloud-tkx-merged.csv"
SPX500_CHIKOU = "output/sum/SPX500-chikou-merged.csv"


def holdings_path(ticker: str) -> str:
    return f"asset_list/SPDR_ETF/index-holdings-{ticker.lower()}.csv"


def read_holdings(ticker: str) -> pd.Series:
    """Symbols held by a sector ETF (the file has one title row)."""
    return pd.read_csv(holdings_path(ticker), skiprows=1, usecols=["Symbol"])[
        "Symbol"
    ]


def filtered_scan(symbols, source_csv, output_csv, title) -> pd.DataFrame:
    """Rows of ``source_csv`` for ``symbols`` (in list order), plus pages."""
    source = pd.read_csv(source_csv)
    result = pd.merge(
        pd.DataFrame({"Symbol": list(symbols)}), source, on="Symbol"
    )
    Path(output_csv).parent.mkdir(parents=True, exist_ok=True)
    result.to_csv(output_csv, index=False)
    generate_cloud_and_tk_cross_pages(output_csv, title)
    logger.info("Wrote %s (%d of %d symbols)", output_csv, len(result), len(symbols))
    return result


def spdr_sector_pages() -> None:
    """Cloud, TK Cross and Chikou pages for each SPDR sector ETF."""
    for ticker, sector in ETF_SECTORS:
        if not Path(holdings_path(ticker)).exists():
            logger.warning("Missing holdings list for %s", ticker)
            continue
        holdings = read_holdings(ticker)
        if Path(SPX500_SUM).exists():
            filtered_scan(
                holdings,
                SPX500_SUM,
                f"output/sum/SPDR_ETF-{ticker}-sum-cloud-tkx-merged.csv",
                f"{ticker} - {sector} Cloud Scan",
            )
        if Path(SPX500_CHIKOU).exists():
            _sector_chikou_page(ticker, sector, holdings)


def _sector_chikou_page(ticker: str, sector: str, holdings: pd.Series) -> None:
    scan = pd.read_csv(SPX500_CHIKOU)
    result = scan[scan["Symbol"].isin(holdings)]
    output_path = f"output/sum/SPDR_ETF-{ticker}-chikou-merged.csv"
    result.to_csv(output_path, index=False)
    hidden_columns = [c for c in result.columns if "Chikou Direction" in c]
    generator = TableGenerator(output_path)
    html = generator.generate_html_table(
        f"{ticker} - {sector} Chikou Scan", hidden_columns=hidden_columns
    )
    generator.save_html_table(html, output_path + ".html")


def dj30_from_russell() -> None:
    """Dow Jones 30 scan taken from the Russell 1000 results."""
    symbols = pd.read_csv("asset_list/DowJones30.csv", usecols=["symbol"])
    filtered_scan(
        symbols["symbol"],
        "output/sum/Russell1000-sum-cloud-tkx-merged.csv",
        "output/sum/DowJones30-sum-cloud-tkx-merged_from_rs1000.csv",
        "Dow Jones 30",
    )


EXTRAS = {
    "spdr_sector_pages": spdr_sector_pages,
    "dj30_from_russell": dj30_from_russell,
}
