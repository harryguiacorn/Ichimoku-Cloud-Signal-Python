"""Watchlist dashboard data: every scanned symbol's Cloud, TK cross and Chikou
state per timeframe, in one JSON file for the pro site.

Reads the merged score tables the public scans publish in
``output/sum`` (from a checkout of the public repository) and the market list
in ``scans/markets.json``:

* ``<cloud prefix>-sum-cloud-tkx-merged.csv``: ``<TF> Cloud Score`` and
  ``<TF> TKx Score`` per timeframe, plus their sums;
* ``<chikou prefix>-chikou-merged.csv``: ``<TF> Chikou Count`` per timeframe,
  plus ``Chikou Score Sum``.

Every score is a signed bar count: positive above the cloud (or a bullish
cross, or Chikou above price), negative below, and its size is how many bars
the state has lasted. A count of 1 or -1 means it changed on the latest bar,
so the page shows what is new without keeping any state between runs.

It also maps the market names alert events use (``config/markets.toml``
``name``, e.g. ``Nas100``) to the site's market slugs (``nasdaq100``), so the
pro site can filter alerts by market. With ``--events``, each symbol also
gets its ``last_alert`` (signal, timeframe and bar end of its newest alert
event), so the watchlist need not load every event.

A symbol found in several markets (AAPL in the S&P 500, Nasdaq 100, Russell
1000 and XLK) is listed once, with every market; its scores come from the
first market in ``markets.json`` order. The pro site serves the file only to
Pro users, through the Worker's /api/premium/dashboard/symbols route.

Run: ``python -m cloud_signal.feeds.dashboard --tables <public checkout> --out <file> [--events <events.json>]``
"""

from __future__ import annotations

import argparse
import csv
import json
import logging
import re
import sys
import tomllib
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

FORMAT_VERSION = 1
SCORES = {
    "cloud": re.compile(r"^(\w+) Cloud Score$"),
    "tk": re.compile(r"^(\w+) TKx Score$"),
    "chikou": re.compile(r"^(\w+) Chikou Count$"),
}
SUMS = {"cloud": "Cloud Score Sum", "tk": "TKx Score Sum", "chikou": "Chikou Score Sum"}
TIMEFRAME_ORDER = ["1H", "4H", "1D", "1W", "15D", "1M"]
# As in the watchlist_items table's check constraint.
SYMBOL = re.compile(r"^[A-Za-z0-9._=^-]{1,24}$")


def _int(text: str | None) -> int | None:
    try:
        return int(float(text)) if text not in (None, "", "nan") else None
    except ValueError:
        return None


def _float(text: str | None) -> float | None:
    try:
        value = float(text) if text not in (None, "") else None
    except ValueError:
        return None
    return value if value == value else None  # drops NaN


def _rows(path: Path) -> list[dict[str, str]]:
    if not path.is_file():
        logger.warning("Missing table %s", path)
        return []
    with path.open(newline="", encoding="utf-8") as handle:
        return list(csv.DictReader(handle))


def load_markets(public_root: Path) -> list[dict[str, Any]]:
    """The markets in scans/markets.json order, with their group title."""
    data = json.loads((public_root / "scans" / "markets.json").read_text(encoding="utf-8"))
    return [
        {**item, "group": group.get("title", "")}
        for group in data.get("groups", [])
        for item in group.get("items", [])
        if item.get("slug") and item.get("cloud")
    ]


def _updated(public_root: Path, slug: str) -> str | None:
    path = public_root / "scans" / slug / "updated.json"
    try:
        return json.loads(path.read_text(encoding="utf-8")).get("cloud")
    except (OSError, ValueError, AttributeError):
        return None


def _scores(row: dict[str, str], kind: str) -> dict[str, int]:
    pattern = SCORES[kind]
    scores = {}
    for column, value in row.items():
        match = pattern.match(column or "")
        number = _int(value) if match else None
        if number is not None:
            scores[match.group(1)] = number
    return scores


def alert_markets(config: Path, markets: list[dict[str, Any]]) -> dict[str, str]:
    """Alert event market name (markets.toml ``name``) -> site slug, matched
    through the file prefix the scans write their tables under."""
    if not config.is_file():
        logger.warning("Missing %s: alerts cannot be filtered by market", config)
        return {}
    slug_by_prefix = {item["cloud"]: item["slug"] for item in markets}
    entries = tomllib.loads(config.read_text(encoding="utf-8")).get("market", [])
    return {
        entry["name"]: slug_by_prefix[entry["file_prefix"]]
        for entry in entries
        if entry.get("name") and entry.get("file_prefix") in slug_by_prefix
    }


def build(public_root: Path, now: datetime | None = None,
          config: Path = Path("config") / "markets.toml",
          events: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """The dashboard document for the public checkout at ``public_root``."""
    sum_dir = public_root / "output" / "sum"
    markets: dict[str, dict[str, Any]] = {}
    symbols: dict[str, dict[str, Any]] = {}
    timeframes: set[str] = set()

    def entry(row: dict[str, str]) -> dict[str, Any] | None:
        symbol = (row.get("Symbol") or "").strip()
        if not SYMBOL.match(symbol):
            return None
        item = symbols.setdefault(symbol, {
            "name": (row.get("Name") or "").strip(),
            "close": None, "markets": [], "cloud": {}, "tk": {}, "chikou": {}, "sum": {},
        })
        if item["close"] is None:
            item["close"] = _float(row.get("Close"))
        return item

    market_list = load_markets(public_root)
    for market in market_list:
        slug = market["slug"]
        markets[slug] = {"name": market.get("name", slug), "group": market["group"],
                         "updated": _updated(public_root, slug)}
        tables = [
            (f"{market['cloud']}-sum-cloud-tkx-merged.csv", ("cloud", "tk")),
            (f"{market.get('chikou') or market['cloud']}-chikou-merged.csv", ("chikou",)),
        ]
        for name, kinds in tables:
            for row in _rows(sum_dir / name):
                item = entry(row)
                if item is None:
                    continue
                if slug not in item["markets"]:
                    item["markets"].append(slug)
                for kind in kinds:
                    if item[kind]:
                        continue  # the first market's scores win
                    item[kind] = _scores(row, kind)
                    timeframes.update(item[kind])
                    total = _int(row.get(SUMS[kind]))
                    if total is not None:
                        item["sum"][kind] = total

    for event in events or []:
        item = symbols.get(str(event.get("symbol", "")))
        end = str(event.get("bar_end", ""))
        if item is None or not end:
            continue
        seen = item.get("last_alert")
        if seen is None or end > seen["bar_end"]:
            item["last_alert"] = {
                "signal": event.get("signal", ""),
                "timeframe": event.get("timeframe", ""),
                "bar_end": end,
            }

    ordered = [tf for tf in TIMEFRAME_ORDER if tf in timeframes]
    ordered += sorted(timeframes - set(ordered))
    stamp = (now or datetime.now(UTC)).astimezone(UTC).isoformat(timespec="seconds")
    return {
        "version": FORMAT_VERSION,
        "generated_at": stamp,
        "timeframes": ordered,
        "markets": markets,
        "alert_markets": alert_markets(config, market_list),
        "symbols": dict(sorted(symbols.items())),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--tables", type=Path, required=True, help="checkout of the public repository")
    parser.add_argument("--out", type=Path, required=True, help="JSON file to write")
    parser.add_argument("--events", type=Path, help="alert events, for each symbol's last alert")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")

    events = None
    if args.events:
        try:
            events = json.loads(args.events.read_text(encoding="utf-8")).get("events", [])
        except (OSError, ValueError, AttributeError):
            logger.warning("Could not read %s: no last alerts in the dashboard", args.events)
    document = build(args.tables, events=events)
    if not document["symbols"]:
        logger.error("No symbols found under %s: not writing an empty dashboard", args.tables)
        return 1
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(document, separators=(",", ":")), encoding="utf-8")
    logger.info("Wrote %d symbols from %d markets to %s",
                len(document["symbols"]), len(document["markets"]), args.out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
