"""Multi-timeframe Cloud score table for a market."""

from cloud_signal.mvc.core._timeframe_merger import (
    TimeframeMergerControl,
    TimeframeMergerModel,
    View,
)


class Model(TimeframeMergerModel):
    label = "Cloud"
    include_close = True


class Control(TimeframeMergerControl):
    pass


__all__ = ["Control", "Model", "View"]
