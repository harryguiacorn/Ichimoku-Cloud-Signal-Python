"""Alert events split into one file per day, for the pro site's alerts page.

``build/alerts/events.json`` keeps 30 days of events, about
1,000 a day, which is too much for the browser to download whole or for the
Worker to parse. This writes, under ``--out`` (``build/alerts``):

* ``index.json``: the days with events, newest first, with their counts, and
  the number of events per market, signal and timeframe (for the filters);
* ``days/<YYYY-MM-DD>.json``: that day's events (by the UTC date of the bar's
  end), newest bar first.

The feeds workflow (feeds.yml) uploads them to R2 (days first, then the index), and
the Worker serves them unchanged: ``/api/premium/alerts/index`` and
``/api/premium/alerts/days/<date>``. Run it from the project root:

    python -m cloud_signal.feeds.alert_pages --out build/alerts
"""

from __future__ import annotations

import argparse
import json
import logging
import shutil
import sys
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from cloud_signal.feeds import alerts

logger = logging.getLogger(__name__)

FORMAT_VERSION = 1


def _day(event: dict[str, Any]) -> str:
    # bar_end is ISO in UTC ("2026-12-28T21:00:00+00:00"): its date is the day.
    return str(event.get("bar_end") or event.get("bar_start") or "")[:10]


def build(events: list[dict[str, Any]], now: datetime | None = None) -> dict[str, Any]:
    """{"index": {...}, "days": {date: [events]}}."""
    days: dict[str, list[dict[str, Any]]] = {}
    markets: Counter[str] = Counter()
    signals: Counter[str] = Counter()
    timeframes: Counter[str] = Counter()
    for event in events:
        day = _day(event)
        if len(day) != 10:
            continue
        days.setdefault(day, []).append(event)
        markets.update(set(event.get("markets", [])))
        signals[event.get("signal", "")] += 1
        timeframes[event.get("timeframe", "")] += 1
    for listed in days.values():
        listed.sort(key=lambda e: e.get("symbol", ""))
        listed.sort(key=lambda e: e.get("bar_end", ""), reverse=True)
    ordered = sorted(days, reverse=True)
    stamp = (now or datetime.now(UTC)).astimezone(UTC).isoformat(timespec="seconds")
    index = {
        "version": FORMAT_VERSION,
        "generated_at": stamp,
        "retention_days": alerts.RETENTION.days,
        "total": sum(len(days[d]) for d in ordered),
        "days": [{"date": d, "count": len(days[d])} for d in ordered],
        "counts": {
            "markets": dict(markets.most_common()),
            "signals": dict(signals.most_common()),
            "timeframes": dict(timeframes.most_common()),
        },
    }
    return {"index": index, "days": {d: days[d] for d in ordered}}


def write(pages: dict[str, Any], out: Path) -> None:
    """Write the pages under ``out``; days no longer listed are removed."""
    days_dir = out / "days"
    if days_dir.exists():
        shutil.rmtree(days_dir)
    days_dir.mkdir(parents=True)
    for day, events in pages["days"].items():
        body = {"version": FORMAT_VERSION, "date": day, "events": events}
        (days_dir / f"{day}.json").write_text(json.dumps(body, separators=(",", ":")), encoding="utf-8")
    (out / "index.json").write_text(
        json.dumps(pages["index"], separators=(",", ":")), encoding="utf-8"
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--events", type=Path, default=alerts.EVENTS_FILE)
    parser.add_argument("--out", type=Path, required=True, help="directory to write")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")

    pages = build(alerts.load_events(args.events))
    write(pages, args.out)
    logger.info("Wrote %d events in %d day files to %s",
                pages["index"]["total"], len(pages["days"]), args.out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
