import html
import json
import logging
import math
import re
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd
from pytz import timezone

# from IPython.display import HTML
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
      <p>Comparisons such as <code>&gt;=1</code>, <code>&lt;1</code>, and <code>&lt;=1</code> are also supported. Text searches match partial values, ignoring case.</p>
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


def _spdr_sector_page_href(symbol, suffix: str, tabulator: bool = False):
  symbol = str(symbol).strip()
  if symbol not in SPDR_SECTOR_SYMBOLS:
    return None

  page_extension = ".tabulator.html" if tabulator else ".html"
  return f"SPDR_ETF-{symbol}-{suffix}.csv{page_extension}"


def _spdr_sector_symbol_html(symbol, suffix: str) -> str:
  symbol_text = html.escape(str(symbol))
  href = _spdr_sector_page_href(symbol, suffix)
  if href is None:
    return symbol_text
  return f'<a href="{html.escape(href, quote=True)}">{symbol_text}</a>'


def _escape_text_cells(df: pd.DataFrame, skip=()) -> pd.DataFrame:
    """HTML-escape text cells, so CSV text can never become page markup."""
    df = df.copy()
    for column in df.columns:
        if column in skip or pd.api.types.is_numeric_dtype(df[column]):
            continue
        df[column] = df[column].map(
            lambda value: html.escape(value, quote=True)
            if isinstance(value, str)
            else value
        )
    return df


def _move_close_after_name(df: pd.DataFrame) -> pd.DataFrame:
    if "Name" not in df.columns or "Close" not in df.columns:
        return df

    columns = list(df.columns)
    columns.remove("Close")
    columns.insert(columns.index("Name") + 1, "Close")
    return df[columns]


def _format_close_value(value):
    """Prices of 100 or more to 2 decimals, smaller ones to 5 significant
    figures, so FX pips and sub-cent crypto prices stay visible."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return value

    if not math.isfinite(number) or number == round(number, 2):
        return value
    if abs(number) >= 100:
        return f"{number:.2f}"
    return np.format_float_positional(
        number, precision=5, unique=False, fractional=False, trim="-"
    )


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
    cloud_generator = TableGenerator(sum_csv_path)
    cloud_html = cloud_generator.generate_html_table(
        cloud_title, hidden_columns=cloud_hidden
    )
    cloud_generator.save_html_table(cloud_html, sum_csv_path + ".html")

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
    tk_generator = TableGenerator(tk_csv_path)
    tk_html = tk_generator.generate_html_table(tk_cross_title(cloud_title))
    tk_generator.save_html_table(tk_html, tk_csv_path + ".html")
    logger.info("TK Cross scan saved at %s", tk_csv_path)


class TableGenerator:
    def __init__(self, csv_file_path):
        self.csv_file_path = csv_file_path
        self._hidden_columns = None
        self._title = "Cloud Scan"

    def generate_html_table(
        self, str_title: str = "Cloud Scan", hidden_columns=None
    ) -> str:
        logger.info("------------- Generating Html table -------------")
        if Util.file_exists(self.csv_file_path) is False:
            return

        df = pd.read_csv(self.csv_file_path)
        self._hidden_columns = hidden_columns
        self._title = str_title
        if hidden_columns:
            df = df.drop(columns=hidden_columns, errors="ignore")
        spdr_sector_suffix = _spdr_sector_scan_suffix(self.csv_file_path)
        linked_symbols = bool(spdr_sector_suffix and "Symbol" in df.columns)
        df = _escape_text_cells(df, skip=("Symbol",) if linked_symbols else ())
        if linked_symbols:
          df["Symbol"] = df["Symbol"].map(
            lambda symbol: _spdr_sector_symbol_html(
              symbol, spdr_sector_suffix
            )
          )
        df = _move_close_after_name(df)

        is_chikou_page = any("Chikou" in str(column) for column in df.columns)
        close_column_index = (
            df.columns.get_loc("Close") if "Close" in df.columns else None
        )
        df = df.copy()
        df.columns = [
            _wrap_header_label(column, idx, is_chikou_page)
            for idx, column in enumerate(df.columns)
        ]
        if close_column_index is not None:
            close_column_label = df.columns[close_column_index]
            df[close_column_label] = df[close_column_label].map(
                _format_close_value
            )

        logger.debug("HTML title: %s", str_title)
        html_table_head = f"""
      <!DOCTYPE html>
      <html lang="en">
      <head>
          <meta charset="UTF-8">
          <meta name="viewport" content="width=device-width, initial-scale=1.0">
          <link rel="stylesheet" href="../../css/html_creator.css">
          <title>{str_title}</title>
          <link rel="stylesheet" href="https://cdnjs.cloudflare.com/ajax/libs/twitter-bootstrap/5.3.0/css/bootstrap.min.css" integrity="sha384-9ndCyUaIbzAi2FUVXJi0CjmCapSmO7SnpJef0486qhLnuZ2cdeRhO02iuK6FUUVM" crossorigin="anonymous">
          <link rel="stylesheet" href="https://cdn.datatables.net/1.13.7/css/dataTables.bootstrap5.min.css" integrity="sha384-ok3J6xA9oQqai5C9ytYveFsBeKgoGk4T+NExsr6hoIKjZdv9SJcmx2mafwUWRNf9" crossorigin="anonymous">
          <link rel="icon" type="image/x-icon" href="../../favicon/favicon.ico">
          <script src="https://code.jquery.com/jquery-3.7.0.js" integrity="sha384-ogycHROOTGA//2Q8YUfjz1Sr7xMOJTUmY2ucsPVuXAg4CtpgQJQzGZsX768KqetU" crossorigin="anonymous"></script>
          <script src="https://cdn.datatables.net/1.13.7/js/jquery.dataTables.min.js" integrity="sha384-cjmdOgDzOE22dUheI5E6Gzd3upfmReW8N1y/4jwKQE50KYcvFKZJA9JxWgQOzqwQ" crossorigin="anonymous"></script>
          <script src="https://cdn.datatables.net/1.13.7/js/dataTables.bootstrap5.min.js" integrity="sha384-PgPBH0hy6DTJwu7pTf6bkRqPlf/+pjUBExpr/eIfzszlGYFlF9Wi9VTAJODPhgCO" crossorigin="anonymous"></script>
      </head>
      <body>
        <nav class="scan-navigation" aria-label="Page navigation">
          <a href="../../index.html">Home</a>
          <button type="button" class="search-help-button" data-search-help-open>Filter guide</button>
        </nav>
        <h1>{str_title}</h1>
        <dialog class="search-help-dialog" data-search-help-dialog aria-labelledby="search-help-title">
          <h2 id="search-help-title">Filter guide</h2>
          <p>For numeric columns:</p>
          <ul>
            <li><code>1</code> matches exactly 1</li>
            <li><code>&gt;1</code> or <code>1+</code> matches values greater than 1</li>
            <li><code>0+</code> matches positive values; <code>0-</code> matches negative values</li>
            <li><code>0-3</code> matches values from 0 through 3, inclusive</li>
          </ul>
          <p>Comparisons such as <code>&gt;=1</code>, <code>&lt;1</code>, and <code>&lt;=1</code> are also supported. Text searches match partial values, ignoring case.</p>
          <form method="dialog"><button type="submit">Close</button></form>
        </dialog>
      """
        html_table = html_table_head
        html_table += df.to_html(index=False, escape=False)
        html_table = html_table.replace(
            "<table",
            '<table class="table table-striped table-bordered" id="dataTable_1"',
        )
        html_table += """
        <script>
        const classifyCell = (cell, isStateColumn, isCloseColumn) => {
          cell.classList.remove('highlight-positive', 'highlight-negative', 'highlight-neutral');
          const text = cell.textContent.trim();
          const normalized = text.toLowerCase();

          if (isCloseColumn) return;

          if (isStateColumn) {
            if (normalized.startsWith('above')) {
              cell.classList.add('highlight-positive');
            } else if (normalized.startsWith('below')) {
              cell.classList.add('highlight-negative');
            }
            return;
          }

          const numericText = text.replace(/,/g, '');
          if (/^[+-]?(?:\\d+(?:\\.\\d*)?|\\.\\d+)$/.test(numericText)) {
            const value = Number(numericText);
            if (value > 0) {
              cell.classList.add('highlight-positive');
            } else if (value < 0) {
              cell.classList.add('highlight-negative');
            } else {
              cell.classList.add('highlight-neutral');
            }
          }
        };

        $(document).ready(function() {
          const searchHelpDialog = document.querySelector('[data-search-help-dialog]');
          document.querySelector('[data-search-help-open]').addEventListener('click', () => searchHelpDialog.showModal());
          searchHelpDialog.addEventListener('click', (event) => {
            if (event.target !== searchHelpDialog) return;
            const bounds = searchHelpDialog.getBoundingClientRect();
            if (
              event.clientX < bounds.left || event.clientX > bounds.right ||
              event.clientY < bounds.top || event.clientY > bounds.bottom
            ) {
              searchHelpDialog.close();
            }
          });

          const table = $('#dataTable_1').DataTable({
            order: [[$('#dataTable_1 thead th').length - 1, 'desc']],
            drawCallback: function() {
              const stateColumnIndexes = $('#dataTable_1 thead th')
                .toArray()
                .map((th, index) => th.textContent.toLowerCase().includes('state') ? index : null)
                .filter(index => index !== null);
              const closeColumnIndexes = $('#dataTable_1 thead th')
                .toArray()
                .map((th, index) => th.textContent.toLowerCase().includes('close') ? index : null)
                .filter(index => index !== null);

              $('#dataTable_1 tbody tr').each(function() {
                $(this).find('td').each(function(index) {
                  classifyCell(
                    this,
                    stateColumnIndexes.includes(index),
                    closeColumnIndexes.includes(index)
                  );
                });
              });
            },
            initComplete: function() {
              this.api().draw(false);
            }
          });
        });
        </script>
        </table>
        """

        london_tz_finish = timezone("Europe/London")
        time_finish = datetime.now(london_tz_finish)
        time_finish_formatted = time_finish.strftime("%Y-%m-%d %H:%M:%S")
        logger.info("Last updated: %s", time_finish_formatted)

        html_table += f"""
        <footer>
          <p>Last updated: {time_finish_formatted} [UK]<br></p>
        </footer>
        </body>
        </html>
        """
        logger.info("HTML Last updated: .")
        return html_table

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
                "headerFilter": "input",
            }
            if pd.api.types.is_numeric_dtype(df[column]):
                definition["sorter"] = "number"
                definition["hozAlign"] = "right"
            columns.append(definition)

        data_json = df.to_json(orient="records", date_format="iso")
        data_json = data_json.replace("<", "\\u003c")
        columns_json = json.dumps(columns).replace("</", "<\\/")
        spdr_sector_scan = {
            "sum-cloud-tkx-merged": "cloud",
            "tk-cross-merged": "tk-cross",
            "chikou-merged": "chikou",
        }.get(_spdr_sector_scan_suffix(self.csv_file_path))
        spdr_sector_symbols_json = json.dumps(sorted(SPDR_SECTOR_SYMBOLS))
        london_tz_finish = timezone("Europe/London")
        time_finish = datetime.now(london_tz_finish)
        time_finish_formatted = time_finish.strftime("%Y-%m-%d %H:%M:%S")

        page_shell = tabulator_page_shell(
            str_title, len(df), time_finish_formatted
        )
        return page_shell + f"""  <script src="../../assets/watchlist.js"></script>
  <script src="https://unpkg.com/tabulator-tables@6.3.1/dist/js/tabulator.min.js" integrity="sha384-SKSq3cuuVWdfrjtLz9wNlqE0bMc903yMS5zGnFtwvfddplgxa1hywtiLyw1CbSHO" crossorigin="anonymous"></script>
  <script>
    const tableData = {data_json};
    const tableColumns = {columns_json};
    const spdrSectorPageScan = {json.dumps(spdr_sector_scan)};
    const spdrSectorSymbols = new Set({spdr_sector_symbols_json});
    const searchHelpDialog = document.querySelector('[data-search-help-dialog]');
    document.querySelector('[data-search-help-open]').addEventListener('click', () => searchHelpDialog.showModal());
    searchHelpDialog.addEventListener('click', (event) => {{
      if (event.target !== searchHelpDialog) return;
      const bounds = searchHelpDialog.getBoundingClientRect();
      if (
        event.clientX < bounds.left || event.clientX > bounds.right ||
        event.clientY < bounds.top || event.clientY > bounds.bottom
      ) {{
        searchHelpDialog.close();
      }}
    }});
    const textHeaderFilter = (headerValue, rowValue) =>
      String(rowValue ?? "").toLowerCase().includes(String(headerValue ?? "").trim().toLowerCase());
    const numericHeaderFilter = (headerValue, rowValue) => {{
      const query = String(headerValue ?? "").trim();
      const value = Number(String(rowValue ?? "").replace(/,/g, ""));
      if (!query) return true;
      if (!Number.isFinite(value)) return false;

      const rangeMatch = query.match(/^([+-]?(?:[0-9]+(?:[.][0-9]*)?|[.][0-9]+)) *- *([+-]?(?:[0-9]+(?:[.][0-9]*)?|[.][0-9]+))$/);
      if (rangeMatch) {{
        const lowerBound = Number(rangeMatch[1].replace(/,/g, ""));
        const upperBound = Number(rangeMatch[2].replace(/,/g, ""));
        return Number.isFinite(lowerBound) && Number.isFinite(upperBound)
          && value >= lowerBound && value <= upperBound;
      }}

      const match = query.match(/^(>=|<=|>|<|=)? *([+-]?(?:[0-9]+(?:[.][0-9]*)?|[.][0-9]+)) *([+-]?)$/);
      if (!match) return false;

      const [, operator, thresholdText, suffix] = match;
      const threshold = Number(thresholdText.replace(/,/g, ""));
      if (!Number.isFinite(threshold)) return false;
      if (suffix) {{
        if (operator) return false;
        return suffix === "+" ? value > threshold : value < threshold;
      }}

      switch (operator || "=") {{
        case ">": return value > threshold;
        case ">=": return value >= threshold;
        case "<": return value < threshold;
        case "<=": return value <= threshold;
        default: return value === threshold;
      }}
    }};
    tableColumns.forEach(column => {{
      column.headerFilterFunc = column.sorter === "number"
        ? numericHeaderFilter
        : textHeaderFilter;
    }});
    const closeColumn = tableColumns.find(column => column.field === "Close");
    if (closeColumn) {{
      closeColumn.formatter = cell => {{
        const value = cell.getValue();
        if (typeof value !== "number" || !Number.isFinite(value)) return document.createTextNode(value ?? "");
        if (Number(value.toFixed(2)) === value) return value;
        if (Math.abs(value) >= 100) return value.toFixed(2);
        return Number(value.toPrecision(5));
      }};
    }}
    const symbolColumn = tableColumns.find(column => column.field === "Symbol");
    if (symbolColumn && spdrSectorPageScan) {{
      symbolColumn.formatter = cell => {{
        const symbol = String(cell.getValue() ?? "").trim();
        if (!spdrSectorSymbols.has(symbol)) return document.createTextNode(String(cell.getValue() ?? ""));
        const link = document.createElement("a");
        link.href = `../${{symbol.toLowerCase()}}/${{spdrSectorPageScan}}${{location.protocol === "file:" || ["localhost", "127.0.0.1"].includes(location.hostname) ? ".html" : ""}}`;
        link.textContent = symbol;
        return link;
      }};
    }}
    // Star column: add or remove the row's symbol from the watchlist.
    if (window.Watchlist) tableColumns.unshift(Watchlist.starColumn());
    const tabulatorTable = new Tabulator("#dataTableTabulator", {{
      data: tableData,
      columns: tableColumns,
      layout: "fitDataTable",
      responsiveLayout: false,
      pagination: true,
      paginationSize: 50,
      paginationSizeSelector: [25, 50, 100, true],
      initialSort: [{{column: tableColumns[tableColumns.length - 1].field, dir: "desc"}}],
      placeholder: "No matching rows"
    }});

    const applyNumericHighlights = () => {{
      const rows = tabulatorTable.getRows();
      rows.forEach(row => {{
        row.getCells().forEach(cell => {{
          const rawValue = String(cell.getValue() ?? '').trim();
          const element = cell.getElement();
          element.classList.remove('highlight-positive', 'highlight-negative', 'highlight-neutral');

          const normalized = rawValue.toLowerCase();
          const field = String(cell.getColumn().getField() ?? '').toLowerCase();
          if (field.includes('close')) return;
          if (field.includes('state')) {{
            if (normalized.startsWith('above')) element.classList.add('highlight-positive');
            else if (normalized.startsWith('below')) element.classList.add('highlight-negative');
            return;
          }}

          const numericText = rawValue.replace(/,/g, '');
          if (/^[+-]?(?:\\d+(?:\\.\\d*)?|\\.\\d+)$/.test(numericText)) {{
            const value = Number(numericText);
            if (value > 0) element.classList.add('highlight-positive');
            else if (value < 0) element.classList.add('highlight-negative');
            else element.classList.add('highlight-neutral');
          }}
        }});
      }});
    }};

    tabulatorTable.on("renderComplete", applyNumericHighlights);
    tabulatorTable.on("dataLoaded", applyNumericHighlights);
  tabulatorTable.on("pageLoaded", applyNumericHighlights);
  </script>
</body>
</html>
"""

    def save_html_table(self, html_table: str, filename: str):
        if html_table is None:
            return

        with open(filename, "w", encoding="utf-8") as f:
            f.write(html_table)
        logger.info("HTML data table saved at %s", filename)

        title_match = re.search(r"<title>(.*?)</title>", html_table, re.S)
        if title_match:
            self._title = html.unescape(title_match.group(1).strip())

        tabulator_html = self.generate_tabulator_html_table(
            self._title, hidden_columns=self._hidden_columns
        )
        if tabulator_html is not None:
            tabulator_filename = scan_page_path(self.csv_file_path) or (
                filename.removesuffix(".html") + ".tabulator.html"
            )
            Path(tabulator_filename).parent.mkdir(parents=True, exist_ok=True)
            with open(tabulator_filename, "w", encoding="utf-8") as f:
                f.write(tabulator_html)
            logger.info("Tabulator data table saved at %s", tabulator_filename)
            record_page_update(self.csv_file_path)

    def display_html_table_jupyter(
        self, filename: str = "/content/Cloud-Signal-Python/table.html"
    ):
        if Util.file_exists(filename) is False:
            return

        with open(filename, encoding="utf-8") as f:
            _ = f.read()


if __name__ == "__main__":
    table_generator = TableGenerator(
        "output/sum/Oanda-sum-cloud-tkx-merged.csv"
    )
    html_table = table_generator.generate_html_table()
    table_generator.save_html_table(html_table, "table.html")
    table_generator.display_html_table_jupyter("table.html")
