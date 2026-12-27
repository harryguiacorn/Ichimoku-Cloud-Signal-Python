import re
from datetime import UTC
from pathlib import Path

import pandas as pd

from cloud_signal.mvc.html_creator import TableGenerator
from cloud_signal.site_pages import (
    REMOVED_PAGES,
    markets,
    record_page_update,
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
    assert "/output/sum/SPX500-tk-cross-merged.csv.html /scans/sp500/tk-cross 301" in rules
    assert len(rules) == len(REMOVED_PAGES) + len(markets()) * 3 * 3
    # The CSVs are the data the site reads: their own addresses stay.
    assert not any(rule.split()[0].endswith(".csv") for rule in rules)


def test_site_page_is_written_to_scans_folder(tmp_path):
    sum_dir = tmp_path / "output" / "sum"
    sum_dir.mkdir(parents=True)
    csv_path = sum_dir / "SPX500-chikou-merged.csv"
    pd.DataFrame(
        [["AAPL", "Apple", 1.0, 2]],
        columns=["Symbol", "Name", "Close", "Chikou Score Sum"],
    ).to_csv(csv_path, index=False)

    TableGenerator(str(csv_path)).save_page("S&P 500 Chikou Scan")

    page = tmp_path / "scans" / "sp500" / "chikou.html"
    assert page.exists()
    assert [path.name for path in sum_dir.iterdir()] == [csv_path.name]
    html = page.read_text(encoding="utf-8")
    assert 'href="../../css/scan-page.css"' in html
    # Theme and text size: site.js runs in <head>, site.css loads after the page styles.
    assert '<script src="../../assets/site.js"></script>' in html.split("</head>")[0]
    assert html.index("../../css/scan-page.css") < html.index("../../assets/site.css")


def test_every_site_page_loads_the_shared_theme():
    root = Path(__file__).resolve().parents[1]
    pages = [
        "index.html", "404.html", "screener.html", "breadth.html", "status.html", "combined.html",
        *sorted(str(p.relative_to(root)) for p in (root / "lab").glob("*.html")),
        *sorted(str(p.relative_to(root)) for p in (root / "account").glob("*.html")),
        *sorted(str(p.relative_to(root)) for p in (root / "scans").glob("*/*.html")),
    ]
    for page in pages:
        head = (root / page).read_text(encoding="utf-8").split("</head>")[0]
        assert "assets/site.js" in head, page
        assert "assets/site.css" in head, page


def test_every_market_has_the_scores_the_breadth_charts_read():
    # breadth.html reads these columns from each market's committed CSVs in
    # output/sum (see BREADTH_SCANS there).
    root = Path(__file__).resolve().parent.parent
    for market in markets():
        # Kraken has 15-day bars instead of monthly ones.
        timeframes = ("1H", "1D", "1W", "15D" if market["slug"] == "kraken" else "1M")
        expected = {
            "{cloud}-sum-cloud-tkx-merged.csv": (
                *(f"{tf} Cloud Score" for tf in timeframes), "Cloud Score Sum",
                *(f"{tf} TKx Score" for tf in timeframes), "TKx Score Sum",
            ),
            "{chikou}-chikou-merged.csv": (
                *(f"{tf} Chikou Count" for tf in timeframes), "Chikou Score Sum",
            ),
        }
        for pattern, score_columns in expected.items():
            csv_path = root / "output" / "sum" / pattern.format(**market)
            assert csv_path.exists(), csv_path
            columns = pd.read_csv(csv_path, nrows=0).columns
            for column in ("Symbol", *score_columns):
                assert column in columns, f"{csv_path.name} is missing {column}"


def test_scan_page_update_times_are_recorded_for_breadth_page(tmp_path):
    import json
    from datetime import datetime, timedelta, timezone

    sum_dir = tmp_path / "output" / "sum"
    sum_dir.mkdir(parents=True)
    cloud_csv = sum_dir / "HSI-sum-cloud-tkx-merged.csv"
    chikou_csv = sum_dir / "HSI-chikou-merged.csv"
    hk = timezone(timedelta(hours=8))

    record_page_update(cloud_csv, datetime(2026, 12, 18, 16, 30, tzinfo=hk))
    record_page_update(chikou_csv, datetime(2026, 12, 18, 9, 0, tzinfo=UTC))
    assert record_page_update(sum_dir / "Unknown-chikou-merged.csv") is None

    stamps = json.loads((tmp_path / "scans" / "hang-seng" / "updated.json").read_text())
    assert stamps == {
        "cloud": "2026-12-18T08:30:00+00:00",
        "chikou": "2026-12-18T09:00:00+00:00",
    }


def test_removed_pages_redirect_to_pages_that_exist():
    root = Path(__file__).resolve().parents[1]
    committed = (root / "_redirects").read_text(encoding="utf-8").splitlines()
    assert [line for line in committed if not line.startswith("#")] == redirect_rules()
    for old, new in REMOVED_PAGES.items():
        assert not (root / f"{old.strip('/').removesuffix('.html')}.html").exists(), old
        assert (root / f"{new.split('#')[0].strip('/')}.html").exists(), new


def test_hand_written_pages_link_to_files_that_exist():
    root = Path(__file__).resolve().parents[1]
    pages = [*root.glob("*.html"), *(root / "lab").glob("*.html"), *(root / "account").glob("*.html")]
    for page in pages:
        for href in re.findall(r'<(?:a|link)\b[^>]*?\shref="([^"#?]+)', page.read_text(encoding="utf-8")):
            if re.match(r"[a-z]+:|//", href) or "${" in href:
                continue
            target = root / href.lstrip("/") if href.startswith("/") else page.parent / href
            if target.is_dir():
                target /= "index.html"
            assert target.exists(), f"{page.relative_to(root)} links to {href}"
