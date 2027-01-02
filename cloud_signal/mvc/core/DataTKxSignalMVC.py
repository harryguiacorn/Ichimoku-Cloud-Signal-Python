"""TK Cross signal: Tenkan-sen above (+1) or below (-1) Kijun-sen, and for how
many consecutive bars."""

import numpy as np
import pandas as pd

from cloud_signal.mvc.core._signal_base import (
    SignalControl,
    SignalModel,
    SignalProcessor,
    View,
)


class DataTKxSignal(SignalProcessor):
    signal = "tkx"
    output_suffix = "_tkxCount.csv"
    signal_columns = ("TKx Signal", "TKx Signal Count")
    int_columns = ("TKx Signal", "TKx Signal Count")
    output_columns = ("TKx Signal", "TKx Signal Count")

    def compute(self, data):
        direction = self.getTKxDirection(data["tenkan_sen"], data["kijun_sen"])
        return {
            "TKx Signal": direction,
            "TKx Signal Count": self.getTKxSignalCount(direction),
        }

    @staticmethod
    def getTKxSignalCount(tkx_directions):
        directions = pd.to_numeric(
            pd.Series(tkx_directions), errors="coerce"
        ).to_numpy(dtype=float, na_value=np.nan)
        valid = ~np.isnan(directions)
        counts = np.zeros(len(directions), dtype=np.int64)
        positions = np.flatnonzero(valid)
        if positions.size == 0:
            return counts.tolist()

        valid_directions = directions[valid]
        compact_positions = np.arange(valid_directions.size)
        breaks = np.zeros(valid_directions.size, dtype=bool)
        breaks[0] = True
        if valid_directions.size > 1:
            breaks[1:] = (
                (valid_directions[1:] != valid_directions[:-1])
                | (positions[1:] - positions[:-1] > 1)
            )
        starts = np.maximum.accumulate(np.where(breaks, compact_positions, 0))
        offsets = np.where(starts == 0, 0, 1)
        valid_counts = np.where(
            valid_directions == 0,
            0,
            compact_positions - starts + offsets,
        )
        counts[positions] = valid_counts
        return counts.tolist()

    @staticmethod
    def getTKxDirection(tenkan, kijun):
        tenkan = np.asarray(tenkan, dtype=float)
        kijun = np.asarray(kijun, dtype=float)
        valid = ~np.isnan(tenkan) & ~np.isnan(kijun)
        updates = np.full(len(kijun), np.nan)
        updates[valid & (tenkan > kijun)] = 1
        updates[valid & (tenkan < kijun)] = -1
        direction = (
            pd.Series(updates).ffill().fillna(0).to_numpy(dtype="int64")
        )
        return np.where(valid, direction, 0).tolist()


class Model(SignalModel):
    pass


class Control(SignalControl):
    processor_class = DataTKxSignal


__all__ = ["Control", "DataTKxSignal", "Model", "View"]
