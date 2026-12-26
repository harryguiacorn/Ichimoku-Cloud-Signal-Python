"""Stale and missing symbols, and split-adjusted Lab prices."""

from types import SimpleNamespace

import pandas as pd
import pytest

from cloud_signal import lab, pipeline
from cloud_signal.run_status import RunStatus

DAILY = SimpleNamespace(key="d", label="1D")


def bars(last_day: str, days: int = 5, close: float = 10.0) -> pd.DataFrame:
    index = pd.date_range(end=last_day, periods=days, freq="D", tz="UTC", name="Date")
    return pd.DataFrame({"Close": [close] * days}, index=index)


@pytest.fixture(autouse=True)
def forget_closes(monkeypatch):
    monkeypatch.setattr(lab, "_DAILY_CLOSES", {})
    monkeypatch.setattr(lab, "_REBUILT", set())


# ------------------------------------------------------------ stale symbols


def test_symbols_whose_bars_stopped_are_left_out_as_stale():
    frames = {
        "AAA": bars("2026-12-18"),
        "BBB": bars("2026-12-18"),
        "CCC": bars("2026-12-17"),
        "GONE": bars("2026-10-30"),  # taken over in October
    }

    usable, empty, stale = pipeline.split_stale(frames, DAILY)

    assert sorted(usable) == ["AAA", "BBB", "CCC"]
    assert empty == []
    assert stale == ["GONE"]


def test_symbols_without_bars_count_as_missing():
    frames = {"AAA": bars("2026-12-18"), "NONE": pd.DataFrame(), "NULL": None}

    usable, empty, stale = pipeline.split_stale(frames, DAILY)

    assert list(usable) == ["AAA"]
    assert sorted(empty) == ["NONE", "NULL"]
    assert stale == []


def test_bars_from_a_date_column_are_read_too():
    frame = pd.DataFrame(
        {"Datetime": ["2026-12-17T22:00:00Z", "2026-12-18T22:00:00Z"], "Close": [1.0, 1.1]}
    )

    assert pipeline.bar_times(frame).max() == pd.Timestamp("2026-12-18T22:00:00Z")


def test_run_timeframe_counts_only_symbols_with_bars(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    spec = SimpleNamespace(
        name="Test", provider="kraken", asset_list="list.csv",
        session_timezone=None, session_ends=(),
        data_path=lambda timeframe: str(tmp_path / "d") + "/",
    )
    frames = {"AAA": bars("2026-12-18"), "BBB": bars("2026-12-18"),
              "OLD": bars("2026-09-01"), "EMPTY": pd.DataFrame()}
    monkeypatch.setattr(pipeline, "read_symbols", lambda path: ["AAA", "BBB", "OLD", "EMPTY", "NODATA"])
    monkeypatch.setitem(pipeline.FETCHERS, "kraken", lambda *args: frames)
    monkeypatch.setattr(pipeline, "_provider_ichimoku", lambda spec, tf, symbol, data: data)
    monkeypatch.setattr(pipeline, "prepare_signal_frame", lambda frame: (frame, "fp"))
    monkeypatch.setattr(pipeline, "SIGNAL_PROCESSORS", ())
    monkeypatch.setattr(pipeline, "_aggregate", lambda *args: None)
    monkeypatch.setattr(pipeline, "store_tables", lambda *args: None)
    monkeypatch.setattr(pipeline, "flush_latest_signal_store", lambda: None)
    monkeypatch.setattr(pipeline, "write_recent_cloud", lambda *args: None)
    timeframe = pipeline.Timeframe("d", "D", "1D", "1440", "720")

    result = pipeline.run_timeframe(spec, timeframe)

    assert (result.processed, result.symbols) == (2, 5)
    assert result.missing == ["EMPTY", "NODATA"]
    assert result.stale == ["OLD"]
    assert result.coverage == pytest.approx(0.4)


def test_symbols_left_out_of_a_scan_do_not_return_from_an_earlier_one(monkeypatch, tmp_path):
    # Locally the latest-signal store in the data folder outlives a run.
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("CLOUD_SIGNAL_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.delenv("CLOUD_SIGNAL_SHARED_BARS_DIR", raising=False)
    (tmp_path / "list.csv").write_text("symbol,name\nAA/A,A\nBBB,B\nOLD,Old\nGONE,Gone\nBAD,Bad\n")
    spec = pipeline._build_spec({
        "name": "Test", "provider": "kraken", "asset_list": "list.csv", "data_dir": "d",
        "file_prefix": "Test", "cloud_title": "t", "chikou_title": "t", "timeframes": ["d"],
    })

    def daily(end):
        index = pd.date_range(end=end, periods=120, freq="D", name="Datetime")
        close = pd.Series(range(100, 220), index=index, dtype=float)
        return pd.DataFrame({"Open": close, "High": close + 1, "Low": close - 1, "Close": close})

    today = pd.Timestamp.now(tz="UTC").tz_localize(None).normalize()
    frames = {symbol: daily(today) for symbol in ("AAA", "BBB", "OLD", "GONE", "BAD")}
    monkeypatch.setitem(pipeline.FETCHERS, "kraken", lambda *args: frames)

    def scanned():
        pipeline.run_timeframe(spec, spec.timeframes[0])
        return [set(pd.read_csv(path)["Symbol"]) for path in pipeline.table_paths(spec, spec.timeframes[0])]

    assert scanned() == [{"AAA", "BBB", "OLD", "GONE", "BAD"}] * 3

    frames["OLD"] = daily(today - pd.Timedelta(days=60))  # stopped trading
    frames["BAD"] = frames["BAD"].drop(columns="High")    # cannot be processed
    del frames["GONE"]                                    # no longer offered

    assert scanned() == [{"AAA", "BBB"}] * 3


def test_run_status_lists_missing_and_stale_symbols():
    result = SimpleNamespace(
        timeframe=SimpleNamespace(label="1D"), symbols=5, processed=2,
        missing=["EMPTY", "NODATA"], stale=["OLD"],
    )
    status = RunStatus()
    status.add_market("Test", title="Test", seconds=1, status="ok", stages={}, results=[result])

    [frame] = status.markets[0]["timeframes"]

    assert frame == {"label": "1D", "symbols": 5, "processed": 2,
                     "missing": ["EMPTY", "NODATA"], "stale": ["OLD"]}


# ------------------------------------------------------------ Lab prices


def test_daily_closes_file_bars_under_their_session():
    yahoo = bars("2026-12-18", days=2)
    oanda = pd.DataFrame(
        {"Datetime": ["2026-12-16T22:00:00Z", "2026-12-17T22:00:00Z"], "Close": [1.1, 1.2]}
    )

    assert list(lab.daily_closes(yahoo).index) == ["2026-12-17", "2026-12-18"]
    # OANDA's daily candle opens at 22:00 UTC the evening before its session.
    assert list(lab.daily_closes(oanda).index) == ["2026-12-17", "2026-12-18"]


def test_a_split_no_longer_shows_as_a_crash_in_the_lab_index(tmp_path):
    dates = ["2026-12-01", "2026-12-02", "2026-12-03", "2026-12-04"]
    # Stored raw closes: BBB split 2-for-1 on 12-03 (100 -> 50).
    raw = pd.DataFrame({"AAA": [10.0, 10.0, 10.0, 10.0], "BBB": [100.0, 100.0, 50.0, 50.0]}, index=dates)
    lab.write_prices("sp500", raw, tmp_path)
    history = lab.empty_history("sp500")
    for date, level in zip(dates, [100.0, 100.0, 75.0, 75.0]):  # the false 25% "crash"
        lab.put_entry(history, date, {"index": level})
    lab.write_history(history, tmp_path)
    # This run's split-adjusted closes: BBB was 50 all along.
    lab.remember_daily_closes({
        "AAA": pd.DataFrame({"Close": [10.0] * 4}, index=pd.DatetimeIndex(dates, tz="UTC")),
        "BBB": pd.DataFrame({"Close": [50.0] * 4}, index=pd.DatetimeIndex(dates, tz="UTC")),
    })
    cloud = tmp_path / "output" / "sum" / "SPX500-sum-cloud-tkx-merged.csv"
    cloud.parent.mkdir(parents=True)
    pd.DataFrame({"Symbol": ["AAA", "BBB"], "Close": [10.0, 50.0], "1D Cloud Score": [1, 1]}).to_csv(cloud, index=False)

    lab.update_market("sp500", tmp_path, pd.Timestamp("2026-12-07T21:30Z").to_pydatetime())  # a Monday

    history = lab.read_history("sp500", tmp_path)
    assert history["dates"][-1] == "2026-12-07"
    assert history["series"]["index"] == [100.0, 100.0, 100.0, 100.0, 100.0]
    stored = lab.read_prices("sp500", tmp_path)
    assert stored.loc["2026-12-01", "BBB"] == 50.0


def test_without_adjusted_closes_the_stored_window_is_extended():
    history = lab.empty_history("x")
    lab.put_entry(history, "2026-12-01", {"index": 100.0})
    prices = pd.DataFrame({"AAA": [10.0]}, index=["2026-12-01"])
    cloud = pd.DataFrame({"Symbol": ["AAA"], "Close": [11.0]})

    prices = lab.add_session(history, prices, "2026-12-02", cloud, None)

    assert list(prices.index) == ["2026-12-01", "2026-12-02"]
    assert history["series"]["index"] == [100.0, 110.0]


# ------------------------------------------------------------ Lab weekends


def test_weekend_scans_of_closed_markets_belong_to_friday():
    saturday = pd.Timestamp("2026-12-19T16:48Z").to_pydatetime()

    assert lab.session_date(saturday, "Asia/Hong_Kong") == "2026-12-18"
    assert lab.session_date(saturday, "America/New_York", weekends=True) == "2026-12-19"


def test_weekend_entries_fold_into_friday_and_later_values_win():
    history = lab.empty_history("x")
    lab.put_entry(history, "2026-12-18", {"index": 100.0, "n": 10})
    lab.put_entry(history, "2026-12-19", {"index": 101.0})          # Saturday rerun
    lab.put_entry(history, "2025-04-06", {"index": 90.0, "n": 9})   # Sunday, no Friday entry

    assert lab.fold_weekends(history) == 2

    assert history["dates"] == ["2025-04-04", "2026-12-18"]
    assert history["series"]["index"] == [90.0, 101.0]
    assert history["series"]["n"] == [9, 10]


def test_kraken_keeps_its_weekend_sessions():
    from cloud_signal.site_pages import markets

    kraken = next(m for m in markets() if m["slug"] == "kraken")
    history = lab.empty_history("kraken")
    lab.put_entry(history, "2026-12-19", {"index": 100.0})

    assert lab.trades_weekends(kraken)
    assert lab.fold_weekends(history, lab.trades_weekends(kraken)) == 0
    assert history["dates"] == ["2026-12-19"]


def test_weekend_price_rows_are_filed_under_friday():
    prices = pd.DataFrame({"A": [1.0, 2.0, 3.0]}, index=["2026-12-17", "2026-12-18", "2026-12-19"])

    folded = lab.fold_weekend_prices(prices)

    assert folded.to_dict()["A"] == {"2026-12-17": 1.0, "2026-12-18": 3.0}


def test_each_market_is_rebuilt_once_per_run(tmp_path, monkeypatch):
    dates = pd.DatetimeIndex(["2026-12-01", "2026-12-02"], tz="UTC")
    lab.remember_daily_closes({"AAA": pd.DataFrame({"Close": [10.0, 11.0]}, index=dates)})
    cloud = tmp_path / "output" / "sum" / "SPX500-sum-cloud-tkx-merged.csv"
    cloud.parent.mkdir(parents=True)
    pd.DataFrame({"Symbol": ["AAA"], "Close": [11.0]}).to_csv(cloud, index=False)
    rebuilds = []
    real = lab.rebuild_from_prices
    monkeypatch.setattr(lab, "rebuild_from_prices", lambda h, p: rebuilds.append(1) or real(h, p))
    when = pd.Timestamp("2026-12-03T21:30Z").to_pydatetime()

    for _page in ("cloud", "tk-cross", "chikou"):
        lab.update_market("sp500", tmp_path, when)

    assert len(rebuilds) == 1
