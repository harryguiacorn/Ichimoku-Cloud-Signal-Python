"""End-to-end market scan on synthetic bars, isolated in a temp folder."""

import numpy as np
import pandas as pd
import pytest

from cloud_signal import pipeline

CONFIG = """
[[market]]
name = "Test"
provider = "kraken"
asset_list = "assets.csv"
data_dir = "data/test"
file_prefix = "TestMarket"
cloud_title = "Test Cloud Scan"
chikou_title = "Test Chikou Scan"
timeframes = ["1h", "d"]
"""


def _bars(periods, freq, drift):
    close = 100 + np.cumsum(np.full(periods, drift))
    return pd.DataFrame(
        {
            # Kraken frames only have "Datetime", also for daily bars.
            "Datetime": pd.date_range("2026-01-01", periods=periods, freq=freq),
            "Open": close - 0.5,
            "High": close + 1,
            "Low": close - 1,
            "Close": close,
            "Volume": 1000.0,
        }
    )


@pytest.fixture
def market(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("CLOUD_SIGNAL_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.delenv("CLOUD_SIGNAL_WRITE_DEBUG_FILES", raising=False)
    (tmp_path / "markets.toml").write_text(CONFIG, encoding="utf-8")
    (tmp_path / "assets.csv").write_text(
        "symbol,name\nUP/USD,Rising\nDOWN/USD,Falling\n", encoding="utf-8"
    )
    calls = []

    def fake_fetch(symbols, interval, lookback, data_path):
        calls.append((tuple(symbols), interval))
        freq = "h" if interval == "60" else "D"
        return {
            "UPUSD": _bars(200, freq, 0.5),
            "DOWNUSD": _bars(200, freq, -0.5),
        }

    monkeypatch.setitem(pipeline.FETCHERS, "kraken", fake_fetch)
    spec = pipeline.get_market("Test", tmp_path / "markets.toml")
    return spec, calls, tmp_path


def test_full_run_fetches_once_per_timeframe_and_merges(market):
    spec, calls, root = market

    results = pipeline.run(spec, update_symbols=False)

    assert calls == [
        (("UP/USD", "DOWN/USD"), "60"),
        (("UP/USD", "DOWN/USD"), "1440"),
    ]
    assert [(r.processed, r.symbols) for r in results] == [(2, 2), (2, 2)]
    assert [r.date_column for r in results] == ["Datetime", "Datetime"]

    summary = pd.read_csv(root / "output/sum/TestMarket-sum-cloud-tkx-merged.csv")
    assert summary["Symbol"].tolist() == ["UPUSD", "DOWNUSD"]
    assert summary["Total Score Sum"].iloc[0] > 0 > summary["Total Score Sum"].iloc[1]

    chikou = pd.read_csv(root / "output/sum/TestMarket-chikou-merged.csv")
    assert set(chikou["Symbol"]) == {"UPUSD", "DOWNUSD"}
    daily = pd.read_csv(root / "output/chikou/TestMarket-chikou-D.csv")
    assert set(daily["1D Chikou Count"].apply(np.sign)) == {1, -1}

    # Per-symbol CSVs are debug output only; the latest rows live in SQLite.
    assert not list((root / "data/test/d").glob("*.csv"))
    assert (root / "data/test/d/.latest_signals.sqlite3").exists()


def test_rerun_reuses_cached_ichimoku(market, monkeypatch):
    spec, _, _ = market
    pipeline.run(spec, update_symbols=False)

    def fail(*args, **kwargs):
        raise AssertionError("Ichimoku should come from the cache")

    monkeypatch.setattr(pipeline, "calculate_ichimoku", fail)
    results = pipeline.run(spec, update_symbols=False)
    assert all(r.processed == 2 for r in results)


def test_debug_mode_writes_per_symbol_files(market, monkeypatch):
    spec, _, root = market
    monkeypatch.setenv("CLOUD_SIGNAL_WRITE_DEBUG_FILES", "1")

    pipeline.run(spec, ["d"], update_symbols=False)

    names = {p.name for p in (root / "data/test/d").glob("*.csv")}
    assert {
        "UPUSD_ichimokuTapy.csv",
        "UPUSD_cloudCount.csv",
        "UPUSD_tkxCount.csv",
        "UPUSD_chikouCount.csv",
    } <= names


def test_partial_run_skips_merges(market):
    spec, calls, root = market

    pipeline.run(spec, ["d"], update_symbols=False)

    assert [interval for _, interval in calls] == ["1440"]
    assert (root / "output/cloud/TestMarket-cloud-D.csv").exists()
    assert not (root / "output/sum/TestMarket-sum-cloud-tkx-merged.csv").exists()


def test_merge_run_reuses_stored_tables_of_other_timeframes(market):
    spec, calls, root = market
    pipeline.run(spec, update_symbols=False)
    summary_path = root / "output/sum/TestMarket-sum-cloud-tkx-merged.csv"
    summary_path.unlink()
    # A fresh CI checkout: the per-timeframe tables are not committed.
    for folder in ("cloud", "tkx", "chikou"):
        for path in (root / "output" / folder).glob("*.csv"):
            path.unlink()
    calls.clear()

    pipeline.run(spec, ["1h"], update_symbols=False, merge=True)

    assert [interval for _, interval in calls] == ["60"]
    summary = pd.read_csv(summary_path)
    assert {"1H Cloud Score", "1D Cloud Score"} <= set(summary.columns)
    assert summary["Symbol"].tolist() == ["UPUSD", "DOWNUSD"]
    assert (root / "output/sum/TestMarket-chikou-merged.csv").exists()


def test_merge_run_scans_timeframes_without_stored_tables(market):
    spec, calls, root = market

    pipeline.run(spec, ["1h"], update_symbols=False, merge=True)

    assert [interval for _, interval in calls] == ["60", "1440"]
    assert (root / "output/sum/TestMarket-sum-cloud-tkx-merged.csv").exists()


def test_merge_run_scans_skipped_timeframes_for_new_symbols(market, monkeypatch):
    spec, calls, root = market
    pipeline.run(spec, update_symbols=False)
    # A symbol is added to the asset list; the next run only asks for 1D.
    (root / "assets.csv").write_text(
        "symbol,name\nUP/USD,Rising\nDOWN/USD,Falling\nNEW/USD,New\n", encoding="utf-8"
    )

    def fetch_with_new(symbols, interval, lookback, data_path):
        calls.append((tuple(symbols), interval))
        freq = "h" if interval == "60" else "D"
        return {key: _bars(200, freq, drift)
                for key, drift in (("UPUSD", 0.5), ("DOWNUSD", -0.5), ("NEWUSD", 0.2))}

    monkeypatch.setitem(pipeline.FETCHERS, "kraken", fetch_with_new)
    calls.clear()

    pipeline.run(spec, ["d"], update_symbols=False, merge=True)

    # 1H is scanned too, so the inner join keeps the new symbol.
    assert sorted(interval for _, interval in calls) == ["1440", "60"]
    summary = pd.read_csv(root / "output/sum/TestMarket-sum-cloud-tkx-merged.csv")
    assert "NEWUSD" in set(summary["Symbol"])

    # Once tried, it does not force another 1H scan.
    calls.clear()
    pipeline.run(spec, ["d"], update_symbols=False, merge=True)
    assert [interval for _, interval in calls] == ["1440"]


def test_symbols_without_data_do_not_force_rescans(market, monkeypatch):
    spec, calls, root = market
    (root / "assets.csv").write_text(
        "symbol,name\nUP/USD,Rising\nDOWN/USD,Falling\nDEAD/USD,Delisted\n", encoding="utf-8"
    )
    # DEAD/USD has no bars; with 2 of 3 symbols the run is under the coverage
    # minimum, but it still writes its tables.
    with pytest.raises(pipeline.IncompleteScanError):
        pipeline.run(spec, update_symbols=False)
    calls.clear()

    with pytest.raises(pipeline.IncompleteScanError):
        pipeline.run(spec, ["d"], update_symbols=False, merge=True)

    assert [interval for _, interval in calls] == ["1440"]


def test_low_coverage_fails_after_writing_outputs(market, monkeypatch):
    spec, _, root = market
    monkeypatch.setitem(
        pipeline.FETCHERS,
        "kraken",
        lambda symbols, *args: {"UPUSD": _bars(200, "D", 0.5)},
    )

    with pytest.raises(pipeline.IncompleteScanError, match="1/2"):
        pipeline.run(spec, update_symbols=False)

    assert (root / "output/sum/TestMarket-sum-cloud-tkx-merged.csv").exists()


def test_one_bad_symbol_does_not_stop_the_market(market, monkeypatch):
    spec, _, _ = market
    broken = _bars(200, "D", 0.5).drop(columns=["High"])
    monkeypatch.setitem(
        pipeline.FETCHERS,
        "kraken",
        lambda symbols, *args: {"BAD": broken, "UPUSD": _bars(200, "D", 0.5)},
    )

    result = pipeline.run_timeframe(spec, spec.timeframes[1])

    assert result.processed == 1
