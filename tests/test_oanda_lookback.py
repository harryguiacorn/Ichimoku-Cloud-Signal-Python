"""Regression: Oanda 4H scores were always 0 because only 10 H4 candles were
fetched, which is too few for Ichimoku (Senkou B needs 52 bars, shifted 26),
so every cloud/TKx value was NaN and the signal direction defaulted to 0."""

import numpy as np
import pandas as pd
import pytest
from tapy import Indicators

from cloud_signal.pipeline import get_market
from cloud_signal.providers import PROVIDER_TIMEFRAMES

# Senkou Span B period (52) + forward displacement (26)
MIN_ICHIMOKU_BARS = 52 + 26


@pytest.fixture
def requested():
    spec = get_market("Oanda")
    return {
        timeframe.interval: (spec.data_path(timeframe), timeframe.lookback)
        for timeframe in spec.timeframes
    }


def test_every_oanda_timeframe_is_fetched(requested):
    assert set(requested) == {"H1", "H4", "D", "W", "M"}
    assert requested["H4"][0] == "data/oanda/4h/"


@pytest.mark.parametrize("interval", ["H1", "H4", "D", "W", "M"])
def test_oanda_lookback_is_long_enough_for_ichimoku(requested, interval):
    lookback = int(requested[interval][1])
    assert lookback >= MIN_ICHIMOKU_BARS


@pytest.mark.parametrize("provider", ["oanda", "kraken"])
def test_counted_lookbacks_are_long_enough_for_ichimoku(provider):
    for interval, lookback in PROVIDER_TIMEFRAMES[provider].values():
        assert int(lookback) >= MIN_ICHIMOKU_BARS, (provider, interval)


def _candles(n):
    close = 1.1 + np.cumsum(np.full(n, 0.001))
    return pd.DataFrame(
        {
            "Datetime": pd.date_range("2026-01-01", periods=n, freq="4h"),
            "Open": close - 0.0005,
            "High": close + 0.001,
            "Low": close - 0.001,
            "Close": close,
        }
    )


def _last_cloud(n):
    ind = Indicators(_candles(n))
    ind.ichimoku_kinko_hyo()
    cols = ["tenkan_sen", "kijun_sen", "senkou_span_a", "senkou_span_b"]
    return ind.df[cols].iloc[-1]


def test_h4_lookback_produces_a_cloud_on_the_latest_bar(requested):
    assert _last_cloud(int(requested["H4"][1])).notna().all()


def test_ten_candles_cannot_produce_a_cloud():
    assert _last_cloud(10)[["senkou_span_a", "senkou_span_b"]].isna().all()
