"""Multi-timeframe TKx score table for a market."""

from cloud_signal.mvc.core._timeframe_merger import (
    TimeframeMergerControl,
    TimeframeMergerModel,
    View,
)


class Model(TimeframeMergerModel):
    label = "TKx"
    include_close = False


class Control(TimeframeMergerControl):
    pass


__all__ = ["Control", "Model", "View"]
