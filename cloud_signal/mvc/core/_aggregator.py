"""Combine each symbol's latest Cloud or TK Cross signal into one table."""

from __future__ import annotations

import logging
from pathlib import Path

import pandas as pd

from cloud_signal.mvc.core._csv_utils import read_latest_signal_data

logger = logging.getLogger(__name__)


def read_asset_list(path, column="symbol", only=None) -> pd.DataFrame:
    """Asset list with clean symbols: no blanks, NaNs, slashes or repeats.

    A repeated symbol would otherwise be multiplied by every timeframe merge.
    ``only`` limits the list to these (slash-free) symbols.
    """
    assets = pd.read_csv(path).dropna(subset=[column])
    assets[column] = (
        assets[column]
        .astype(str)
        .str.replace("/", "", regex=False)
        .str.strip()
    )
    valid = assets[column].ne("") & ~assets[column].str.lower().str.startswith(
        "nan"
    )
    if only is not None:
        valid &= assets[column].isin(list(only))
    return assets[valid].drop_duplicates(subset=[column])


class LatestSignalAggregatorModel:
    """Latest-row table for one signal and timeframe of a market."""

    signal = ""          # latest-signal store key, e.g. "cloud"
    file_suffix = ""     # per-symbol suffix, e.g. "_cloudCount"
    label = ""           # column label, e.g. "Cloud"
    include_close = False

    def __init__(
        self,
        csvPath="data/",
        assetListPath="",
        outputPath="",
        assetClassName="",
        csvColumnPrefix="",
        use_datetime_format=False,
        symbols=None,
    ):
        """symbols: those scanned in this run; None takes every stored signal."""
        self.csvPath = csvPath
        self.assetListPath = assetListPath
        self.outputPath = outputPath
        self.assetClassName = assetClassName
        self.csvColumnPrefix = csvColumnPrefix
        self.use_datetime_format = use_datetime_format
        self.symbols = symbols
        self.resultList = None
        self.resultDataFrame = None

    @property
    def date_column(self) -> str:
        return "Datetime" if self.use_datetime_format else "Date"

    @property
    def count_column(self) -> str:
        return f"{self.csvColumnPrefix} {self.label} Count"

    def getColumns(self) -> list[str]:
        columns = [self.date_column, "Symbol", "Name"]
        if self.include_close:
            columns.append("Close")
        return columns + [
            f"{self.csvColumnPrefix} {self.label} Direction",
            self.count_column,
        ]

    def getData(self) -> list[list]:
        assets = read_asset_list(self.assetListPath, only=self.symbols)
        names = dict(zip(assets["symbol"], assets["name"]))
        latest_by_symbol = read_latest_signal_data(
            assets["symbol"].tolist(), self.csvPath, self.file_suffix, self.signal
        )
        rows = []
        for symbol, data in latest_by_symbol.items():
            if data.empty:
                logger.info("%s %s value empty", symbol, self.label)
                continue
            latest = data.iloc[-1]
            date_column = self.date_column
            if date_column not in data.columns:
                date_column = "Date" if date_column == "Datetime" else "Datetime"
            try:
                row = [latest[date_column], symbol, names[symbol]]
                if self.include_close:
                    row.append(latest["Close"])
                row += [
                    latest[f"{self.label} Signal"],
                    latest[f"{self.label} Signal Count"],
                ]
            except KeyError as error:
                logger.warning(
                    "Skipping %s: missing %s column %s",
                    symbol,
                    self.label,
                    error.args,
                )
                continue
            rows.append(row)
        self.resultList = rows
        return rows

    def exportResult(self, rows) -> pd.DataFrame:
        result = pd.DataFrame(rows, columns=self.getColumns())
        result = result.sort_values(by=[self.count_column])
        output_dir = Path(self.outputPath)
        output_dir.mkdir(parents=True, exist_ok=True)
        result.to_csv(
            output_dir / (self.assetClassName.replace(" ", "") + ".csv"),
            index=False,
        )
        self.resultDataFrame = result
        return result


class LatestSignalAggregatorControl:
    def __init__(self, model, view=None):
        self.model = model
        self.view = view

    def main(self) -> pd.DataFrame:
        logger.info(
            "Aggregating latest %s signals from %s",
            self.model.label,
            self.model.csvPath,
        )
        result = self.model.exportResult(self.model.getData())
        logger.info(
            "Aggregator %s.csv written (%d symbols)",
            self.model.assetClassName,
            len(result),
        )
        return result


class View:
    pass
