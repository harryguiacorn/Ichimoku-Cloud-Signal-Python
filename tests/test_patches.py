"""Hourly bars that Yahoo leaves out for GitHub's servers."""

import pandas as pd
import pytest

from cloud_signal import history, patches
from cloud_signal.cache import get_latest_dataframe, save_latest_dataframe
from cloud_signal.mvc.core import DataPandasMVC
from cloud_signal.mvc.core.DataPandasMVC import RAW_CACHE_VERSION, Model

HOURS = pd.date_range(end=pd.Timestamp.now(tz="UTC").floor("h"), periods=200, freq="h")
HOLE = HOURS[60:80]


def _bars(hours, close=100.0):
    return pd.DataFrame(
        {"Open": close, "High": close, "Low": close, "Close": close, "Volume": 10.0},
        index=pd.DatetimeIndex(hours, name="Datetime"),
    )


@pytest.fixture
def patch_file(tmp_path, monkeypatch):
    monkeypatch.setenv(patches.DIRECTORY_VARIABLE, str(tmp_path / "patches"))
    path = tmp_path / "patches/1h.parquet"
    path.parent.mkdir()
    _bars(HOURS[50:90]).reset_index().assign(Symbol="X").to_parquet(path)
    return path


def test_a_patch_fills_the_hole_and_corrects_bars(patch_file):
    data = _bars(HOURS.difference(HOLE))
    data.loc[HOURS[55], "Close"] = 99.0  # saved before the bar had closed
    patched = patches.apply_patch("X", "1h", data)
    pd.testing.assert_frame_equal(patched, _bars(HOURS), check_freq=False)
    # Doing it again changes nothing, so cached results stay valid.
    again = patches.apply_patch("X", "1h", patched)
    pd.testing.assert_frame_equal(again, patched)


def test_a_patch_follows_a_later_split(patch_file):
    patched = patches.apply_patch("X", "1h", _bars(HOURS.difference(HOLE), 25.0))
    assert set(patched["Close"]) == {25.0}
    assert patched.loc[HOLE[0], "Volume"] == 40.0


def test_a_patch_never_extends_the_history(patch_file):
    recent = _bars(HOURS[100:])
    assert patches.apply_patch("X", "1h", recent) is recent
    assert patches.apply_patch("OTHER", "1h", recent) is recent
    # Too few bars in common to compare the prices.
    few = _bars(HOURS[87:])
    assert patches.apply_patch("X", "1h", few) is few


def test_a_broken_patch_file_is_ignored(patch_file):
    patch_file.write_text("not parquet")
    data = _bars(HOURS)
    assert patches.apply_patch("X", "1h", data) is data


@pytest.mark.parametrize("full", ["", "1"])
def test_scans_use_and_save_the_patched_bars(patch_file, tmp_path, monkeypatch, full):
    monkeypatch.setenv("CLOUD_SIGNAL_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setenv(DataPandasMVC.FULL_REFRESH_VARIABLE, full)
    monkeypatch.delenv("CLOUD_SIGNAL_RUN_STARTED_AT", raising=False)
    holed = _bars(HOURS.difference(HOLE))
    key = Model._raw_cache_identity("X", "1h", "1y")
    save_latest_dataframe("raw", key, holed[:-1], RAW_CACHE_VERSION)
    monkeypatch.setattr(DataPandasMVC, "_download_yahoo", lambda **k: holed.copy())
    model = Model(str(tmp_path), "", "1h", "1y", True)
    frames = model.getLatestDataFromYahooByYFinance(["X"], "1y", "1h")
    assert len(frames["X"]) == len(HOURS)
    assert len(get_latest_dataframe("raw", key, RAW_CACHE_VERSION)[0]) == len(HOURS)


def test_history_asks_for_less_when_a_symbol_is_too_new(monkeypatch):
    monkeypatch.delenv(patches.DIRECTORY_VARIABLE, raising=False)
    monkeypatch.setattr(DataPandasMVC, "MISSING_RETRY_SECONDS", 0)
    asked = []

    def yahoo(**kwargs):
        asked.append((tuple(kwargs["tickers"]), kwargs["period"]))
        served = [
            s for s in kwargs["tickers"] if s == "OLD" or kwargs["period"] == "max"
        ]
        return pd.concat({s: _bars(HOURS) for s in served}, axis=1) if served else pd.DataFrame()

    monkeypatch.setattr(DataPandasMVC, "_download_yahoo", yahoo)
    frames = history.download_yahoo(["OLD", "NEW"], "1h", "730d")
    assert set(frames) == {"OLD", "NEW"}
    assert asked[-1] == (("NEW",), "max")


def test_create_adds_to_an_existing_file(patch_file, tmp_path, monkeypatch):
    assets = tmp_path / "a.csv"
    assets.write_text("symbol,name\nY,y\n")
    from cloud_signal import pipeline

    spec = type("Spec", (), {"provider": "yahoo", "asset_list": str(assets)})
    monkeypatch.setattr(pipeline, "get_market", lambda name: spec)
    windows = []

    def yahoo(**kwargs):
        windows.append((kwargs["start"], kwargs["end"]))
        return pd.concat({"Y": _bars(HOURS[:10])}, axis=1)

    monkeypatch.setattr(DataPandasMVC, "_download_yahoo", yahoo)
    assert patches.create(["T"], "2026-07-08", "2026-07-18", patch_file) == 1
    assert windows == [("2026-07-08", "2026-07-18")]
    table = pd.read_parquet(patch_file)
    assert table.groupby("Symbol").size().to_dict() == {"X": 40, "Y": 10}
