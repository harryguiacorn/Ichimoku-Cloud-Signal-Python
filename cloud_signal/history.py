"""Download the longest history each provider serves, apart from the scans.

    python -m cloud_signal.history --markets SPX500 --timeframes 1h d --out history

Writes ``<out>/<interval>/<file_prefix>.parquet`` in the shared bars' columns
(see ``shared_bars``) and ``<out>/manifest/latest.json``. The scans keep their
own shorter lookbacks and cache; nothing here changes them. A market with too
few symbols is not written, so an earlier good file stays.

Yahoo's answers change: bars it sent once can be missing later, and its hourly
bars reach back only about two years. ``--previous`` names a folder with the
earlier files, and the new ones then keep the closed bars that did not arrive
this time (see ``keep_earlier``).
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
import tempfile
from collections.abc import Iterable
from pathlib import Path

import numpy as np
import pandas as pd

from cloud_signal import pipeline
from cloud_signal.mvc.core import DataPandasMVC
from cloud_signal.providers import FETCHERS, read_symbols
from cloud_signal.runners._bootstrap import ensure_repo_root, setup_runner_logging
from cloud_signal.shared_bars import (
    INTERVALS,
    PRICE_COLUMNS,
    build_manifest,
    write_shared_bars,
)

logger = logging.getLogger(__name__)

# The longest lookback each provider takes. The README lists what that gives.
MAX_LOOKBACK = {
    "yahoo": {"1h": "730d", "d": "max", "w": "max", "m": "max"},
    "oanda": dict.fromkeys(["1h", "4h", "d", "w", "m"], "5000"),
    # Kraken's "monthly" bars cover 15 days and are not published.
    "kraken": dict.fromkeys(["1h", "4h", "d", "w"], "720"),
}

# Earlier bars are kept only if the prices both files have differ by one steady
# ratio: 1, or the split or dividend since. The two are never mixed otherwise.
MIN_COMMON_BARS = 5
RATIO_TOLERANCE = 1e-3
STEADY_SHARE = 0.8


def download_yahoo(symbols, interval: str, lookback: str) -> dict[str, pd.DataFrame]:
    model = DataPandasMVC.Model(interval=interval)
    frames = _with_bars(model.download_full(symbols, lookback, interval))
    if lookback.endswith("d"):
        # Yahoo refuses a period longer than the symbol has traded.
        newer = [symbol for symbol in symbols if symbol not in frames]
        if newer:
            frames |= _with_bars(model.download_full(newer, "max", interval))
    return {
        symbol: model._patched(symbol, interval, data)
        for symbol, data in frames.items()
    }


def _with_bars(frames) -> dict[str, pd.DataFrame]:
    return {
        symbol: DataPandasMVC._utc_index(data).dropna()
        for symbol, data in frames.items()
        if not DataPandasMVC._no_bars(data)
    }


def _steady_ratios(common: pd.DataFrame, column: str) -> pd.Series:
    """New price / earlier price of each symbol; symbols without one are left out."""
    ratio = common[column] / common[f"{column}_earlier"]
    ratio = ratio[np.isfinite(ratio) & (ratio > 0)]
    symbols = common.loc[ratio.index, "Symbol"]
    grouped = ratio.groupby(symbols)
    median = grouped.median()
    near = (ratio / symbols.map(median) - 1).abs() < RATIO_TOLERANCE
    steady = near.groupby(symbols).mean() >= STEADY_SHARE
    median = median[steady & (grouped.size() >= MIN_COMMON_BARS)]
    # Rounding is not a split: leave those prices exactly as they were.
    return median.where((median - 1).abs() > 1e-6, 1.0)


def _overlaps(earlier: pd.DataFrame, table: pd.DataFrame) -> pd.Series:
    """Which earlier bars share time with a new bar of the same symbol."""
    found = pd.Series(False, index=earlier.index)
    new_bars = dict(list(table.groupby("Symbol")))
    for symbol, bars in earlier.groupby("Symbol"):
        new = new_bars.get(symbol)
        if new is None:
            continue
        starts = pd.DatetimeIndex(new["Datetime"])
        ends = pd.DatetimeIndex(new["Bar End"])
        after = starts.searchsorted(pd.DatetimeIndex(bars["Datetime"]))
        next_start = starts[np.minimum(after, len(starts) - 1)]
        last_end = ends[np.maximum(after - 1, 0)]
        found.loc[bars.index] = (
            (after < len(starts)) & (next_start < pd.DatetimeIndex(bars["Bar End"]))
        ) | ((after > 0) & (last_end > pd.DatetimeIndex(bars["Datetime"])))
    return found


def keep_earlier(
    table: pd.DataFrame, earlier: pd.DataFrame, symbols: Iterable[str], label: str = ""
) -> pd.DataFrame:
    """``table`` with the closed bars of ``earlier`` that it does not have.

    A bar in both files is taken from ``table``. Earlier bars follow a split or
    dividend since. A symbol that sent nothing this time keeps all its bars; one
    no longer in ``symbols`` (the market's list) is dropped.
    """
    table = table.astype({"Symbol": str})
    earlier = earlier.astype({"Symbol": str})
    earlier = earlier[earlier["Closed"] & earlier["Symbol"].isin(set(symbols))]
    key = ["Symbol", "Datetime"]
    common = table.merge(
        earlier[[*key, "Close", "Adj Close"]], on=key, suffixes=("", "_earlier")
    )
    is_new = pd.MultiIndex.from_frame(earlier[key]).isin(
        pd.MultiIndex.from_frame(table[key])
    )
    lost = earlier[~is_new].reset_index(drop=True)
    lost = lost[~_overlaps(lost, table)]
    if lost.empty:
        return table

    price = _steady_ratios(common, "Close")
    adjusted = _steady_ratios(common, "Adj Close")
    absent = set(lost["Symbol"]) - set(table["Symbol"])
    usable = (set(price.index) & set(adjusted.index)) | absent
    refused = lost[~lost["Symbol"].isin(usable)]
    if not refused.empty:
        logger.warning(
            "%s: %d earlier bars not kept, their prices do not match the new ones: %s",
            label,
            len(refused),
            ", ".join(sorted(refused["Symbol"].unique())),
        )
    lost = lost[lost["Symbol"].isin(usable)].copy()
    if lost.empty:
        return table
    price_ratio = lost["Symbol"].map(price).fillna(1.0)
    for column in ("Open", "High", "Low", "Close"):
        lost[column] *= price_ratio
    lost["Volume"] /= price_ratio
    lost["Adj Close"] *= lost["Symbol"].map(adjusted).fillna(1.0)
    logger.info(
        "%s: kept %d earlier bars of %d symbols; no new bars at all for %s",
        label,
        len(lost),
        lost["Symbol"].nunique(),
        ", ".join(sorted(absent)) or "none",
    )
    return pd.concat([table, lost[table.columns]]).sort_values(key, ignore_index=True)


def _keep_earlier_file(path: Path, previous: Path, symbols, label: str) -> None:
    """Add the earlier file's bars to the one just written, if there is one.

    An earlier file that cannot be read raises: overwriting it would lose bars.
    """
    if not previous.is_file():
        return
    earlier = pd.read_parquet(previous)
    try:
        table = keep_earlier(pd.read_parquet(path), earlier, symbols, label)
    except Exception:
        path.unlink()
        raise
    table["Symbol"] = table["Symbol"].astype("category")
    table[PRICE_COLUMNS] = table[PRICE_COLUMNS].astype("float64")
    table.to_parquet(path, index=False, compression="zstd")


def _wanted(markets: Iterable[str], timeframes: Iterable[str]):
    keys = [key.lower() for key in timeframes]
    for name in markets:
        spec = pipeline.get_market(name)
        for timeframe in spec.timeframes:
            lookback = MAX_LOOKBACK[spec.provider].get(timeframe.key)
            if timeframe.key in keys and lookback is not None:
                yield spec, timeframe, lookback


def file_names(markets: Iterable[str], timeframes: Iterable[str]) -> list[str]:
    """The files ``download`` writes, relative to its folder."""
    return [
        f"{INTERVALS[timeframe.key]}/{spec.file_prefix}.parquet"
        for spec, timeframe, _ in _wanted(markets, timeframes)
    ]


def download(
    markets: Iterable[str],
    timeframes: Iterable[str],
    out: Path,
    previous: Path | None = None,
) -> list[str]:
    """Write the history files; returns the markets and timeframes that failed."""
    failed = []
    for spec, timeframe, lookback in _wanted(markets, timeframes):
        symbols = read_symbols(spec.asset_list)
        names = {symbol.replace("/", ""): symbol for symbol in symbols}
        label = f"{spec.name} {timeframe.label}"
        started = pd.Timestamp.now(tz="UTC")
        if spec.provider == "yahoo":
            frames = download_yahoo(list(names), timeframe.interval, lookback)
        else:
            frames = FETCHERS[spec.provider](
                symbols, timeframe.interval, lookback, str(out)
            )
        missing = sorted(names.keys() - frames.keys())
        if missing:
            logger.warning("%s: nothing for %s", label, ", ".join(missing))
        path = write_shared_bars(
            spec,
            timeframe,
            frames,
            dict.fromkeys(frames, started),
            names=names,
            coverage=len(frames) / len(names) if names else 0.0,
            root=out,
        )
        if path is None:
            failed.append(label)
        elif previous is not None:
            _keep_earlier_file(
                path, previous / path.relative_to(out), names.values(), label
            )
    return failed


def cli(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--markets", nargs="+", required=True, help="e.g. SPX500 HSI")
    parser.add_argument("--timeframes", nargs="+", default=["1h", "d"])
    parser.add_argument("--out", type=Path, help="Folder to write to")
    parser.add_argument(
        "--previous", type=Path, help="Folder with the earlier files, to keep their bars"
    )
    parser.add_argument(
        "--list-files", action="store_true", help="Only print the files it would write"
    )
    args = parser.parse_args(argv)
    if args.out is None and not args.list_files:
        parser.error("--out is required")
    out = args.out.resolve() if args.out else None
    previous = args.previous.resolve() if args.previous else None
    if previous is not None and previous == out:
        parser.error("--previous and --out must be different folders")
    ensure_repo_root()
    if args.list_files:
        print("\n".join(file_names(args.markets, args.timeframes)))
        return 0
    setup_runner_logging("history")
    with tempfile.TemporaryDirectory() as cache:
        # The Oanda and Kraken clients cache answers: keep these out of the scans'.
        os.environ["CLOUD_SIGNAL_CACHE_DIR"] = cache
        failed = download(args.markets, args.timeframes, out, previous)
    print(build_manifest(out, "latest") or "Nothing was downloaded")
    if failed:
        print(f"::error::Not written: {', '.join(failed)}", file=sys.stderr)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(cli())
