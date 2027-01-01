"""Signals shared between the markets of a run, and what the data cache drops."""

import os
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from cloud_signal import cache, pipeline
from cloud_signal.mvc.core._csv_utils import read_latest_signal_data

SPEC = SimpleNamespace(provider="kraken")
DAILY = pipeline.Timeframe("d", "D", "1D", "1440", "720")
SIGNALS = (("_cloudCount", "cloud"), ("_tkxCount", "tkx"), ("_chikouCount", "chikou"))


@pytest.fixture(autouse=True)
def isolate(tmp_path, monkeypatch):
    monkeypatch.setenv("CLOUD_SIGNAL_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.delenv("CLOUD_SIGNAL_WRITE_DEBUG_FILES", raising=False)


@pytest.fixture
def calculations(monkeypatch):
    calls = []
    calculate = pipeline.calculate_ichimoku
    monkeypatch.setattr(
        pipeline, "calculate_ichimoku", lambda data: calls.append(len(data)) or calculate(data)
    )
    return calls


def _bars():
    index = pd.date_range("2026-01-01", periods=200, freq="D", name="Date", tz="UTC")
    close = pd.Series(100 + 10 * np.sin(np.arange(200) / 9), index=index)
    return pd.DataFrame({"Open": close, "High": close + 1, "Low": close - 1, "Close": close})


def _stored(folder):
    return {
        signal: read_latest_signal_data(["AAPL"], str(folder), suffix, signal)["AAPL"].to_dict()
        for suffix, signal in SIGNALS
    }


def test_markets_with_the_same_bars_share_the_signals(tmp_path, calculations):
    first = pipeline.recent_signals(SPEC, DAILY, "AAPL", _bars(), tmp_path / "russell")
    second = pipeline.recent_signals(SPEC, DAILY, "AAPL", _bars(), tmp_path / "spx")

    assert len(calculations) == 1
    assert len(first) == pipeline.RECENT_BARS
    pd.testing.assert_frame_equal(first, second)
    assert _stored(tmp_path / "russell") == _stored(tmp_path / "spx")


def test_changed_bars_other_symbols_and_new_runs_are_calculated(tmp_path, calculations):
    bars = _bars()
    changed = bars.copy()
    changed.iloc[50, changed.columns.get_loc("High")] += 1  # an old correction counts too
    pipeline.recent_signals(SPEC, DAILY, "AAPL", bars, tmp_path / "a")
    pipeline.recent_signals(SPEC, DAILY, "AAPL", changed, tmp_path / "b")
    pipeline.recent_signals(SPEC, DAILY, "MSFT", bars, tmp_path / "b")
    assert len(calculations) == 3

    pipeline.forget_run_signals()
    pipeline.recent_signals(SPEC, DAILY, "AAPL", bars, tmp_path / "a")
    assert len(calculations) == 4


def test_debug_files_are_written_in_full_for_every_market(tmp_path, monkeypatch, calculations):
    monkeypatch.setenv("CLOUD_SIGNAL_WRITE_DEBUG_FILES", "1")
    for market in ("a", "b"):
        (tmp_path / market).mkdir()
        pipeline.recent_signals(SPEC, DAILY, "AAPL", _bars(), tmp_path / market)
        assert len(pd.read_csv(tmp_path / market / "AAPL_cloudCount.csv")) == 200
    assert len(calculations) == 2


def _age(folder, days):
    when = (datetime.now(UTC) - timedelta(days=days)).timestamp()
    for path in folder.rglob("*"):
        os.utime(path, (when, when))


def test_pruning_keeps_downloads_that_scans_still_read():
    bars = _bars()
    for symbol in ("DELISTED", "ELSEWHERE"):
        cache.save_latest_dataframe("raw", symbol, bars, "v1")
    for symbol in ("USED", "UNUSED"):
        cache.save_cached_json("oanda_raw", symbol, [1], "v1")
    _age(cache.cache_root(), 30)
    # Read by today's scan, although nothing new was downloaded.
    cache.get_latest_dataframe("raw", "DELISTED", "v1")
    cache.get_cached_json("oanda_raw", "USED", "v1", 0, allow_stale=True)

    assert cache.prune_unused() > 0

    assert cache.get_latest_dataframe("raw", "DELISTED", "v1") is not None
    assert cache.get_latest_dataframe("raw", "ELSEWHERE", "v1") is None
    assert cache.get_cached_json("oanda_raw", "USED", "v1", 0, allow_stale=True)
    assert cache.get_cached_json("oanda_raw", "UNUSED", "v1", 0, allow_stale=True) is None


def test_pruning_drops_retired_results_and_keeps_the_tables():
    root = cache.cache_root()
    for name in ("ichimoku/x/v1-a.parquet", "signal_cloud/x/v1-a.parquet", "tables/cloud/T.csv"):
        (root / name).parent.mkdir(parents=True)
        (root / name).write_text("x")
    _age(root, 300)

    cache.prune_unused()

    assert sorted(path.name for path in root.iterdir()) == ["tables"]
    assert (root / "tables/cloud/T.csv").is_file()


def test_pruning_without_a_cache_does_nothing():
    assert cache.prune_unused() == 0
