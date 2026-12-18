from pathlib import Path

import pandas as pd

from cloud_signal.mvc.html_creator import TableGenerator
from cloud_signal.site_pages import (
    markets,
    redirect_rules,
    scan_page,
    scan_page_path,
)


def test_slugs_are_unique_and_url_safe():
    slugs = [market["slug"] for market in markets()]
    assert len(slugs) == len(set(slugs))
    assert all(slug == slug.lower() and " " not in slug for slug in slugs)


def test_scan_page_maps_each_scan_csv_to_market_and_scan():
    assert scan_page("output/sum/SPX500-sum-cloud-tkx-merged.csv") == ("sp500", "cloud")
    assert scan_page("output/sum/SPX500-tk-cross-merged.csv") == ("sp500", "tk-cross")
    assert scan_page("output/sum/SPX500-chikou-merged.csv") == ("sp500", "chikou")
    assert scan_page("output/sum/SPDR_ETFS-sum-cloud-tkx-merged.csv") == ("sectors", "cloud")
    assert scan_page("output/sum/SPDR_ETFs-chikou-merged.csv") == ("sectors", "chikou")
    assert scan_page("output/sum/SPDR_ETF-XLRE-tk-cross-merged.csv") == ("xlre", "tk-cross")


def test_scan_page_ignores_csvs_that_are_not_site_pages():
    assert scan_page("output/sum/Unknown-sum-cloud-tkx-merged.csv") is None
    assert scan_page("output/cloud/SPX500-cloud-D.csv") is None
    assert scan_page("/tmp/SPX500-sum-cloud-tkx-merged.csv") is None


def test_scan_page_path_is_under_scans_folder():
    assert scan_page_path("output/sum/HSI-chikou-merged.csv") == Path(
        "scans/hang-seng/chikou.html"
    )


def test_redirects_cover_old_urls_with_and_without_html():
    rules = redirect_rules()
    assert (
        "/output/sum/SPX500-sum-cloud-tkx-merged.csv.tabulator /scans/sp500/cloud 301"
        in rules
    )
    assert (
        "/output/sum/SPDR_ETFs-chikou-merged.csv.tabulator.html /scans/sectors/chikou 301"
        in rules
    )
    assert len(rules) == len(markets()) * 3 * 2


def test_site_page_is_written_to_scans_folder(tmp_path):
    sum_dir = tmp_path / "output" / "sum"
    sum_dir.mkdir(parents=True)
    csv_path = sum_dir / "SPX500-chikou-merged.csv"
    pd.DataFrame(
        [["AAPL", "Apple", 1.0, 2]],
        columns=["Symbol", "Name", "Close", "Chikou Score Sum"],
    ).to_csv(csv_path, index=False)

    generator = TableGenerator(str(csv_path))
    generator.save_html_table(
        generator.generate_html_table("S&P 500 Chikou Scan"), f"{csv_path}.html"
    )

    page = tmp_path / "scans" / "sp500" / "chikou.html"
    assert page.exists()
    assert not (sum_dir / "SPX500-chikou-merged.csv.tabulator.html").exists()
    assert 'href="../../css/scan-page.css"' in page.read_text(encoding="utf-8")
