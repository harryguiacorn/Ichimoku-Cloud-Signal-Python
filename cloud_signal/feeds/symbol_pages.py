"""Symbol detail data: each symbol's recent closed bars on every timeframe and
its alerts, for the pro site's symbol page.

Reads the recent signal tables the public scans publish
(``output/cloud/<prefix>-cloud-<suffix>-recent.csv``, the last 8 closed bars of
every symbol with Cloud, TK Cross and Chikou) and ``build/alerts/events.json``,
and writes ``<out>/<shard>.json``: the symbols whose first letter or digit is
``shard`` (``a``–``z``, ``0``–``9``). Grouping keeps the upload to about 36
files a run instead of one per symbol, and one file is about 200 KB.

Each symbol: ``bars`` per timeframe label, newest first, each
``{"start", "end", "close", "cloud", "tk", "chikou"}`` where a signal is
``[direction, count]`` (``null`` when the table has no such column), and
``alerts``: its alert events, newest first, as ``{"signal", "timeframe",
"bar_end", "close"}``. A symbol scanned in several markets takes each
timeframe's bars from the first market in ``config/markets.toml`` that has
them.

The pro site reads ``/api/premium/symbols/<shard>``. Run it from the project
root:

    python -m cloud_signal.feeds.symbol_pages --tables public-data --out build/symbols
"""

from __future__ import annotations

import argparse
import csv
import json
import logging
import shutil
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from cloud_signal.feeds import alerts
from cloud_signal.pipeline import MarketSpec, load_markets, recent_cloud_path

logger = logging.getLogger(__name__)

FORMAT_VERSION = 1
SIGNALS = {"cloud": "Cloud", "tk": "TKx", "chikou": "Chikou"}


def shard(symbol: str) -> str:
    """The file a symbol is in: its first letter or digit, lowercased."""
    return next((c.lower() for c in symbol if c.isascii() and c.isalnum()), "0")


def _number(text: str | None) -> float | None:
    try:
        value = float(text) if text not in (None, "") else None
    except ValueError:
        return None
    return value


def _signal(row: dict[str, str], prefix: str) -> list[int] | None:
    direction = _number(row.get(f"{prefix} Direction"))
    count = _number(row.get(f"{prefix} Count"))
    if direction is None or count is None:
        return None
    # [direction, bars in the state]: the scans sign the Chikou count
    # (-3 is the third bar below), the Cloud and TK counts they don't.
    return [int(direction), abs(int(count))]


def _closed(row: dict[str, str]) -> bool:
    # Tables from before the Closed column: every row then came from a scan.
    return str(row.get("Closed", "True")).casefold() == "true"


def read_bars(tables_root: Path, specs: list[MarketSpec]) -> dict[str, dict[str, list[dict[str, Any]]]]:
    """symbol -> timeframe label -> closed bars, newest first."""
    found: dict[str, dict[str, list[dict[str, Any]]]] = {}
    for spec in specs:
        for timeframe in spec.timeframes:
            path = tables_root / recent_cloud_path(spec, timeframe)
            if not path.is_file():
                continue
            per_symbol: dict[str, list[dict[str, Any]]] = {}
            with path.open(newline="", encoding="utf-8") as handle:
                for row in csv.DictReader(handle):
                    symbol = (row.get("Symbol") or "").strip()
                    if not symbol or not _closed(row):
                        continue
                    per_symbol.setdefault(symbol, []).append({
                        "start": row.get("Datetime", ""),
                        "end": row.get("Bar End", ""),
                        "close": _number(row.get("Close")),
                        **{key: _signal(row, prefix) for key, prefix in SIGNALS.items()},
                    })
            for symbol, bars in per_symbol.items():
                frames = found.setdefault(symbol, {})
                if timeframe.label in frames:
                    continue  # the first market with this timeframe wins
                bars.sort(key=lambda bar: bar["end"] or bar["start"], reverse=True)
                frames[timeframe.label] = bars
    return found


def build(
    tables_root: Path,
    specs: list[MarketSpec],
    events: list[dict[str, Any]],
    now: datetime | None = None,
) -> dict[str, dict[str, Any]]:
    """shard -> document."""
    bars = read_bars(tables_root, specs)
    history: dict[str, list[dict[str, Any]]] = {}
    for event in events:
        symbol = str(event.get("symbol", ""))
        if not symbol:
            continue
        history.setdefault(symbol, []).append({
            "signal": event.get("signal", ""),
            "timeframe": event.get("timeframe", ""),
            "bar_end": event.get("bar_end", ""),
            "close": event.get("close"),
        })
    stamp = (now or datetime.now(UTC)).astimezone(UTC).isoformat(timespec="seconds")
    shards: dict[str, dict[str, Any]] = {}
    for symbol in sorted(set(bars) | set(history)):
        listed = sorted(history.get(symbol, []), key=lambda e: e["bar_end"], reverse=True)
        document = shards.setdefault(
            shard(symbol), {"version": FORMAT_VERSION, "generated_at": stamp, "symbols": {}}
        )
        document["symbols"][symbol] = {"bars": bars.get(symbol, {}), "alerts": listed}
    return shards


def write(shards: dict[str, dict[str, Any]], out: Path) -> None:
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    for name, document in shards.items():
        (out / f"{name}.json").write_text(json.dumps(document, separators=(",", ":")), encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--tables", type=Path, required=True, help="checkout of the public repository")
    parser.add_argument("--out", type=Path, required=True, help="directory to write")
    parser.add_argument("--events", type=Path, default=alerts.EVENTS_FILE)
    parser.add_argument("--config", type=Path, help="markets.toml (default: the project's)")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")

    shards = build(args.tables, load_markets(args.config), alerts.load_events(args.events))
    if not shards:
        logger.error("No recent tables under %s: not writing empty symbol files", args.tables)
        return 1
    write(shards, args.out)
    count = sum(len(d["symbols"]) for d in shards.values())
    logger.info("Wrote %d symbols in %d files to %s", count, len(shards), args.out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
