"""Find new Cloud, TK Cross and Chikou states in the published tables; add them to the event list.

Run it from the project root, after checking
out the public repository (for its ``output/cloud`` recent tables):

    python -m cloud_signal.feeds.detect_alerts --tables public-data
    python -m cloud_signal.feeds.detect_alerts --markets SPX500 Nas100 --timeframes 1h d

See ``cloud_signal.feeds.alerts`` for the rules.
"""

from __future__ import annotations

import argparse
import logging
import os
from pathlib import Path

import pandas as pd

from cloud_signal.feeds import alerts
from cloud_signal.pipeline import load_markets

logger = logging.getLogger(__name__)


def cli(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--markets", nargs="+", help="Market names from config/markets.toml (default: all)"
    )
    parser.add_argument(
        "--timeframes", nargs="+", default=list(alerts.TIMEFRAMES), choices=alerts.TIMEFRAMES
    )
    parser.add_argument(
        "--max-age-hours",
        type=float,
        help="Ignore bars that closed longer ago than this (default: 3 for 1h and 4h, "
        "96 for d, w and m)",
    )
    parser.add_argument("--events", type=Path, default=alerts.EVENTS_FILE)
    parser.add_argument(
        "--tables",
        type=Path,
        default=Path("."),
        help="Directory holding output/cloud, e.g. a checkout of the public repository",
    )
    parser.add_argument(
        "--require-events",
        action="store_true",
        help="Fail if --events is missing or unreadable, instead of starting a new list",
    )
    parser.add_argument("--now", help="ISO time to treat as now, for testing")
    args = parser.parse_args(argv)

    specs = load_markets()
    if args.markets:
        wanted = {name.casefold() for name in args.markets}
        unknown = wanted - {spec.name.casefold() for spec in specs}
        if unknown:
            parser.error(f"unknown market(s): {', '.join(sorted(unknown))}")
        specs = [spec for spec in specs if spec.name.casefold() in wanted]

    if args.require_events and not alerts.readable(args.events):
        logger.error("%s is missing or not an event list: nothing detected", args.events)
        return 1

    new = alerts.run(
        specs,
        args.timeframes,
        now=alerts.utc_now(args.now),
        max_age=None if args.max_age_hours is None else pd.Timedelta(hours=args.max_age_hours),
        events_path=args.events,
        tables_root=args.tables,
    )
    for event in new:
        # Not shown on GitHub: this repository's logs are public.
        logger.debug(
            "Alert: %s (%s) %s %s at %s, close %g",
            event["symbol"],
            ", ".join(event["markets"]),
            event["timeframe"],
            alerts.label(event),
            event["bar_end"],
            event["close"],
        )
    logger.info("%d new alert(s)", len(new))

    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as handle:
            handle.write(f"### Alerts\n\n{len(new)} new alert event(s).\n")
    return 0


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    raise SystemExit(cli())
