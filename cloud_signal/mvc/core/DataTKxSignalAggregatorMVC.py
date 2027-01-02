"""Latest TK Cross signal of every symbol in a market, for one timeframe."""

from cloud_signal.mvc.core._aggregator import (
    LatestSignalAggregatorControl,
    LatestSignalAggregatorModel,
    View,
)


class Model(LatestSignalAggregatorModel):
    signal = "tkx"
    file_suffix = "_tkxCount"
    label = "TKx"
    include_close = False


class Control(LatestSignalAggregatorControl):
    pass


__all__ = ["Control", "Model", "View"]
