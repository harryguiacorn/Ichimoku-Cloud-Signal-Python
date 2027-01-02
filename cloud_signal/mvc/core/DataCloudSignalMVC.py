"""Cloud signal: is the close above (+1), below (-1) or inside (0) the cloud,
and for how many consecutive bars."""

import numpy as np
import pandas as pd

from cloud_signal.mvc.core._signal_base import (
    SignalControl,
    SignalModel,
    SignalProcessor,
    View,
)


class DataCloudSignal(SignalProcessor):
    signal = "cloud"
    output_suffix = "_cloudCount.csv"
    signal_columns = ("Cloud Signal", "Cloud Signal Count")
    int_columns = ("Cloud Signal", "Cloud Signal Count")
    output_columns = ("Close", "Cloud Signal", "Cloud Signal Count")

    def compute(self, data):
        direction = self.getCloudDirection(
            data["Close"], data["senkou_span_a"], data["senkou_span_b"]
        )
        return {
            "Cloud Signal": direction,
            "Cloud Signal Count": self.getCloudSignalCount(direction),
        }

    @staticmethod
    def getCloudSignalCount(cloud_directions):
        directions = np.asarray(cloud_directions)
        valid = ~pd.isna(directions)
        counts = np.full(len(directions), np.nan, dtype=float)
        valid_positions = np.flatnonzero(valid)
        valid_directions = directions[valid]
        if valid_directions.size == 0:
            return counts.tolist()

        positions = np.arange(valid_directions.size)
        breaks = np.ones(valid_directions.size, dtype=bool)
        breaks[1:] = (
            (valid_directions[1:] != valid_directions[:-1])
            | (valid_directions[1:] == 0)
        )
        starts = np.maximum.accumulate(np.where(breaks, positions, 0))
        gaps = np.zeros(valid_directions.size, dtype=bool)
        if valid_directions.size > 1:
            gaps[1:] = (
                (valid_directions[1:] == valid_directions[:-1])
                & (valid_directions[1:] != 0)
                & ((valid_positions[1:] - valid_positions[:-1]) > 1)
            )
        cumulative_gaps = np.cumsum(gaps)
        gap_counts_at_start = np.maximum.accumulate(
            np.where(breaks, cumulative_gaps, 0)
        )
        nan_counts = cumulative_gaps > gap_counts_at_start
        valid_counts = np.where(
            valid_directions == 0,
            0,
            np.where(nan_counts, np.nan, positions - starts + 1),
        )
        counts[valid] = valid_counts
        return counts.tolist()

    @staticmethod
    def getCloudDirection(close, senkou_span_a, senkou_span_b):
        close = np.asarray(close, dtype=float)
        span_a = np.asarray(senkou_span_a, dtype=float)
        span_b = np.asarray(senkou_span_b, dtype=float)
        valid = ~np.isnan(span_a) & ~np.isnan(span_b)
        above = valid & (close > span_a) & (close > span_b)
        below = valid & (close < span_a) & (close < span_b)
        return np.select([above, below], [1, -1], default=0).tolist()


class Model(SignalModel):
    pass


class Control(SignalControl):
    processor_class = DataCloudSignal


__all__ = ["Control", "DataCloudSignal", "Model", "View"]
