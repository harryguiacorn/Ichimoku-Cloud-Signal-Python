"""Merge one signal's per-timeframe tables into a multi-timeframe score table.

For each timeframe the score is direction x consecutive count; the score sum
adds the timeframe scores. Used by the Cloud and TK Cross mergers.
"""

from __future__ import annotations

import logging
from pathlib import Path

import pandas as pd

logger = logging.getLogger(__name__)


def read_timeframe_table(path) -> pd.DataFrame | None:
    """One timeframe's table without its date column, or None if absent/empty."""
    if not Path(path).is_file():
        return None
    frame = pd.read_csv(path)
    if frame.empty:
        return None
    return frame.drop(columns=[c for c in ("Date", "Datetime") if c in frame.columns])


def merge_timeframe_tables(frames: list[pd.DataFrame], label: str) -> pd.DataFrame:
    """Join timeframe tables on Symbol, keeping symbols present in all of them.

    Shared by the Cloud, TK Cross and Chikou mergers, so a market's pages
    always list the same symbols. Name and Close come from the first
    (shortest) timeframe, so every page shows the same latest price.
    """
    if not frames:
        return pd.DataFrame()
    combined = frames[0]
    everyone = set(combined["Symbol"])
    for frame in frames[1:]:
        everyone |= set(frame["Symbol"])
        frame = frame.drop(columns=["Name", "Close"], errors="ignore")
        combined = pd.merge(combined, frame, on="Symbol", how="inner")
    left_out = sorted(everyone - set(combined["Symbol"]))
    if left_out:
        logger.warning(
            "%s merge left out symbols missing on some timeframe: %s",
            label,
            ", ".join(map(str, left_out)),
        )
    lead = [c for c in ("Symbol", "Name", "Close") if c in combined.columns]
    combined = combined[lead + [c for c in combined.columns if c not in lead]]
    logger.info("Merged %s timeframes into %s rows", label, len(combined))
    return combined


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
        frames = [frame for frame in (read_timeframe_table(p) for p in self.outputPathList) if frame is not None]
        return merge_timeframe_tables(frames, self.label)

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
