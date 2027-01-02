"""Shared flow for per-symbol signal processors (Cloud, TK Cross, Chikou).

Each processor takes a symbol's Ichimoku frame in memory, adds its signal
columns and records the latest row for the aggregators. Subclasses only describe their columns and how to compute them.
"""

from __future__ import annotations

from pathlib import Path

import pandas as pd

from cloud_signal.mvc.core._csv_utils import write_signal_outputs

DATE_COLUMNS = ("Datetime", "Date")


def resolve_date_column(
    data: pd.DataFrame, use_datetime_format: bool | None = None
) -> str:
    """Pick the date column: the one requested, or whichever the data has."""
    if use_datetime_format is None:
        for column in DATE_COLUMNS:
            if column in data.columns:
                return column
        raise ValueError(
            "Input DataFrame must include a 'Datetime' or 'Date' column"
        )
    column = "Datetime" if use_datetime_format else "Date"
    if column not in data.columns:
        raise ValueError(f"Input DataFrame must include a {column!r} column")
    return column


def prepare_signal_frame(
    data: pd.DataFrame, use_datetime_format: bool | None = None
) -> pd.DataFrame:
    """A copy of ``data`` indexed by its date column, ready for every processor."""
    date_column = resolve_date_column(data, use_datetime_format)
    indexed = data.copy()
    indexed.index = indexed[date_column]
    return indexed


class SignalProcessor:
    signal: str = ""
    output_suffix: str = ""
    signal_columns: tuple[str, ...] = ()
    int_columns: tuple[str, ...] = ()
    output_columns: tuple[str, ...] = ()

    def __init__(self, symbol, csvPath, use_datetime_format=None):
        self.symbol = symbol
        self.csvPath = str(csvPath)
        self.use_datetime_format = use_datetime_format

    def compute(self, data: pd.DataFrame) -> dict:
        raise NotImplementedError

    @property
    def output_path(self) -> str:
        return str(Path(self.csvPath) / f"{self.symbol}{self.output_suffix}")

    def process_dataframe(self, data: pd.DataFrame) -> pd.DataFrame:
        date_column = resolve_date_column(data, self.use_datetime_format)
        if data.index.name != date_column:
            data = prepare_signal_frame(data, date_column == "Datetime")
        else:
            data = data.copy()

        for column, values in self.compute(data).items():
            data[column] = values
        for column in self.int_columns:
            data[column] = data[column].astype("int64")
        self.write_outputs(data)
        return data

    def write_outputs(self, data: pd.DataFrame) -> None:
        """Record the signal of a processed frame (or its last rows) for the market."""
        date_column = resolve_date_column(data, self.use_datetime_format)
        write_signal_outputs(
            data, [date_column, *self.output_columns], self.output_path
        )


class SignalControl:
    """Binds a processor class to a data directory for a whole market."""

    processor_class: type[SignalProcessor] = SignalProcessor

    def __init__(self, model, view=None):
        self.model = model
        self.view = view

    def process_dataframe(self, symbol, data):
        processor = self.processor_class(
            symbol, self.model.csvPath, self.model.use_datetime_format
        )
        return processor.process_dataframe(data)


class SignalModel:
    def __init__(self, csvPath, assetListPath=None, use_datetime_format=None):
        self.csvPath = csvPath
        self.assetListPath = assetListPath
        self.use_datetime_format = use_datetime_format


class View:
    pass
