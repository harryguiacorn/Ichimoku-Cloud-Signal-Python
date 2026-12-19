"""Run one market scan from config/markets.toml.

    python -m cloud_signal.runners.run_market --market SPX500
    python -m cloud_signal.runners.run_market --market SPX500 --timeframes 1h d

A partial timeframe selection refreshes only those timeframes' tables and
skips the multi-timeframe merges, so they never mix in stale files. With
--merge it rebuilds the merged tables and pages anyway, reusing the other
timeframes' last tables (the hourly runs):

    python -m cloud_signal.runners.run_market --market SPX500 --timeframes 1h --merge
"""

from __future__ import annotations

import argparse
import logging
import sys
from collections.abc import Iterable
from time import perf_counter

from cloud_signal import pipeline
from cloud_signal.cache import log_cache_metrics
from cloud_signal.runners._bootstrap import (
    ensure_repo_root,
    record_runner_time,
    setup_runner_logging,
)

logger = logging.getLogger(__name__)


def run_market(
    name: str,
    timeframes: Iterable[str] | None = None,
    *,
    update_symbols: bool = True,
    merge: bool = False,
):
    spec = pipeline.get_market(name)
    started_at = perf_counter()
    try:
        return pipeline.run(
            spec, timeframes, update_symbols=update_symbols, merge=merge
        )
    finally:
        elapsed = perf_counter() - started_at
        record_runner_time(spec.name, elapsed)
        logger.info("Market %s finished in %.2f seconds", spec.name, elapsed)
        log_cache_metrics()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run a configured market scan.")
    parser.add_argument("--market", required=True, help="Market name, e.g. FTSE250")
    parser.add_argument(
        "--timeframes",
        nargs="+",
        help="Optional timeframe subset, e.g. 1h d. Skips the merged outputs.",
    )
    parser.add_argument(
        "--merge",
        action="store_true",
        help=(
            "With --timeframes, still rebuild the merged tables and pages, "
            "reusing the other timeframes' last tables."
        ),
    )
    parser.add_argument(
        "--no-symbol-refresh",
        action="store_true",
        help="Use the asset list as it is instead of refreshing it first.",
    )
    args = parser.parse_args(argv)

    ensure_repo_root()
    setup_runner_logging(f"run{args.market}")
    try:
        run_market(
            args.market,
            args.timeframes,
            update_symbols=not args.no_symbol_refresh,
            merge=args.merge,
        )
    except pipeline.IncompleteScanError as error:
        # Outputs are written; fail the job so the gap is visible.
        logger.error("%s", error)
        print(f"::error::{error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
