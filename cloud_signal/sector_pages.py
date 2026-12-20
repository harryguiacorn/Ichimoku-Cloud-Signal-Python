"""Scans built by filtering another market's results to a list of symbols.

* SPDR sector pages: the S&P 500 scans grouped by GICS sector (one page per
  sector ETF).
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

# (ETF, page label, GICS sector). Each Select Sector SPDR holds the S&P 500
# companies of one GICS sector, so the pages group the S&P 500 scan by the
# "sector" column of asset_list/SPX500.csv (from Wikipedia's S&P 500 list,
# refreshed with the symbols).
ETF_SECTORS = (
    ("XLC", "Communication Services", "Communication Services"),
    ("XLY", "Consumer Discretionary", "Consumer Discretionary"),
    ("XLP", "Consumer Staples", "Consumer Staples"),
    ("XLE", "Energy", "Energy"),
    ("XLF", "Financials", "Financials"),
    ("XLV", "Health Care", "Health Care"),
    ("XLI", "Industrials", "Industrials"),
    ("XLB", "Materials", "Materials"),
    ("XLRE", "Real Estate", "Real Estate"),
    ("XLK", "Technology", "Information Technology"),
    ("XLU", "Utilities", "Utilities"),
)
SPX500_LIST = "asset_list/SPX500.csv"
SPX500_SUM = "output/sum/SPX500-sum-cloud-tkx-merged.csv"
SPX500_CHIKOU = "output/sum/SPX500-chikou-merged.csv"


def sector_members() -> dict[str, list[str]]:
    """GICS sector -> S&P 500 symbols, from the S&P 500 asset list."""
    listing = pd.read_csv(SPX500_LIST)
    if "sector" not in listing:
        raise ValueError(f"{SPX500_LIST} has no sector column; refresh the S&P 500 symbols")
    listing = listing.dropna(subset=["symbol", "sector"])
    return {
        sector: group["symbol"].astype(str).str.strip().tolist()
        for sector, group in listing.groupby(listing["sector"].str.strip())
    }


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
    try:
        members = sector_members()
    except (FileNotFoundError, ValueError) as error:
        logger.warning("Sector pages skipped: %s", error)
        return
    for ticker, label, gics in ETF_SECTORS:
        symbols = members.get(gics, [])
        if not symbols:
            logger.warning("No S&P 500 companies in the %s sector", gics)
            continue
        if Path(SPX500_SUM).exists():
            filtered_scan(
                symbols,
                SPX500_SUM,
                f"output/sum/SPDR_ETF-{ticker}-sum-cloud-tkx-merged.csv",
                f"{ticker} - {label} Cloud Scan",
            )
        if Path(SPX500_CHIKOU).exists():
            _sector_chikou_page(ticker, label, symbols)


def _sector_chikou_page(ticker: str, sector: str, symbols: list[str]) -> None:
    scan = pd.read_csv(SPX500_CHIKOU)
    result = scan[scan["Symbol"].isin(symbols)]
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
