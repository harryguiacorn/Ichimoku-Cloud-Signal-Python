"""Latest Cloud signal of every symbol in a market, for one timeframe."""

from cloud_signal.mvc.core._aggregator import (
    LatestSignalAggregatorControl,
    LatestSignalAggregatorModel,
    View,
)


class Model(LatestSignalAggregatorModel):
    signal = "cloud"
    file_suffix = "_cloudCount"
    label = "Cloud"
    include_close = True


class Control(LatestSignalAggregatorControl):
    pass


__all__ = ["Control", "Model", "View"]
