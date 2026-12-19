"""Merge one signal's per-timeframe tables into a multi-timeframe score table.

For each timeframe the score is direction x consecutive count; the score sum
adds the timeframe scores. Used by the Cloud and TK Cross mergers.
"""

from __future__ import annotations

import logging
from pathlib import Path

import pandas as pd

logger = logging.getLogger(__name__)


class TimeframeMergerModel:
    label = ""            # "Cloud" or "TKx"
    include_close = False

    def __init__(
        self,
        outputPathList=None,
        outputMergePath="",
        list_direction_count_names=None,
        list_score_names=None,
    ) -> None:
        self.outputPathList = list(outputPathList or [])
        self.outputMergePath = outputMergePath
        self.list_direction_count_names = list(list_direction_count_names or [])
        self.list_score_names = list(list_score_names or [])

    @property
    def sum_column(self) -> str:
        return f"{self.label} Score Sum"

    def merge(self) -> pd.DataFrame:
        combined = pd.DataFrame()
        for path in self.outputPathList:
            if not Path(path).is_file():
                continue
            frame = pd.read_csv(path)
            if frame.empty:
                continue
            frame = frame.drop(
                columns=[c for c in ("Date", "Datetime") if c in frame.columns]
            )
            if combined.empty:
                # The first (shortest) timeframe supplies the Close column.
                combined = frame
                continue
            frame = frame.drop(columns=["Close"], errors="ignore")
            combined = pd.merge(combined, frame, on=["Symbol", "Name"])
        logger.info(
            "Merged %s timeframes into %s rows", self.label, len(combined)
        )
        return combined

    def create_score_columns(self, df: pd.DataFrame) -> pd.DataFrame:
        for (direction, count), score in zip(
            self.list_direction_count_names, self.list_score_names
        ):
            if {direction, count}.issubset(df.columns):
                df[score] = df[direction] * df[count]
            else:
                logger.warning(
                    "Columns missing for %s: %s", score, [direction, count]
                )
        return df

    def create_sum_column(self, df: pd.DataFrame) -> pd.DataFrame:
        total = 0
        for name in self.list_score_names:
            if name in df.columns:
                total = total + df[name]
        df[self.sum_column] = total
        return df

    def saveData(self, df: pd.DataFrame) -> pd.DataFrame:
        if self.sum_column in df:
            df = df.sort_values(by=[self.sum_column], ascending=False)
        lead = ["Symbol", "Name"] + (["Close"] if self.include_close else [])
        columns = lead + [c for c in df.columns if c in self.list_score_names]
        df = df[columns]
        Path(self.outputMergePath).parent.mkdir(parents=True, exist_ok=True)
        df.to_csv(self.outputMergePath, index=False)
        logger.info("Saved %s", self.outputMergePath)
        return df


class TimeframeMergerControl:
    def __init__(self, model, view=None) -> None:
        self.model = model
        self.view = view

    def main(self) -> pd.DataFrame:
        df = self.model.merge()
        df = self.model.create_score_columns(df)
        df = self.model.create_sum_column(df)
        return self.model.saveData(df)


class View:
    pass
