"""Chikou signal: close above the high (+1) or below the low (-1) of 26 bars
ago, with a signed streak count that holds through neutral bars."""

import numpy as np
import pandas as pd

from cloud_signal.mvc.core._signal_base import (
    SignalControl,
    SignalModel,
    SignalProcessor,
    View,
)


class DataChikouSignal(SignalProcessor):
    signal = "chikou"
    output_suffix = "_chikouCount.csv"
    signal_columns = ("Chikou Signal", "Chikou Signal Count", "Chikou State")
    int_columns = ("Chikou Signal", "Chikou Signal Count")
    output_columns = (
        "Close",
        "Chikou Signal",
        "Chikou Signal Count",
        "Chikou State",
    )

    def compute(self, data):
        signal = self.getChikouSignal(data["Close"], data["High"], data["Low"])
        counts, states = self.getChikouState(signal)
        return {
            "Chikou Signal": signal,
            "Chikou Signal Count": counts,
            "Chikou State": states,
        }

    @staticmethod
    def getChikouSignal(close, high, low, kijun_period=26):
        close_values = np.asarray(close, dtype=float)
        high_values = np.asarray(high, dtype=float)
        low_values = np.asarray(low, dtype=float)
        signal = np.zeros(len(close_values), dtype="int64")
        if len(close_values) > kijun_period:
            current_close = close_values[kijun_period:]
            historical_high = high_values[:-kijun_period]
            historical_low = low_values[:-kijun_period]
            signal[kijun_period:] = np.where(
                current_close > historical_high,
                1,
                np.where(current_close < historical_low, -1, 0),
            )
        return signal.tolist()

    @staticmethod
    def getChikouState(signals):
        signal_series = pd.Series(signals).fillna(0)
        active = signal_series.isin([1, -1]).to_numpy()
        signal_values = np.where(
            active,
            pd.to_numeric(signal_series, errors="coerce").to_numpy(
                dtype=float, na_value=np.nan
            ),
            0,
        ).astype("int64")
        directions = (
            pd.Series(signal_values)
            .where(signal_values != 0)
            .ffill()
            .fillna(0)
            .to_numpy(dtype="int64")
        )
        positions = np.arange(len(directions))
        previous = np.r_[0, directions[:-1]]
        changed = (directions != 0) & (directions != previous)
        starts = np.maximum.accumulate(np.where(changed, positions, 0))
        periods = np.where(directions == 0, 0, positions - starts + 1)
        counts = (periods * directions).tolist()
        states = np.select(
            [directions == 1, directions == -1],
            ["above chikou", "below chikou"],
            default="neutral chikou",
        ).tolist()
        return counts, states

    @staticmethod
    def getChikouStateLabel(direction):
        return {
            1: "above chikou",
            -1: "below chikou",
        }.get(direction, "neutral chikou")


class Model(SignalModel):
    pass


class Control(SignalControl):
    processor_class = DataChikouSignal


__all__ = ["Control", "DataChikouSignal", "Model", "View"]
