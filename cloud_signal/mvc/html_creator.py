import html
import json
import logging
import re
from datetime import datetime
from pathlib import Path

import pandas as pd
from pytz import timezone

from cloud_signal.mvc import Util
from cloud_signal.site_pages import record_page_update, scan_page_path

logger = logging.getLogger(__name__)

SPDR_SECTOR_SYMBOLS = {
  "XLB",
  "XLC",
  "XLE",
  "XLF",
  "XLI",
  "XLK",
  "XLP",
  "XLRE",
  "XLU",
  "XLV",
  "XLY",
}


BRAND_MARK_SVG = (
    '<svg class="brand-mark" viewBox="0 0 26 26" aria-hidden="true">'
    '<rect width="26" height="26" rx="6" fill="#2a9d8f" />'
    '<path d="M5 18 L10.5 11.5 L14.5 15 L21 7.5" fill="none" stroke="#fff" '
    'stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" />'
    "</svg>"
)

SEARCH_HELP_DIALOG = """    <dialog class="search-help-dialog" data-search-help-dialog aria-labelledby="search-help-title">
      <h2 id="search-help-title">Filter guide</h2>
      <p>For numeric columns:</p>
      <ul>
        <li><code>1</code> matches exactly 1</li>
        <li><code>&gt;1</code> or <code>1+</code> matches values greater than 1</li>
        <li><code>0+</code> matches positive values; <code>0-</code> matches negative values</li>
        <li><code>0-3</code> matches values from 0 through 3, inclusive</li>
      </ul>
      <p>Comparisons such as <code>&gt;=1</code>, <code>&lt;1</code>, and <code>&lt;=1</code> are also supported. Text searches match partial values, ignoring case; <code>=AAPL</code> matches the whole value.</p>
      <form method="dialog"><button type="submit" class="button">Close</button></form>
    </dialog>
"""


def tabulator_page_shell(title: str, row_count: int, updated: str) -> str:
    """Markup of a Tabulator scan page, from the doctype to the table."""
    safe_title = html.escape(str(title), quote=True)
    symbols = f"{row_count:,} symbol{'' if row_count == 1 else 's'}"
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>{safe_title}</title>
  <link rel="stylesheet" href="https://unpkg.com/tabulator-tables@6.3.1/dist/css/tabulator.min.css" integrity="sha384-p6hY5g6BjbrEVoCLwj4gZMkotMaHdQrPkd4S0vRpErDxL9/kvjyaUIq/S9RAPQfL" crossorigin="anonymous">
  <meta name="color-scheme" content="light dark">
  <script src="../../assets/site.js"></script>
  <link rel="stylesheet" href="../../css/scan-page.css">
  <link rel="stylesheet" href="../../assets/site.css">
  <link rel="icon" type="image/x-icon" href="../../favicon/favicon.ico">
</head>
<body>
  <header class="masthead">
    <div class="masthead-inner">
      <a class="brand" href="../../index.html">{BRAND_MARK_SVG} <span class="brand-name">Apex Investor System</span></a>
      <nav class="site-nav" aria-label="Site">
        <a href="../../screener.html">Screener</a>
        <a href="../../breadth.html">Breadth</a>
        <a href="../../lab/">Lab</a>
        <a href="../../status.html">Status</a>
      </nav>
      <div class="masthead-end">
        <button type="button" class="nav-button search-help-button" data-search-help-open>Filter guide</button>
        <div data-site-controls></div>
        <a class="subscribe-link" href="https://apex-investor-system.kit.com/3f49b45822">Subscribe</a>
      </div>
    </div>
  </header>
  <main class="scan-page">
    <div class="page-head">
      <h1>{safe_title}</h1>
      <p class="page-meta"><span>{symbols}</span><span>Last updated: {html.escape(updated)} [UK]</span></p>
    </div>
{SEARCH_HELP_DIALOG}    <div id="dataTableTabulator"></div>
  </main>
"""


def _spdr_sector_scan_suffix(csv_file_path: str):
  return {
    "SPDR_ETFS-sum-cloud-tkx-merged.csv": "sum-cloud-tkx-merged",
    "SPDR_ETFS-tk-cross-merged.csv": "tk-cross-merged",
    "SPDR_ETFs-chikou-merged.csv": "chikou-merged",
  }.get(Path(csv_file_path).name)


def _move_close_after_name(df: pd.DataFrame) -> pd.DataFrame:
    if "Name" not in df.columns or "Close" not in df.columns:
        return df

    columns = list(df.columns)
    columns.remove("Close")
    columns.insert(columns.index("Name") + 1, "Close")
    return df[columns]


def _wrap_header_label(label: str, column_index: int, is_chikou: bool) -> str:
    """Header markup with a line break; the label text itself is escaped."""
    cleaned = str(label).strip()
    if is_chikou:
        cleaned = re.sub(r"\bChikou\b", "", cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(r"\s+", " ", cleaned).strip()
    cleaned = html.escape(cleaned, quote=True)
    if not cleaned:
        return f"{cleaned}<br>&nbsp;"
    if (is_chikou and column_index >= 1) or (
        (not is_chikou) and column_index >= 2
    ):
        parts = cleaned.split()
        if len(parts) >= 2 and parts[0].lower() not in {
            "symbol",
            "name",
            "close",
            "date",
        }:
            if parts[0].startswith(
                ("1H", "4H", "1D", "1W", "15D", "1M", "3M", "6M", "1Y")
            ):
                return f"{parts[0]}<br>{' '.join(parts[1:])}"
            if parts[0].lower() in {
                "cloud",
                "chikou",
                "tkx",
                "tk",
                "total",
                "score",
                "signal",
                "count",
                "state",
                "direction",
            }:
                return f"{parts[0]}<br>{' '.join(parts[1:])}"
            if parts[0].isdigit() and len(parts) > 1:
                return f"{parts[0]}<br>{' '.join(parts[1:])}"
    return f"{cleaned}<br>&nbsp;"


TK_CROSS_LABEL = "TK Cross"
SUM_CLOUD_TKX_SUFFIX = "sum-cloud-tkx-merged"
TK_CROSS_SUFFIX = "tk-cross-merged"


def _is_tk_cross_column(column) -> bool:
    return "TKx" in str(column)


def _is_combined_total_column(column) -> bool:
    return str(column).startswith("Total ")


def chikou_detail_columns(columns) -> list[str]:
    """Chikou columns the pages leave out. The signed count already says both:
    above zero is bullish, below zero bearish. The CSVs keep them."""
    return [
        column
        for column in columns
        if str(column).endswith(("Chikou Direction", "Chikou State"))
    ]


def tk_cross_csv_path(sum_csv_path: str) -> str:
    """Return the TK Cross CSV path that sits next to a sum-cloud-tkx CSV."""
    path = Path(sum_csv_path)
    if SUM_CLOUD_TKX_SUFFIX in path.name:
        name = path.name.replace(SUM_CLOUD_TKX_SUFFIX, TK_CROSS_SUFFIX)
    else:
        name = f"{path.stem}-{TK_CROSS_SUFFIX}{path.suffix}"
    return str(path.with_name(name))


def tk_cross_title(cloud_title: str) -> str:
    title = str(cloud_title).strip()
    if title.endswith("Cloud Scan"):
        return title[: -len("Cloud Scan")] + f"{TK_CROSS_LABEL} Scan"
    return f"{title} {TK_CROSS_LABEL} Scan"


def generate_cloud_and_tk_cross_pages(sum_csv_path: str, cloud_title: str):
    """Write the Cloud Scan pages (without TKx columns) and a separate
    TK Cross Scan CSV and pages from a combined sum-cloud-tkx CSV."""
    if Util.file_exists(sum_csv_path) is False:
        return

    df = pd.read_csv(sum_csv_path)

    cloud_hidden = [
        column
        for column in df.columns
        if _is_tk_cross_column(column) or _is_combined_total_column(column)
    ]
    TableGenerator(sum_csv_path).save_page(
        cloud_title, hidden_columns=cloud_hidden
    )

    tk_columns = [column for column in df.columns if _is_tk_cross_column(column)]
    if not tk_columns:
        return
    id_columns = [
        column for column in ("Symbol", "Name", "Close") if column in df.columns
    ]
    df_tk = df[id_columns + tk_columns].rename(
        columns={
            column: column.replace("TKx", TK_CROSS_LABEL)
            for column in tk_columns
        }
    )
    tk_sum_column = f"{TK_CROSS_LABEL} Score Sum"
    if tk_sum_column in df_tk.columns:
        df_tk = df_tk.sort_values(by=tk_sum_column, ascending=False)

    tk_csv_path = tk_cross_csv_path(sum_csv_path)
    df_tk.to_csv(tk_csv_path, index=False)
    TableGenerator(tk_csv_path).save_page(tk_cross_title(cloud_title))
    logger.info("TK Cross scan saved at %s", tk_csv_path)


class TableGenerator:
    def __init__(self, csv_file_path):
        self.csv_file_path = csv_file_path

    def generate_tabulator_html_table(
        self, str_title: str = "Cloud Scan", hidden_columns=None
    ) -> str:
        """Generate a sortable, filterable Tabulator page for the CSV data."""
        logger.info("------------- Generating Tabulator table -------------")
        if Util.file_exists(self.csv_file_path) is False:
            return

        df = pd.read_csv(self.csv_file_path)
        if hidden_columns:
            df = df.drop(columns=hidden_columns, errors="ignore")
        df = _move_close_after_name(df)

        columns = []
        is_chikou_page = any("Chikou" in str(column) for column in df.columns)
        for index, column in enumerate(df.columns):
            title = _wrap_header_label(column, index, is_chikou_page)
            definition = {
                "title": title,
                "field": str(column),
            }
            if pd.api.types.is_numeric_dtype(df[column]):
                definition["sorter"] = "number"
            columns.append(definition)

        data_json = df.to_json(orient="records", date_format="iso")
        data_json = data_json.replace("<", "\\u003c")
        columns_json = json.dumps(columns).replace("</", "<\\/")
        spdr_sector_scan = {
            "sum-cloud-tkx-merged": "cloud",
            "tk-cross-merged": "tk-cross",
            "chikou-merged": "chikou",
        }.get(_spdr_sector_scan_suffix(self.csv_file_path))
        london_tz_finish = timezone("Europe/London")
        time_finish = datetime.now(london_tz_finish)
        time_finish_formatted = time_finish.strftime("%Y-%m-%d %H:%M:%S")

        page_shell = tabulator_page_shell(
            str_title, len(df), time_finish_formatted
        )
        return page_shell + f"""  <script src="../../assets/watchlist.js"></script>
  <script src="https://unpkg.com/tabulator-tables@6.3.1/dist/js/tabulator.min.js" integrity="sha384-SKSq3cuuVWdfrjtLz9wNlqE0bMc903yMS5zGnFtwvfddplgxa1hywtiLyw1CbSHO" crossorigin="anonymous"></script>
  <script src="../../assets/scan-table.js"></script>
  <script>
    ScanTable.page({{
      data: {data_json},
      columns: {columns_json},
      sectorScan: {json.dumps(spdr_sector_scan)},
      sectorSymbols: {json.dumps(sorted(SPDR_SECTOR_SYMBOLS) if spdr_sector_scan else [])}
    }});
  </script>
</body>
</html>
"""

    def save_page(self, title: str, hidden_columns=None) -> None:
        """Write the scan page for the CSV: to scans/<market>/ for a site
        page, otherwise next to the CSV."""
        page = self.generate_tabulator_html_table(
            title, hidden_columns=hidden_columns
        )
        if page is None:
            return

        target = scan_page_path(self.csv_file_path) or Path(
            f"{self.csv_file_path}.tabulator.html"
        )
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(page, encoding="utf-8")
        logger.info("Scan page saved at %s", target)
        record_page_update(self.csv_file_path)
