"""Find this run's first closed bars above the cloud and add them to alerts/events.json.

Run it after a scan, from the project root:

    python -m cloud_signal.runners.detect_alerts
    python -m cloud_signal.runners.detect_alerts --markets SPX500 Nas100 --max-age-hours 6

Only markets whose recent Cloud table this scan wrote are read; see
``cloud_signal.alerts`` for the rules.
"""

from __future__ import annotations

import argparse
import logging
import os
from pathlib import Path

import pandas as pd

from cloud_signal import alerts
from cloud_signal.pipeline import load_markets

logger = logging.getLogger(__name__)


def cli(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--markets", nargs="+", help="Market names from config/markets.toml (default: all)"
    )
    parser.add_argument("--timeframe", default="1h", choices=sorted(alerts.BAR_LENGTH))
    parser.add_argument(
        "--max-age-hours",
        type=float,
        default=alerts.DEFAULT_MAX_AGE / pd.Timedelta(hours=1),
        help="Ignore bars that closed longer ago than this (default: %(default)s)",
    )
    parser.add_argument("--events", type=Path, default=alerts.EVENTS_FILE)
    parser.add_argument("--now", help="ISO time to treat as now, for testing")
    args = parser.parse_args(argv)

    specs = load_markets()
    if args.markets:
        wanted = {name.casefold() for name in args.markets}
        unknown = wanted - {spec.name.casefold() for spec in specs}
        if unknown:
            parser.error(f"unknown market(s): {', '.join(sorted(unknown))}")
        specs = [spec for spec in specs if spec.name.casefold() in wanted]

    new = alerts.run(
        specs,
        args.timeframe,
        now=alerts.utc_now(args.now),
        max_age=pd.Timedelta(hours=args.max_age_hours),
        events_path=args.events,
    )
    for event in new:
        logger.info(
            "Alert: %s (%s) first %s close above the cloud at %s, close %g",
            event["symbol"],
            ", ".join(event["markets"]),
            event["timeframe"],
            event["bar_end"],
            event["close"],
        )
    logger.info("%d new cloud alert(s)", len(new))

    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as handle:
            handle.write(alerts.summary_markdown(new))
    return 0


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    raise SystemExit(cli())
