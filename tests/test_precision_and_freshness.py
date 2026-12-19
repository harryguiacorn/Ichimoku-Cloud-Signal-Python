import datetime
import sqlite3

import pandas as pd
import pytest

from cloud_signal.cache import save_latest_dataframe
from cloud_signal.mvc.core._csv_utils import (
    flush_latest_signal_store,
    round_significant,
    write_signal_outputs,
)
from cloud_signal.mvc.core.DataPandasMVC import RAW_CACHE_VERSION
from cloud_signal.mvc.core.DataPandasMVC import Model as MarketDataModel
from cloud_signal.mvc.html_creator import _format_close_value


@pytest.fixture(autouse=True)
def isolate_shared_cache(tmp_path, monkeypatch):
    monkeypatch.setenv("CLOUD_SIGNAL_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.delenv("CLOUD_SIGNAL_WRITE_DEBUG_FILES", raising=False)


@pytest.mark.parametrize(
    "value, expected",
    [
        (123.456789, 123.457),
        (1.08765432, 1.08765),
        (0.0000123456789, 0.0000123457),
        (0, 0),
        ("n/a", "n/a"),
    ],
)
def test_round_significant_keeps_small_prices(value, expected):
    assert round_significant(value) == expected


@pytest.mark.parametrize(
    "value, expected",
    [
        (7.7, 7.7),
        (12345.678, "12345.68"),
        (1.087654, "1.0877"),
        (0.000012345678, "0.000012346"),
        ("text", "text"),
    ],
)
def test_close_display_format(value, expected):
    assert _format_close_value(value) == expected


def test_latest_rows_are_committed_on_flush(tmp_path):
    data = pd.DataFrame(
        {"Date": ["2026-12-18"], "Close": [0.00001234567], "Cloud Signal": [1]}
    )
    write_signal_outputs(
        data, ["Date", "Close", "Cloud Signal"], tmp_path / "BTC_cloudCount.csv"
    )

    flush_latest_signal_store()

    # A separate connection only sees committed rows.
    with sqlite3.connect(tmp_path / ".latest_signals.sqlite3") as other:
        rows = other.execute("SELECT signal, symbol FROM latest_signals").fetchall()
    assert rows == [("cloud", "BTC")]
    assert not (tmp_path / "BTC_cloudCount.csv").exists()


def test_only_bars_fetched_in_this_run_are_reused():
    now = datetime.datetime.now(datetime.UTC)
    ttl = MarketDataModel._raw_cache_ttl("1d")
    fetched = (now - datetime.timedelta(minutes=30)).isoformat()

    # By default bars from an earlier run are always refreshed...
    assert ttl == datetime.timedelta(0)
    assert not MarketDataModel._cache_is_fresh(fetched, ttl)
    assert not MarketDataModel._cache_is_fresh(
        fetched, ttl, now - datetime.timedelta(minutes=10)
    )
    # ...while daily bars another market fetched in this run are reused.
    assert MarketDataModel._cache_is_fresh(
        fetched, ttl, now - datetime.timedelta(hours=1)
    )


def test_intraday_bars_from_this_run_are_reused_only_while_recent():
    now = datetime.datetime.now(datetime.UTC)
    run_start = now - datetime.timedelta(hours=1)
    ttl = MarketDataModel._raw_cache_ttl("1h")
    max_age = MarketDataModel._shared_max_age("1h")

    recent = (now - datetime.timedelta(minutes=5)).isoformat()
    older = (now - datetime.timedelta(minutes=40)).isoformat()
    assert MarketDataModel._cache_is_fresh(recent, ttl, run_start, max_age)
    assert not MarketDataModel._cache_is_fresh(older, ttl, run_start, max_age)


def _run_started(monkeypatch, minutes_ago):
    started = datetime.datetime.now(datetime.UTC) - datetime.timedelta(
        minutes=minutes_ago
    )
    monkeypatch.setenv("CLOUD_SIGNAL_RUN_STARTED_AT", started.isoformat())


def _cache_bars(symbol, lookback):
    dates = pd.date_range("2026-12-01", periods=3, freq="D", tz="UTC")
    cached = pd.DataFrame({"Close": [1.0, 2.0, 3.0]}, index=dates)
    save_latest_dataframe(
        "raw",
        MarketDataModel._raw_cache_identity(symbol, "1d", lookback),
        cached,
        RAW_CACHE_VERSION,
    )
    return dates


def test_bars_from_an_earlier_run_are_refreshed(tmp_path, monkeypatch):
    # e.g. the S&P 500 run on its own after an earlier Russell 1000 run.
    dates = _cache_bars("AAPL", "10y")
    _run_started(monkeypatch, 0)
    requests = []

    def fake_download(**kwargs):
        requests.append(kwargs)
        return pd.DataFrame(
            {"Close": [3.5, 4.0]},
            index=pd.DatetimeIndex([dates[-1], dates[-1] + pd.Timedelta(days=1)]),
        )

    monkeypatch.setattr(
        "cloud_signal.mvc.core.DataPandasMVC.yf.download", fake_download
    )
    model = MarketDataModel(str(tmp_path), "assets.csv", "1d", "10y", True)

    result = model.getLatestDataFromYahooByYFinance(["AAPL"], "10y", "1d")

    assert len(requests) == 1
    assert "start" in requests[0]  # incremental, not a full download
    assert result["AAPL"]["Close"].tolist() == [1.0, 2.0, 3.5, 4.0]


def test_ten_year_lookback_reuses_a_max_download_from_this_run(
    tmp_path, monkeypatch
):
    _run_started(monkeypatch, 5)
    _cache_bars("OLD", "max")

    def no_download(**kwargs):
        raise AssertionError("fresh cached data should be reused")

    monkeypatch.setattr(
        "cloud_signal.mvc.core.DataPandasMVC.yf.download", no_download
    )
    model = MarketDataModel(str(tmp_path), "assets.csv", "1d", "10y", True)

    result = model.getLatestDataFromYahooByYFinance(["OLD"], "10y", "1d")

    assert result["OLD"]["Close"].tolist() == [1.0, 2.0, 3.0]
