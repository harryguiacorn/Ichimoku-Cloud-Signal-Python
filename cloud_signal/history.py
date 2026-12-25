"""Download the longest history each provider serves, apart from the scans.

    python -m cloud_signal.history --markets SPX500 --timeframes 1h d --out history

Writes ``<out>/<interval>/<file_prefix>.parquet`` in the shared bars' columns
(see ``shared_bars``) and ``<out>/manifest/latest.json``. The scans keep their
own shorter lookbacks and cache; nothing here changes them. A market with too
few symbols is not written, so an earlier good file stays.
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
import tempfile
from collections.abc import Iterable
from pathlib import Path

import pandas as pd

from cloud_signal import pipeline
from cloud_signal.mvc.core import DataPandasMVC
from cloud_signal.providers import FETCHERS, read_symbols
from cloud_signal.runners._bootstrap import ensure_repo_root, setup_runner_logging
from cloud_signal.shared_bars import build_manifest, write_shared_bars

logger = logging.getLogger(__name__)

# The longest lookback each provider takes. The README lists what that gives.
MAX_LOOKBACK = {
    "yahoo": {"1h": "730d", "d": "max", "w": "max", "m": "max"},
    "oanda": dict.fromkeys(["1h", "4h", "d", "w", "m"], "5000"),
    # Kraken's "monthly" bars cover 15 days and are not published.
    "kraken": dict.fromkeys(["1h", "4h", "d", "w"], "720"),
}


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


def download(
    markets: Iterable[str], timeframes: Iterable[str], out: Path
) -> list[str]:
    """Write the history files; returns the markets and timeframes that failed."""
    wanted = [key.lower() for key in timeframes]
    failed = []
    for name in markets:
        spec = pipeline.get_market(name)
        symbols = read_symbols(spec.asset_list)
        names = {symbol.replace("/", ""): symbol for symbol in symbols}
        for timeframe in spec.timeframes:
            lookback = MAX_LOOKBACK[spec.provider].get(timeframe.key)
            if timeframe.key not in wanted or lookback is None:
                continue
            started = pd.Timestamp.now(tz="UTC")
            if spec.provider == "yahoo":
                frames = download_yahoo(list(names), timeframe.interval, lookback)
            else:
                frames = FETCHERS[spec.provider](
                    symbols, timeframe.interval, lookback, str(out)
                )
            missing = sorted(names.keys() - frames.keys())
            if missing:
                logger.warning(
                    "%s %s: nothing for %s",
                    spec.name,
                    timeframe.label,
                    ", ".join(missing),
                )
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
                failed.append(f"{spec.name} {timeframe.label}")
    return failed


def cli(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--markets", nargs="+", required=True, help="e.g. SPX500 HSI")
    parser.add_argument("--timeframes", nargs="+", default=["1h", "d"])
    parser.add_argument("--out", type=Path, required=True, help="Folder to write to")
    args = parser.parse_args(argv)
    out = args.out.resolve()
    ensure_repo_root()
    setup_runner_logging("history")
    with tempfile.TemporaryDirectory() as cache:
        # The Oanda and Kraken clients cache answers: keep these out of the scans'.
        os.environ["CLOUD_SIGNAL_CACHE_DIR"] = cache
        failed = download(args.markets, args.timeframes, out)
    print(build_manifest(out, "latest") or "Nothing was downloaded")
    if failed:
        print(f"::error::Not written: {', '.join(failed)}", file=sys.stderr)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(cli())
