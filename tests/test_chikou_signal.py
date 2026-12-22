from pathlib import Path

import pandas as pd

from cloud_signal.mvc.core.DataChikouSignalAggregatorMVC import Control as AggregatorControl
from cloud_signal.mvc.core.DataChikouSignalAggregatorMVC import Model as AggregatorModel
from cloud_signal.mvc.core.DataChikouSignalAggregatorMVC import View as AggregatorView
from cloud_signal.mvc.core.DataChikouSignalMultiTimeframeMerger import Control as MergerControl
from cloud_signal.mvc.core.DataChikouSignalMultiTimeframeMerger import Model as MergerModel
from cloud_signal.mvc.core.DataChikouSignalMultiTimeframeMerger import View as MergerView
from cloud_signal.mvc.core.DataChikouSignalMVC import DataChikouSignal
from cloud_signal.mvc.html_creator import TableGenerator


def test_chikou_uses_historical_high_low_and_neutral_freezes_state():
    model = DataChikouSignal("TEST", "")
    close = pd.Series([10, 10, 10, 10, 10, 10, 10, 10])
    high = pd.Series([9, 11, 9, 9, 9, 9, 9, 9])
    low = pd.Series([1, 1, 1, 1, 1, 1, 1, 1])

    signals = model.getChikouSignal(close, high, low, kijun_period=2)
    counts, states = model.getChikouState(signals)

    assert signals == [0, 0, 1, 0, 1, 1, 1, 1]
    assert counts == [0, 0, 1, 2, 3, 4, 5, 6]
    assert states[3] == "above chikou"


def test_chikou_opposite_confirmation_resets_streak():
    model = DataChikouSignal("TEST", "")
    signals = pd.Series([0, 1, 0, 1, -1, 0, -1])

    counts, states = model.getChikouState(signals)

    assert counts == [0, 1, 2, 3, -1, -2, -3]
    assert states == [
        "neutral chikou",
        "above chikou",
        "above chikou",
        "above chikou",
        "below chikou",
        "below chikou",
        "below chikou",
    ]


def test_chikou_bearish_direction_has_negative_count():
    model = DataChikouSignal("TEST", "")

    counts, states = model.getChikouState(pd.Series([-1]))

    assert counts == [-1]
    assert states == ["below chikou"]


def test_chikou_detects_datetime_column_for_intraday_only_providers(
    tmp_path, monkeypatch
):
    # Kraken frames only carry "Datetime", even for daily bars.
    monkeypatch.setenv("CLOUD_SIGNAL_CACHE_DIR", str(tmp_path / "cache"))
    data = pd.DataFrame(
        {
            "Datetime": pd.date_range("2026-01-01", periods=30, freq="D"),
            "Close": range(30),
            "High": range(1, 31),
            "Low": range(-1, 29),
        }
    )

    result = DataChikouSignal("TEST", tmp_path).process_dataframe(data)

    assert result.index.name == "Datetime"
    assert result["Chikou Signal"].iloc[-1] == 1
    assert result["Chikou State"].iloc[-1] == "above chikou"


def test_chikou_aggregator_and_merger_write_csv_and_html(tmp_path):
    data_path = tmp_path / "data"
    output_path = tmp_path / "output"
    data_path.mkdir()
    asset_list = tmp_path / "assets.csv"
    asset_list.write_text("symbol,name\nTEST,Test Asset\n", encoding="utf-8")
    (data_path / "TEST_chikouCount.csv").write_text(
        "Date,Close,Chikou Signal,Chikou Signal Count,Chikou State\n"
        "2026-08-18,123.45,1,4,above chikou\n",
        encoding="utf-8",
    )

    AggregatorControl(
        AggregatorModel(
            str(data_path),
            str(asset_list),
            str(output_path),
            "Test-chikou-D",
            "1D",
        ),
        AggregatorView(),
    ).main()

    timeframe_csv = output_path / "Test-chikou-D.csv"
    assert timeframe_csv.exists()
    assert (output_path / "Test-chikou-D.csv.html").exists()
    tabulator_html = output_path / "Test-chikou-D.csv.tabulator.html"
    assert tabulator_html.exists()
    tabulator_source = tabulator_html.read_text(encoding="utf-8")
    assert "tabulator-tables@6.3.1" in tabulator_source
    assert '"headerFilter": "input"' in tabulator_source
    assert "responsiveLayout: false" in tabulator_source
    assert "textHeaderFilter" in tabulator_source
    assert (
        '.includes(String(headerValue ?? "").trim().toLowerCase())'
        in tabulator_source
    )
    assert "<title>Test Chikou Scan</title>" in tabulator_source
    assert '"title": "1D<br>Direction"' in tabulator_source
    assert '"title": "1D<br>Count"' in tabulator_source
    assert '"title": "1D<br>State"' in tabulator_source
    assert '"title": "1D<br>Chikou' not in tabulator_source
    assert '<a class="brand" href="../../index.html">' in tabulator_source
    assert '<a href="../../screener.html">Screener</a>' in tabulator_source
    assert "<div data-site-controls></div>" in tabulator_source
    assert "data-search-help-dialog" in tabulator_source
    assert "Filter guide</h2>" in tabulator_source
    assert "0+" in tabulator_source
    assert "0-" in tabulator_source
    assert list(pd.read_csv(timeframe_csv).columns) == [
        "Date",
        "Symbol",
        "Name",
        "Close",
        "1D Chikou Direction",
        "1D Chikou Count",
        "1D Chikou State",
    ]
    timeframe_data = pd.read_csv(timeframe_csv)
    assert timeframe_data.loc[0, "Close"] == 123.45

    merged_csv = output_path / "merged.csv"
    empty_timeframe = output_path / "empty.csv"
    empty_timeframe.write_text(
        "Date,Symbol,Name,Empty Chikou Direction,Empty Chikou Count,Empty Chikou State\n",
        encoding="utf-8",
    )
    MergerControl(
        MergerModel(
            [str(timeframe_csv), str(empty_timeframe)],
            str(merged_csv),
            [["1D Chikou Direction", "1D Chikou Count"]],
            ["Chikou Score Sum"],
        ),
        MergerView(),
    ).main()

    assert merged_csv.exists()
    assert (output_path / "merged.csv.html").exists()
    assert (output_path / "merged.csv.tabulator.html").exists()
    html = (output_path / "merged.csv.html").read_text(encoding="utf-8")
    assert "1D Chikou Direction" not in html
    assert "1D<br>Count" in html
    assert "1D<br>State" in html
    assert "Score<br>Sum" in html
    assert "<th>1D<br>Chikou" not in html
    assert '<a href="../../index.html">Home</a>' in html
    assert "data-search-help-dialog" in html
    assert "Filter guide</h2>" in html
    assert "0+" in html
    assert "0-" in html
    merged_data = pd.read_csv(merged_csv)
    assert merged_data.loc[0, "Close"] == 123.45


def test_chikou_score_sum_uses_count_not_direction_or_state(tmp_path):
    first_path = tmp_path / "first.csv"
    second_path = tmp_path / "second.csv"
    output_path = tmp_path / "merged.csv"
    first_columns = [
        "Symbol",
        "Name",
        "Close",
        "1H Chikou Direction",
        "1H Chikou Count",
        "1H Chikou State",
    ]
    second_columns = [
        "Symbol",
        "Name",
        "Close",
        "1D Chikou Direction",
        "1D Chikou Count",
        "1D Chikou State",
    ]
    pd.DataFrame(
        [["TEST", "Test Asset", 100, 1, 99, "below chikou"]],
        columns=first_columns,
    ).to_csv(first_path, index=False)
    pd.DataFrame(
        [["TEST", "Test Asset", 110, -1, 88, "above chikou"]],
        columns=second_columns,
    ).to_csv(second_path, index=False)

    MergerControl(
        MergerModel(
            [str(first_path), str(second_path)],
            str(output_path),
            [
                ["1H Chikou Direction", "1H Chikou Count"],
                ["1D Chikou Direction", "1D Chikou Count"],
            ],
            ["Chikou Score Sum"],
        ),
        MergerView(),
    ).main()

    result = pd.read_csv(output_path)
    assert result.loc[0, "Chikou Score Sum"] == 187
    # Like the Cloud and TK Cross tables, Close is the shortest timeframe's
    # (latest) close, so every page of a market shows the same price.
    assert result.loc[0, "Close"] == 100
    assert list(result.columns[:3]) == ["Symbol", "Name", "Close"]


def test_merges_keep_only_symbols_on_every_timeframe(tmp_path):
    from cloud_signal.mvc.core._timeframe_merger import merge_timeframe_tables

    hourly = pd.DataFrame({"Symbol": ["A", "B", "C"], "Name": ["a", "b", "c"], "Close": [1, 2, 3], "1H x": [1, 1, 1]})
    weekly = pd.DataFrame({"Symbol": ["A", "C"], "Name": ["a", "c (renamed)"], "Close": [9, 9], "1W x": [2, 2]})

    merged = merge_timeframe_tables([hourly, weekly], "Chikou")

    # B has no weekly bars; C's renamed Name does not break the join.
    assert merged.to_dict("records") == [
        {"Symbol": "A", "Name": "a", "Close": 1, "1H x": 1, "1W x": 2},
        {"Symbol": "C", "Name": "c", "Close": 3, "1H x": 1, "1W x": 2},
    ]


def test_scan_html_styles_wrap_headers_and_highlight_numeric_values(tmp_path):
    csv_path = tmp_path / "scan.csv"
    pd.DataFrame(
        [["TEST", "Test Asset", 2.5, 7.7049999237, -1.2, 0.0, 6]],
        columns=[
            "Symbol",
            "Name",
            "Cloud Score",
            "Close",
            "Chikou Delta",
            "Neutral",
            "Total Score Sum",
        ],
    ).to_csv(csv_path, index=False)

    html = TableGenerator(str(csv_path)).generate_html_table("Cloud Test")
    css_text = Path("css/html_creator.css").read_text(encoding="utf-8")

    assert "white-space: normal" in html or "white-space: normal" in css_text
    assert "font-size: 1rem" in html or "font-size: 1rem" in css_text
    assert "highlight-positive" in html
    assert "highlight-negative" in html
    assert "closeColumnIndexes" in html
    assert "event.target !== searchHelpDialog" in html
    assert "event.clientX < bounds.left" in html
    assert (
        "<code>0-3</code> matches values from 0 through 3, inclusive" in html
    )
    assert "<th>Total<br>Score Sum</th>" in html
    assert (
        html.index("<th>Name<br>&nbsp;</th>")
        < html.index("<th>Close<br>&nbsp;</th>")
        < html.index("<th>Cloud<br>Score</th>")
    )
    assert "<td>7.705</td>" in html
    assert "<td>7.705000</td>" not in html
    tabulator_html = TableGenerator(
        str(csv_path)
    ).generate_tabulator_html_table("Cloud Test")
    assert "if (field.includes('close')) return;" in tabulator_html
    assert '"title": "Total<br>Score Sum"' in tabulator_html
    assert "data-search-help-dialog" in tabulator_html
    assert "event.target !== searchHelpDialog" in tabulator_html
    assert "event.clientY > bounds.bottom" in tabulator_html
    assert (
        "<code>0-3</code> matches values from 0 through 3, inclusive"
        in tabulator_html
    )
    assert "const numericHeaderFilter" in tabulator_html
    assert "value >= lowerBound && value <= upperBound" in tabulator_html
    assert "closeColumn.formatter = cell =>" in tabulator_html
    assert (
        "if (Math.abs(value) >= 100) return value.toFixed(2);"
        in tabulator_html
    )
    assert '"Close":7.7049999237' in tabulator_html
    assert (
        tabulator_html.index('"field": "Name"')
        < tabulator_html.index('"field": "Close"')
        < tabulator_html.index('"field": "Cloud Score"')
    )
    assert "textHeaderFilter" in tabulator_html
    assert (
        '.includes(String(headerValue ?? "").trim().toLowerCase())'
        in tabulator_html
    )
    assert "value > threshold" in tabulator_html
    assert (
        'suffix === "+" ? value > threshold : value < threshold'
        in tabulator_html
    )
    assert 'case ">=": return value >= threshold;' in tabulator_html
    assert 'case "=":' not in tabulator_html
    assert 'column.sorter === "number"' in tabulator_html
    assert ".highlight-positive" in css_text
    assert ".highlight-negative" in css_text
    assert (
        "font-weight: 600" in css_text[css_text.index(".highlight-neutral"):]
    )


def test_spdr_sector_symbols_link_to_matching_cloud_and_chikou_scans(tmp_path):
    cloud_csv = tmp_path / "SPDR_ETFS-sum-cloud-tkx-merged.csv"
    pd.DataFrame(
        [["XLV", "Health Care", 10.0, 3], ["AAPL", "Apple", 20.0, 4]],
        columns=["Symbol", "Name", "Close", "Cloud Score Sum"],
    ).to_csv(cloud_csv, index=False)

    chikou_csv = tmp_path / "SPDR_ETFs-chikou-merged.csv"
    pd.DataFrame(
        [["XLV", "Health Care", 10.0, 2, "above chikou"]],
        columns=[
            "Symbol",
            "Name",
            "Close",
            "1H Chikou Count",
            "1H Chikou State",
        ],
    ).to_csv(chikou_csv, index=False)

    cloud_generator = TableGenerator(str(cloud_csv))
    cloud_html = cloud_generator.generate_html_table("SPDR ETFs Cloud Scan")
    cloud_tabulator_html = cloud_generator.generate_tabulator_html_table(
        "SPDR ETFs Cloud Scan"
    )
    chikou_generator = TableGenerator(str(chikou_csv))
    chikou_html = chikou_generator.generate_html_table("SPDR ETFs Chikou Scan")
    chikou_tabulator_html = chikou_generator.generate_tabulator_html_table(
        "SPDR ETFs Chikou Scan"
    )

    assert (
        '<a href="SPDR_ETF-XLV-sum-cloud-tkx-merged.csv.html">XLV</a>'
        in cloud_html
    )
    assert "AAPL</a>" not in cloud_html
    assert 'const spdrSectorPageScan = "cloud";' in cloud_tabulator_html
    assert "../${symbol.toLowerCase()}/${spdrSectorPageScan}${location.protocol" in cloud_tabulator_html

    assert (
        '<a href="SPDR_ETF-XLV-chikou-merged.csv.html">XLV</a>'
        in chikou_html
    )
    assert 'const spdrSectorPageScan = "chikou";' in chikou_tabulator_html
    assert "../${symbol.toLowerCase()}/${spdrSectorPageScan}${location.protocol" in chikou_tabulator_html


def test_cloud_scan_excludes_tkx_and_tk_cross_scan_gets_own_page(tmp_path):
    from cloud_signal.mvc.html_creator import (
        generate_cloud_and_tk_cross_pages,
    )

    sum_csv = tmp_path / "SPDR_ETFS-sum-cloud-tkx-merged.csv"
    pd.DataFrame(
        [
            ["XLV", "Health Care", 10.0, 3, 3, 1, 1, 4],
            ["AAPL", "Apple", 20.0, 4, 4, 9, 9, 13],
        ],
        columns=[
            "Symbol",
            "Name",
            "Close",
            "1D Cloud Score",
            "Cloud Score Sum",
            "1D TKx Score",
            "TKx Score Sum",
            "Total Score Sum",
        ],
    ).to_csv(sum_csv, index=False)

    generate_cloud_and_tk_cross_pages(str(sum_csv), "SPDR ETFs Cloud Scan")

    cloud_page = (tmp_path / "SPDR_ETFS-sum-cloud-tkx-merged.csv.tabulator.html").read_text(
        encoding="utf-8"
    )
    assert "TKx" not in cloud_page
    assert "Total Score Sum" not in cloud_page
    assert '"field": "Cloud Score Sum"' in cloud_page

    tk_csv = tmp_path / "SPDR_ETFS-tk-cross-merged.csv"
    df_tk = pd.read_csv(tk_csv)
    assert list(df_tk.columns) == [
        "Symbol",
        "Name",
        "Close",
        "1D TK Cross Score",
        "TK Cross Score Sum",
    ]
    assert df_tk["Symbol"].tolist() == ["AAPL", "XLV"]

    tk_page = (tmp_path / "SPDR_ETFS-tk-cross-merged.csv.tabulator.html").read_text(
        encoding="utf-8"
    )
    assert "<title>SPDR ETFs TK Cross Scan</title>" in tk_page
    assert 'const spdrSectorPageScan = "tk-cross";' in tk_page
    assert "Cloud Score" not in tk_page
    assert (tmp_path / "SPDR_ETFS-tk-cross-merged.csv.html").exists()


def _scan_csv(tmp_path, name="Test & Co <b>bold</b>"):
    csv_path = tmp_path / "scan.csv"
    pd.DataFrame(
        [["TEST", name, 7.5, 1, 2]],
        columns=["Symbol", "Name", "Close", "1D Cloud <i>Score</i>", "Total Score Sum"],
    ).to_csv(csv_path, index=False)
    return csv_path


def test_scan_pages_escape_csv_text_and_headers(tmp_path):
    csv_path = _scan_csv(tmp_path)
    generator = TableGenerator(str(csv_path))

    page = generator.generate_html_table("Cloud Test")
    tabulator_page = generator.generate_tabulator_html_table("Cloud Test")

    assert "<b>bold</b>" not in page
    assert "Test &amp; Co &lt;b&gt;bold&lt;/b&gt;" in page
    assert "<i>Score</i>" not in page
    assert "1D<br>Cloud &lt;i&gt;Score&lt;/i&gt;" in page
    # Tabulator titles are HTML: the label is escaped, the line break kept.
    assert '"1D<br>Cloud &lt;i&gt;Score&lt;/i&gt;"' in tabulator_page
    assert "</i>" not in tabulator_page


def test_scan_pages_pin_every_cdn_file_with_integrity(tmp_path):
    import re

    generator = TableGenerator(str(_scan_csv(tmp_path, "Plain")))
    for page in (
        generator.generate_html_table("Cloud Test"),
        generator.generate_tabulator_html_table("Cloud Test"),
    ):
        tags = re.findall(
            r"<(?:script|link)[^>]*(?:src|href)=\"https://[^\"]+\"[^>]*>", page
        )
        assert tags
        for tag in tags:
            assert 'integrity="sha384-' in tag, tag
            assert 'crossorigin="anonymous"' in tag, tag


def test_datatables_page_does_not_rewrite_headers_in_the_browser(tmp_path):
    page = TableGenerator(str(_scan_csv(tmp_path, "Plain"))).generate_html_table(
        "Cloud Test"
    )

    # Headers are wrapped once, server-side; re-wrapping their text in the
    # browser lost the line break ("1HTK / Cross Score") and parsed it as HTML.
    assert "wrapHeaderLabel" not in page
    assert ".html(" not in page
