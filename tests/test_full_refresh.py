"""Splits and dividends, the full refresh, and the full history download."""

import json

import pandas as pd
import pytest

from cloud_signal import history, pipeline
from cloud_signal.cache import get_latest_dataframe, save_latest_dataframe
from cloud_signal.mvc.core import DataPandasMVC
from cloud_signal.mvc.core.DataPandasMVC import RAW_CACHE_VERSION, Model

DAYS = pd.bdate_range(end=pd.Timestamp.now(tz="UTC").normalize(), periods=60)


def _bars(days, close=100.0, adj=1.0):
    close = pd.Series(close, index=days, dtype=float)
    return pd.DataFrame(
        {"Open": close, "High": close, "Low": close, "Close": close,
         "Adj Close": close * adj, "Volume": 10}
    ).rename_axis("Date")


@pytest.fixture
def yahoo(tmp_path, monkeypatch):
    """Saves bars, answers downloads from ``answers``, and records requests."""
    monkeypatch.setenv("CLOUD_SIGNAL_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.delenv("CLOUD_SIGNAL_RUN_STARTED_AT", raising=False)
    monkeypatch.delenv(DataPandasMVC.FULL_REFRESH_VARIABLE, raising=False)
    monkeypatch.setattr(DataPandasMVC, "MISSING_RETRY_SECONDS", 0)

    class Yahoo:
        requests = []
        answers = {}

        def __init__(self):
            self.requests = []

        def __call__(self, **kwargs):
            self.requests.append(kwargs)
            frames = {}
            tickers = kwargs["tickers"]
            for symbol in [tickers] if isinstance(tickers, str) else tickers:
                answer = self.answers.get(symbol)
                data = answer(kwargs) if callable(answer) else answer
                if data is not None:
                    if "start" in kwargs:
                        data = data[data.index >= pd.Timestamp(kwargs["start"], tz="UTC")]
                    frames[symbol] = data
            return pd.concat(frames, axis=1) if frames else pd.DataFrame()

        def save(self, symbol, data):
            key = Model._raw_cache_identity(symbol, "1d", "10y")
            save_latest_dataframe("raw", key, data, RAW_CACHE_VERSION)

        def saved(self, symbol):
            key = Model._raw_cache_identity(symbol, "1d", "10y")
            return get_latest_dataframe("raw", key, RAW_CACHE_VERSION)[0]

        def scan(self, *symbols):
            model = Model(str(tmp_path), "", "1d", "10y", True)
            return model.getLatestDataFromYahooByYFinance(list(symbols), "10y", "1d")

        def periods(self):
            return [r["tickers"] for r in self.requests if "period" in r]

    fake = Yahoo()
    fake.answers = {}
    monkeypatch.setattr(DataPandasMVC, "_download_yahoo", fake)
    return fake


@pytest.mark.parametrize(
    "new",
    [_bars(DAYS, 25.0), _bars(DAYS, 100.0, adj=0.993)],
    ids=["4-for-1 split", "dividend"],
)
def test_a_split_or_dividend_replaces_the_whole_history(yahoo, new):
    yahoo.save("X", _bars(DAYS[:-1]))
    yahoo.save("SAME", _bars(DAYS[:-1]))
    yahoo.answers = {"X": new, "SAME": _bars(DAYS)}
    frames = yahoo.scan("X", "SAME")
    assert yahoo.periods() == [["X"]]  # only the symbol that changed
    assert frames["X"]["Close"].tolist() == new["Adj Close"].tolist()
    assert yahoo.saved("X")["Close"].tolist() == new["Close"].tolist()
    assert len(frames["SAME"]) == len(DAYS)


@pytest.mark.parametrize("history_days", [0, 30], ids=["nothing", "half"])
def test_old_and_new_prices_never_mix_when_the_history_does_not_arrive(yahoo, history_days):
    yahoo.save("X", _bars(DAYS[:-1]))
    split = _bars(DAYS, 25.0)
    yahoo.answers = {
        "X": lambda r: split if "start" in r else split.tail(history_days)
    }
    assert set(yahoo.scan("X")["X"]["Close"]) == {100.0}
    assert set(yahoo.saved("X")["Close"]) == {100.0}
    yahoo.answers = {"X": split}  # the next run finds the split again
    assert set(yahoo.scan("X")["X"]["Close"]) == {25.0}


def test_corrected_bars_are_not_a_split(yahoo):
    yahoo.save("X", _bars(DAYS[:-1]))
    corrected = _bars(DAYS)
    corrected.iloc[-3] = 101.0
    yahoo.answers = {"X": corrected}
    yahoo.scan("X")
    assert yahoo.periods() == []


@pytest.mark.parametrize("full", ["", "1"])
def test_an_empty_adj_close_in_saved_hourly_bars_is_ignored(
    yahoo, tmp_path, monkeypatch, full
):
    monkeypatch.setenv(DataPandasMVC.FULL_REFRESH_VARIABLE, full)
    hours = pd.date_range(end=pd.Timestamp.now(tz="UTC").floor("h"), periods=30, freq="h")
    saved = _bars(hours[:-1]).assign(**{"Adj Close": float("nan")})
    key = Model._raw_cache_identity("X", "1h", "1y")
    save_latest_dataframe("raw", key, saved, RAW_CACHE_VERSION)
    yahoo.answers = {"X": _bars(hours).drop(columns="Adj Close")}
    model = Model(str(tmp_path), "", "1h", "1y", True)
    frame = model.getLatestDataFromYahooByYFinance(["X"], "1y", "1h")["X"]
    assert frame["Close"].tolist() == [100.0] * 30
    assert "Adj Close" not in model.source_bars["X"]


def test_a_refused_symbol_keeps_its_hourly_prices(yahoo, tmp_path):
    # For a symbol it refuses, yfinance returns empty rows with an Adj Close.
    hours = pd.date_range(end=pd.Timestamp.now(tz="UTC").floor("h"), periods=30, freq="h")
    bars = _bars(hours).drop(columns="Adj Close")
    key = Model._raw_cache_identity("X", "1h", "1y")
    save_latest_dataframe("raw", key, bars[:-1], RAW_CACHE_VERSION)
    saved_at = get_latest_dataframe("raw", key, RAW_CACHE_VERSION)[1]["fetched_at"]
    yahoo.answers = {"X": _bars(hours) * float("nan"), "Y": bars}
    model = Model(str(tmp_path), "", "1h", "1y", True)
    frames = model.getLatestDataFromYahooByYFinance(["X", "Y"], "1y", "1h")
    assert frames["X"]["Close"].tolist() == [100.0] * 29
    assert "Adj Close" not in model.source_bars["X"]
    # It was not refreshed, so the next market or run asks again.
    assert get_latest_dataframe("raw", key, RAW_CACHE_VERSION)[1]["fetched_at"] == saved_at


def test_full_refresh_fills_holes_and_keeps_what_yahoo_leaves_out(yahoo, monkeypatch):
    monkeypatch.setenv(DataPandasMVC.FULL_REFRESH_VARIABLE, "1")
    yahoo.save("HOLE", _bars(DAYS.delete(slice(10, 15))))
    yahoo.save("REFUSED", _bars(DAYS[:-1]))
    yahoo.save("OLDER", _bars(DAYS))
    yahoo.answers = {"HOLE": _bars(DAYS), "OLDER": _bars(DAYS[20:])}
    frames = yahoo.scan("HOLE", "REFUSED", "OLDER")
    assert len(frames["HOLE"]) == len(yahoo.saved("HOLE")) == len(DAYS)
    assert len(frames["REFUSED"]) == len(DAYS) - 1
    assert len(frames["OLDER"]) == len(DAYS)
    # Only the symbol left out is asked for again.
    assert yahoo.periods() == [["HOLE", "REFUSED", "OLDER"]] + [["REFUSED"]] * DataPandasMVC.MISSING_RETRIES


def test_history_download_writes_the_longest_lookback(yahoo, tmp_path, monkeypatch):
    assets = tmp_path / "assets.csv"
    assets.write_text("symbol,name\nX,x\nY,y\n")
    spec = pipeline._build_spec({
        "name": "T", "provider": "yahoo", "asset_list": str(assets),
        "data_dir": "data/x", "file_prefix": "T", "cloud_title": "t",
        "chikou_title": "t", "timeframes": ["1h", "d"],
    })
    monkeypatch.setattr(pipeline, "get_market", lambda name: spec)
    yahoo.answers = {"X": _bars(DAYS), "Y": _bars(DAYS)}
    assert history.download(["T"], ["1h", "d"], tmp_path / "out") == []
    assert [r["period"] for r in yahoo.requests] == ["730d", "max"]
    assert len(pd.read_parquet(tmp_path / "out/1d/T.parquet")) == 2 * len(DAYS)

    # Half of the symbols: the earlier file stays and the failure is reported.
    yahoo.answers = {"X": _bars(DAYS)}
    assert history.download(["T"], ["d"], tmp_path / "out") == ["T 1D"]
    assert len(pd.read_parquet(tmp_path / "out/1d/T.parquet")) == 2 * len(DAYS)
    manifest = history.build_manifest(tmp_path / "out", "latest")
    assert set(json.loads(manifest.read_text())["files"]) == {"1h/T.parquet", "1d/T.parquet"}
