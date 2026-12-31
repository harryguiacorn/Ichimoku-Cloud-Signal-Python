"""Chart data: Ichimoku lines from the shared bars, by timeframe and shard."""

import json
from datetime import UTC, datetime

import numpy as np
import pandas as pd
import pytest

from cloud_signal import pipeline
from cloud_signal.feeds import chart_pages
from cloud_signal.mvc.core.DataPandasMVC import calculate_ichimoku


def _spec(name, prefix, timeframes=("1h", "d"), provider="yahoo"):
    return pipeline._build_spec({
        "name": name, "provider": provider, "asset_list": "a.csv", "data_dir": "d",
        "file_prefix": prefix, "cloud_title": "t", "chikou_title": "t", "timeframes": list(timeframes),
    })


def _bars(symbol, count, start="2026-01-01", freq="D", base=100.0, closed_last=True):
    starts = pd.date_range(start, periods=count, freq=freq, tz="UTC")
    rng = np.random.default_rng(len(symbol) + count)
    close = base + np.cumsum(rng.normal(0, 1, count))
    frame = pd.DataFrame({
        "Symbol": symbol, "Datetime": starts,
        "Open": close - 0.3, "High": close + 1, "Low": close - 1, "Close": close,
        "Adj Close": close, "Volume": 1000.0, "Bar End": starts + pd.Timedelta(days=1 if freq == "D" else 0, hours=1 if freq == "h" else 0),
        "Closed": True,
    })
    if not closed_last:
        frame.loc[frame.index[-1], "Closed"] = False
    return frame


def _write(root, interval, prefix, *frames):
    path = root / interval / f"{prefix}.parquet"
    path.parent.mkdir(parents=True, exist_ok=True)
    pd.concat(frames, ignore_index=True).to_parquet(path, index=False)


NOW = datetime(2026, 12, 28, tzinfo=UTC)


def test_shards_by_timeframe_and_first_two_characters(tmp_path):
    _write(tmp_path, "1d", "SPX", _bars("AAPL", 300), _bars("AMZN", 300), _bars("BRK-B", 300))
    _write(tmp_path, "1h", "SPX", _bars("AAPL", 300, freq="h"))
    documents = chart_pages.build(tmp_path, [_spec("SP", "SPX")], NOW)
    assert sorted(documents) == ["1d/aa", "1d/am", "1d/br", "1h/aa"]
    assert documents["1d/aa"]["generated_at"] == "2026-12-28T00:00:00+00:00"
    assert list(documents["1d/br"]["symbols"]) == ["BRK-B"]


def test_lines_match_the_scans_ichimoku_on_closed_bars(tmp_path):
    bars = _bars("MSFT", 400, closed_last=False)
    _write(tmp_path, "1d", "SPX", bars)
    chart = chart_pages.build(tmp_path, [_spec("SP", "SPX")], NOW)["1d/ms"]["symbols"]["MSFT"]
    closed = bars[bars["Closed"]].set_index("Datetime")[["Open", "High", "Low", "Close"]]
    full = calculate_ichimoku(closed.copy()).tail(chart_pages.BARS)
    assert len(chart["t"]) == chart_pages.BARS
    assert chart["t"][-1] == int(closed.index[-1].timestamp())  # the forming bar is left out
    for key, column in {"o": "Open", "h": "High", "l": "Low", "c": "Close", "n": "tenkan_sen", "k": "kijun_sen",
                        "a": "senkou_span_a", "b": "senkou_span_b"}.items():
        assert chart[key] == pytest.approx(full[column].to_list(), rel=1e-5), key
    # The cloud ahead: what tapy will put under the next 26 bars.
    assert len(chart["fa"]) == len(chart["fb"]) == chart_pages.AHEAD
    longer = pd.concat([closed, closed.tail(chart_pages.AHEAD).assign(Close=0)])
    longer.index = pd.date_range(closed.index[0], periods=len(longer), freq="D")
    shifted = calculate_ichimoku(longer.copy())
    assert chart["fa"] == pytest.approx(shifted["senkou_span_a"].tail(chart_pages.AHEAD).to_list(), rel=1e-5)
    assert chart["fb"] == pytest.approx(shifted["senkou_span_b"].tail(chart_pages.AHEAD).to_list(), rel=1e-5)


def test_signal_changes_match_the_scans_on_their_whole_history(tmp_path):
    bars = _bars("MSFT", 600)
    _write(tmp_path, "1d", "SPX", bars)
    chart = chart_pages.build(tmp_path, [_spec("SP", "SPX")], NOW)["1d/ms"]["symbols"]["MSFT"]
    # The scans work on every bar; the chart reads only the last few hundred.
    prices = bars.set_index("Datetime")[["Open", "High", "Low", "Close"]]
    whole = calculate_ichimoku(prices.copy())
    shown_from = len(whole) - chart_pages.BARS
    expected = [
        [position - shown_from, name, direction]
        for position, name, direction in chart_pages.changes(whole)
        if position >= shown_from
    ]
    assert chart["e"] == expected
    assert {name for _, name, _ in chart["e"]} == {"cloud", "tk", "chikou"}
    assert {direction for _, _, direction in chart["e"]} == {1, -1}
    assert all(0 <= index < chart_pages.BARS for index, _, _ in chart["e"])


def test_a_chikou_cross_below_is_a_change():
    # Closes 26 bars apart: above the old high, then below the old low.
    count = 60
    close = np.full(count, 100.0)
    close[40] = 120.0   # above the high of bar 14
    close[41:45] = 99.5  # level: within bar 15's range, the state holds
    close[45] = 80.0    # below the low of bar 19
    frame = pd.DataFrame({
        "High": close + 1, "Low": close - 1, "Close": close,
        "tenkan_sen": 1.0, "kijun_sen": 1.0, "senkou_span_a": np.nan, "senkou_span_b": np.nan,
    })
    assert [(p, d) for p, name, d in chart_pages.changes(frame) if name == "chikou"] == [(40, 1), (45, -1)]


def test_track_record_counts_moves_after_each_change_and_every_bar():
    count = chart_pages.WARMUP + 1 + 40
    close = np.linspace(100.0, 140.0, count)
    close[chart_pages.WARMUP + 22] = 50.0  # one bar that drops: first + 21
    frame = pd.DataFrame({"Close": close}, index=pd.date_range("2026-01-01", periods=count, freq="D", tz="UTC"))
    first = chart_pages.WARMUP + 1
    found = [
        (3, "tk", 1),                 # in the warm-up: not counted
        (first + 1, "tk", 1),         # rises over 5 and 10 bars, then...
        (first + 16, "tk", -1),       # ...the drop at first + 21 is 5 bars later
        (count - 3, "cloud", 1),      # too near the end for any horizon
    ]
    record = chart_pages.track_record(frame, found)
    assert record["h"] == [5, 10, 20]
    assert record["since"] == int(frame.index[first].timestamp())
    assert record["bars"] == 40
    bullish = record["s"]["tk_cross_bullish"]
    assert [cell[:2] for cell in bullish] == [[1, 1], [1, 1], [1, 0]]  # first + 21 is the drop
    bearish = record["s"]["tk_cross_bearish"]
    # Five bars on is the drop (went its way); ten bars on is higher (did not).
    assert [cell[:2] for cell in bearish] == [[1, 1], [1, 0], [1, 0]]
    assert bearish[0][2] < -40
    assert record["s"]["cloud_first_close_above"] == [[0, 0, 0.0]] * 3
    # Every bar from the first counted one, for as far as each horizon reaches.
    assert [cell[0] for cell in record["base"]] == [35, 30, 20]
    assert "tk_cross_bullish" in record["s"] and len(record["s"]) == 3


def test_track_record_counts_changes_the_other_two_agreed_with():
    count = chart_pages.WARMUP + 1 + 40
    close = np.linspace(100.0, 140.0, count)
    frame = pd.DataFrame({"Close": close}, index=pd.date_range("2026-01-01", periods=count, freq="D", tz="UTC"))
    first = chart_pages.WARMUP + 1
    held = {name: np.zeros(count, dtype="int64") for name in ("cloud", "tk", "chikou")}
    held["cloud"][first + 1] = 1
    held["chikou"][first + 1] = 1          # TK turns bullish with both agreeing
    held["cloud"][first + 2] = 1           # Chikou neutral: not agreeing
    held["tk"][first + 3] = -1
    held["chikou"][first + 3] = -1         # the cloud turns bearish with both agreeing
    found = [(first + 1, "tk", 1), (first + 2, "tk", 1), (first + 3, "cloud", -1)]
    record = chart_pages.track_record(frame, found, held)
    assert [cell[0] for cell in record["s"]["tk_cross_bullish"]] == [2, 2, 2]
    assert [cell[:2] for cell in record["s"]["tk_cross_bullish:agree"]] == [[1, 1]] * 3
    # Rising closes: a bearish change never went its way.
    assert [cell[:2] for cell in record["s"]["cloud_first_close_below:agree"]] == [[1, 0]] * 3
    assert "tk_cross_bullish:agree" not in chart_pages.track_record(frame, found)["s"], "only with the states"


def test_agreeing_states_match_the_lines_on_real_like_history(tmp_path):
    bars = _bars("AAPL", 900)
    lines = chart_pages.series(bars, 120)
    prices = bars.set_index("Datetime")[["Open", "High", "Low", "Close", "Adj Close"]]
    ichimoku = calculate_ichimoku(prices.copy())
    close, high, low = ichimoku["Close"], ichimoku["High"], ichimoku["Low"]
    a, b = ichimoku["senkou_span_a"], ichimoku["senkou_span_b"]
    cloud = np.select([(close > a) & (close > b), (close < a) & (close < b)], [1, -1], 0)
    tk = np.sign(ichimoku["tenkan_sen"] - ichimoku["kijun_sen"]).replace(0, np.nan).ffill().fillna(0).to_numpy()
    raw = np.sign(np.where(close > high.shift(26), 1, np.where(close < low.shift(26), -1, 0)))
    chikou = pd.Series(raw).replace(0, np.nan).ffill().fillna(0).to_numpy()
    state = {"cloud": cloud, "tk": tk, "chikou": chikou}
    first = chart_pages.WARMUP + 1
    expected: dict[str, int] = {}
    for position, name, direction in chart_pages.changes(ichimoku):
        if position < first or position + 5 >= len(close):
            continue
        if all(state[other][position] == direction for other in state if other != name):
            key = chart_pages.SIGNAL_NAMES[(name, direction)] + ":agree"
            expected[key] = expected.get(key, 0) + 1
    got = {key: cells[0][0] for key, cells in lines["r"]["s"].items() if key.endswith(":agree")}
    assert got == expected
    assert sum(expected.values()) > 0
    for key, n in got.items():
        assert n <= lines["r"]["s"][key.removesuffix(":agree")][0][0]


def test_track_record_needs_bars_past_the_warm_up():
    short = pd.DataFrame({"Close": np.ones(chart_pages.WARMUP + 3)},
                         index=pd.date_range("2026-01-01", periods=chart_pages.WARMUP + 3, freq="D", tz="UTC"))
    assert chart_pages.track_record(short, []) is None


def test_dividends_adjust_the_prices(tmp_path):
    bars = _bars("KO", 200)
    bars["Adj Close"] = bars["Close"] * 0.5
    _write(tmp_path, "1d", "SPX", bars)
    chart = chart_pages.build(tmp_path, [_spec("SP", "SPX")], NOW)["1d/ko"]["symbols"]["KO"]
    assert chart["c"][-1] == pytest.approx(bars["Close"].iloc[-1] * 0.5, rel=1e-5)
    # The candles scale with the close, so they stay around it.
    for key, column in {"o": "Open", "h": "High", "l": "Low"}.items():
        assert chart[key][-1] == pytest.approx(bars[column].iloc[-1] * 0.5, rel=1e-5), key
    assert chart["l"][-1] <= chart["c"][-1] <= chart["h"][-1]


def test_short_history_has_nulls_and_first_market_wins(tmp_path):
    _write(tmp_path, "1d", "AAA", _bars("NEW", 30, base=5))
    _write(tmp_path, "1d", "BBB", _bars("NEW", 300, base=900))
    specs = [_spec("A", "AAA", ("d",)), _spec("B", "BBB", ("d",))]
    chart = chart_pages.build(tmp_path, specs, NOW)["1d/ne"]["symbols"]["NEW"]
    assert len(chart["t"]) == 30
    assert chart["b"][-1] is None and chart["n"][-1] is not None
    assert chart["c"][-1] < 100


def test_labels_slashes_and_kraken_15_day_bars(tmp_path):
    _write(tmp_path, "1d", "Kraken", _bars("BTC/USD", 120, base=60000))
    # Kraken's 15-day bars are not published, so there is no 15d file.
    documents = chart_pages.build(tmp_path, [_spec("K", "Kraken", ("d", "m"), "kraken")], NOW)
    assert sorted(documents) == ["1d/bt"]
    assert "BTCUSD" in documents["1d/bt"]["symbols"]
    assert chart_pages.folder("15D") == "15d"


def test_six_significant_figures():
    assert chart_pages._round(345.6700134277344) == 345.67
    assert chart_pages._round(1.234567891) == 1.23457
    assert chart_pages._round(0.000123456789) == 0.000123457
    assert chart_pages._round(65432.1987) == 65432.2
    assert chart_pages._round(12345678.9) == 12345700.0
    assert chart_pages._round(float("nan")) is None


def test_only_changed_files_are_written(tmp_path):
    bars = tmp_path / "bars"
    _write(bars, "1d", "SPX", _bars("AAPL", 200), _bars("MSFT", 200))
    documents = chart_pages.build(bars, [_spec("SP", "SPX", ("d",))], NOW)
    out = tmp_path / "out"
    assert chart_pages.write(documents, out) == (2, [])
    hashes = json.loads((out / "hashes.json").read_text())
    assert sorted(hashes) == ["1d/aa", "1d/ms"]
    assert json.loads((out / "1d/aa.json").read_text())["symbols"]["AAPL"]["t"]

    # Next run: MSFT moved on a bar, AAPL is unchanged, a shard went away.
    hashes["1d/zz"] = "old"
    _write(bars, "1d", "SPX", _bars("AAPL", 200), _bars("MSFT", 201))
    later = chart_pages.build(bars, [_spec("SP", "SPX", ("d",))], datetime(2026, 12, 29, tzinfo=UTC))
    assert chart_pages.write(later, out, hashes) == (1, ["1d/zz"])
    assert not (out / "1d/aa.json").exists()
    assert (out / "1d/ms.json").exists()
    assert (out / "removed.txt").read_text() == "1d/zz\n"
    assert "1d/zz" not in json.loads((out / "hashes.json").read_text())


def test_main_refuses_to_write_nothing(tmp_path):
    assert chart_pages.main(["--bars", str(tmp_path / "none"), "--out", str(tmp_path / "out")]) == 1
    assert not (tmp_path / "out").exists()


def test_market_records_add_up_each_markets_symbols(tmp_path):
    bars = tmp_path / "bars"
    _write(bars, "1d", "SPX", _bars("AAPL", 400), _bars("MSFT", 300), _bars("XOM", 300))
    documents = chart_pages.build(bars, [_spec("SP", "SPX", ("d",))], NOW)
    dashboard = {"timeframes": ["1D"], "symbols": {
        "AAPL": {"markets": ["sp500", "xlk"]}, "MSFT": {"markets": ["sp500", "xlk"]},
        "XOM": {"markets": ["sp500"]}, "GONE": {"markets": ["sp500"]},
    }}
    records = chart_pages.market_records(documents, dashboard, NOW)
    assert sorted(records["markets"]) == ["sp500", "xlk"]
    record = {key: documents[f"1d/{chart_pages.shard(key)}"]["symbols"][key]["r"] for key in ("AAPL", "MSFT", "XOM")}
    sp500 = records["markets"]["sp500"]["1D"]
    assert sp500["symbols"] == 3
    assert sp500["bars"] == sum(r["bars"] for r in record.values())
    assert sp500["since"] == min(r["since"] for r in record.values())
    for index in range(len(chart_pages.HORIZONS)):
        cells = [r["base"][index] for r in record.values()]
        n = sum(c[0] for c in cells)
        assert sp500["base"][index][:2] == [n, sum(c[1] for c in cells)]
        assert sp500["base"][index][2] == pytest.approx(sum(c[0] * c[2] for c in cells) / n, abs=0.01)
    signal = next(iter(record["AAPL"]["s"]))
    xlk = records["markets"]["xlk"]["1D"]
    assert xlk["symbols"] == 2
    expected = sum(r["s"].get(signal, [[0, 0, 0]])[0][0] for key, r in record.items() if key != "XOM")
    assert xlk["s"][signal][0][0] == expected


def test_main_writes_market_records_with_the_dashboard(tmp_path):
    bars = tmp_path / "bars"
    _write(bars, "1d", "SPX", _bars("AAPL", 300))
    config = tmp_path / "markets.toml"
    config.write_text(
        '[[market]]\nname = "SP"\nprovider = "yahoo"\nasset_list = "a.csv"\ndata_dir = "d"\n'
        'file_prefix = "SPX"\ncloud_title = "t"\nchikou_title = "t"\ntimeframes = ["d"]\n'
    )
    dashboard = tmp_path / "symbols.json"
    dashboard.write_text(json.dumps({"timeframes": ["1D"], "symbols": {"AAPL": {"markets": ["sp500"]}}}))
    out = tmp_path / "out"
    args = ["--bars", str(bars), "--out", str(out), "--config", str(config)]
    assert chart_pages.main([*args, "--dashboard", str(dashboard)]) == 0
    written = json.loads((out / "records/markets.json").read_text())
    assert written["markets"]["sp500"]["1D"]["symbols"] == 1
    hashes = json.loads((out / "hashes.json").read_text())
    assert "records/markets" in hashes

    # Unchanged next run: not written again. Without the dashboard: none.
    assert chart_pages.main([*args, "--dashboard", str(dashboard), "--previous", str(out / "hashes.json")]) == 0
    assert not (out / "records/markets.json").exists()
    assert chart_pages.main([*args, "--dashboard", str(tmp_path / "missing.json"), "--previous", str(out / "hashes.json")]) == 0
    assert not (out / "records").exists()
    assert (out / "removed.txt").read_text() == "", "the last records are kept, not deleted"


def _count_series(monkeypatch):
    made = []
    real = chart_pages.series
    monkeypatch.setattr(chart_pages, "series", lambda bars, length: made.append(
        str(bars["Symbol"].iloc[0])) or real(bars, length))
    return made


def test_the_cache_reuses_unchanged_files_and_never_changes_the_output(tmp_path, monkeypatch):
    bars, cache = tmp_path / "bars", tmp_path / "cache"
    specs = [_spec("SP", "SPX", ("d",)), _spec("NQ", "NDX", ("d",))]
    _write(bars, "1d", "SPX", _bars("AAPL", 300), _bars("BTC/USD", 200))
    _write(bars, "1d", "NDX", _bars("AAPL", 250), _bars("ZM", 260))
    made = _count_series(monkeypatch)
    plain = chart_pages.build(bars, specs, NOW)
    made.clear()
    assert chart_pages.build(bars, specs, NOW, cache=cache) == plain
    assert made == ["AAPL", "BTC/USD", "ZM"]
    made.clear()
    assert chart_pages.build(bars, specs, NOW, cache=cache) == plain
    assert made == []
    # New bars in one file: only that file again.
    _write(bars, "1d", "NDX", _bars("AAPL", 250), _bars("ZM", 270))
    changed = chart_pages.build(bars, specs, NOW, cache=cache)
    assert made == ["ZM"]
    assert changed == chart_pages.build(bars, specs, NOW) != plain
    # A symbol its first market drops comes from the next one, unchanged file or not.
    _write(bars, "1d", "SPX", _bars("BTC/USD", 200))
    assert chart_pages.build(bars, specs, NOW, cache=cache) == chart_pages.build(bars, specs, NOW)


def test_the_cache_starts_again_with_new_code_or_a_damaged_file(tmp_path, monkeypatch):
    bars, cache = tmp_path / "bars", tmp_path / "cache"
    specs = [_spec("SP", "SPX", ("d",))]
    _write(bars, "1d", "SPX", _bars("AAPL", 300))
    made = _count_series(monkeypatch)
    plain = chart_pages.build(bars, specs, NOW, cache=cache)
    kept = cache / "1d" / "SPX.json.gz"
    whole = kept.read_bytes()
    for damaged in (b"", b"not gzip", whole[:-20]):
        kept.write_bytes(damaged)
        made.clear()
        assert chart_pages.build(bars, specs, NOW, cache=cache) == plain
        assert made == ["AAPL"]
        assert kept.read_bytes() == whole
    made.clear()
    monkeypatch.setattr(chart_pages, "_code_version", lambda: "new")
    assert chart_pages.build(bars, specs, NOW, cache=cache) == plain
    assert made == ["AAPL"]


def test_a_failed_symbol_is_logged_and_tried_again(tmp_path, monkeypatch, caplog):
    bars, cache = tmp_path / "bars", tmp_path / "cache"
    specs = [_spec("SP", "SPX", ("d",))]
    _write(bars, "1d", "SPX", _bars("AAPL", 300), _bars("BAD", 300))
    plain = chart_pages.build(bars, specs, NOW)
    real = chart_pages.series

    def fails(table, length):
        if table["Symbol"].iloc[0] == "BAD":
            raise RuntimeError("no luck")
        return real(table, length)

    monkeypatch.setattr(chart_pages, "series", fails)
    assert sorted(chart_pages.build(bars, specs, NOW, cache=cache)) == ["1d/aa"]
    assert "no chart for BAD" in caplog.text and "no luck" in caplog.text
    monkeypatch.setattr(chart_pages, "series", real)
    assert chart_pages.build(bars, specs, NOW, cache=cache) == plain


def test_several_processes_make_the_same_charts(tmp_path):
    names = [f"{a}{b}" for a in "ABCDEFG" for b in "KLMNOPQ"]
    assert len(names) > chart_pages.MIN_SHARED
    _write(tmp_path, "1d", "SPX", *[_bars(name, 120 + n) for n, name in enumerate(names)])
    specs = [_spec("SP", "SPX", ("d",))]
    assert chart_pages.build(tmp_path, specs, NOW, workers=2) == chart_pages.build(tmp_path, specs, NOW)
