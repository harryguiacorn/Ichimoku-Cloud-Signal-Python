"""Oanda and Kraken download several symbols at once; the Lab's fast index."""

import threading
import time
from datetime import UTC, datetime
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from cloud_signal import lab, providers
from cloud_signal.mvc.core.kraken.DataKrakenAPI import KrakenAPIError


def test_oanda_keeps_order_times_and_the_other_symbols(monkeypatch, tmp_path):
    hours = {"C_USD": 3, "A_USD": 1, "B_USD": 2}
    threads = set()

    class Api:
        def get_oanda_data(self, symbol, lookback, interval):
            threads.add(threading.get_ident())
            time.sleep(0.02 * hours.get(symbol, 1))  # the first finishes last
            if symbol == "BAD":
                raise RuntimeError("no such instrument")
            self.fetched_at = datetime(2026, 12, 1, hours[symbol], tzinfo=UTC)
            return symbol

        def candles_to_frame(self, payload):
            return pd.DataFrame({"Close": [float(hours[payload])]})

    monkeypatch.setattr(providers, "DataOandaAPI", Api)
    frames = providers.fetch_oanda(["C_USD", "BAD", "A_USD", "B_USD"], "H1", 300, str(tmp_path))

    assert list(frames) == ["C_USD", "A_USD", "B_USD"]
    assert len(threads) > 1
    for symbol, frame in frames.items():
        assert frame["Close"].tolist() == [hours[symbol]]
        assert frame.attrs["fetched_at"] == f"2026-12-01T0{hours[symbol]}:00:00+00:00"


@pytest.mark.parametrize("answer", ["error", "status"])
@pytest.mark.parametrize("refusals, arrives", [(1, True), (99, False)])
def test_kraken_asks_again_when_rate_limited(monkeypatch, tmp_path, answer, refusals, arrives):
    calls, waits = [], []

    class Controller:
        def __init__(self, model, view):
            self.model = model

        def run(self):
            calls.append(1)
            if len(calls) <= refusals:
                if answer == "error":
                    raise KrakenAPIError("Kraken rejected X: EGeneral:Too many requests")
                self.model.response = SimpleNamespace(status_code=429)
                return
            self.model.df = pd.DataFrame({"Close": [1.0]})

    monkeypatch.setattr(providers, "KrakenController", Controller)
    monkeypatch.setattr(providers.time, "sleep", waits.append)
    frames = providers.fetch_kraken(["BTC/USD"], "60", 720, str(tmp_path))

    assert list(frames) == (["BTCUSD"] if arrives else [])
    assert len(waits) == (1 if arrives else providers.KRAKEN_LIMIT_RETRIES)


def test_lab_index_matches_session_by_session_returns():
    rng = np.random.default_rng(3)
    dates = pd.bdate_range("2026-01-01", periods=60).strftime("%Y-%m-%d")
    prices = pd.DataFrame(
        100 * np.exp(np.cumsum(rng.normal(0, 0.02, (60, 8)), axis=0)), index=dates
    ).mask(rng.random((60, 8)) < 0.1)
    prices.iloc[20] = np.nan  # a session without any price
    prices.iloc[40, 0] *= 50  # a move too large to be real
    history = {"dates": list(dates[10:]), "series": {"index": [100.0] + [None] * 49}}

    lab.rebuild_from_prices(history, prices)

    level, expected = 100.0, [100.0]
    for prev, cur in zip(dates[10:], dates[11:]):
        level *= 1 + (lab.equal_weight_return(prices.loc[prev], prices.loc[cur]) or 0.0)
        expected.append(level)
    assert history["series"]["index"] == pytest.approx(expected, abs=0.00051)
