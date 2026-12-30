"""Alert events: the first closed bar of a new Cloud, TK Cross or Chikou state.

The public scans publish the last few bars of every symbol's
signals for each timeframe in ``output/cloud/<prefix>-cloud-<suffix>-recent.csv``,
with each bar's ``Bar End`` and whether it had ``Closed`` when the scan fetched
it. This module reads those tables (from a checkout of the public repository,
see ``tables_root``) and records the events in an event list. An event is a
bar that

* had closed when it was fetched (``Closed``). A bar not marked closed is never
  an event. Intraday tables without the column (written before it existed) fall
  back to the bar's end, clipped to the market's session ends, being past;
  daily and longer tables without it are skipped;
* is the first bar of a state (``SIGNALS``): direction +1 or -1 with count 1.
  A first close above the cloud can come from below it or from inside it;
* closed within ``max_age`` (``default_max_age``: 3 hours for intraday bars,
  4 days for daily and longer ones, which the daily scans pick up on
  weekdays), so a lost state file or a scan after a long gap does not
  announce old bars.

Tables from scans before TK Cross and Chikou were published only give Cloud
events.

Events are kept in ``build/alerts/events.json``, one per signal, provider, symbol,
timeframe and bar, with every market the symbol was found in. A bar already
there is not announced again, so reruns and hourly runs without a new bar add
nothing. The file is rewritten only when its events change, so quiet runs do
not touch it.
"""

from __future__ import annotations

import json
import logging
import os
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pandas as pd

from cloud_signal.pipeline import (
    BAR_LENGTH,
    MarketSpec,
    Timeframe,
    bar_end,
    recent_cloud_path,
)

logger = logging.getLogger(__name__)

# Signal id: (recent table column prefix, direction, label).
SIGNALS = {
    "cloud_first_close_above": ("Cloud", 1, "first close above the cloud"),
    "cloud_first_close_below": ("Cloud", -1, "first close below the cloud"),
    "tk_cross_bullish": ("TKx", 1, "bullish TK cross"),
    "tk_cross_bearish": ("TKx", -1, "bearish TK cross"),
    "chikou_cross_above": ("Chikou", 1, "Chikou crosses above price"),
    "chikou_cross_below": ("Chikou", -1, "Chikou crosses below price"),
}
TIMEFRAMES = ("1h", "4h", "d", "w", "m")
EVENTS_FILE = Path("build") / "alerts" / "events.json"
FORMAT_VERSION = 1
INTRADAY_MAX_AGE = pd.Timedelta(hours=3)
LONGER_MAX_AGE = pd.Timedelta(days=4)
# How long events stay in events.json, counted from their bar's end: the pro
# site's alerts page shows this much history. Longer than any max age, so an
# event is never dropped while its bar could be found again.
RETENTION = pd.Timedelta(days=30)


def default_max_age(timeframe_key: str) -> pd.Timedelta:
    return INTRADAY_MAX_AGE if timeframe_key in BAR_LENGTH else LONGER_MAX_AGE


def utc_now(now: pd.Timestamp | datetime | str | None = None) -> pd.Timestamp:
    """``now`` as a UTC timestamp (naive times are taken as UTC); default: now."""
    stamp = pd.Timestamp(datetime.now(UTC) if now is None else now)
    return stamp.tz_localize(UTC) if stamp.tzinfo is None else stamp.tz_convert(UTC)


def _iso(when: pd.Timestamp | datetime) -> str:
    return pd.Timestamp(when).tz_convert(UTC).isoformat(timespec="seconds")


def find_events(
    table: pd.DataFrame,
    spec: MarketSpec,
    timeframe: Timeframe,
    now: pd.Timestamp,
    max_age: pd.Timedelta | None = None,
) -> list[dict[str, Any]]:
    """The closed bars in a recent signal table that start a new state."""
    if table.empty:
        return []
    max_age = default_max_age(timeframe.key) if max_age is None else max_age
    starts = pd.to_datetime(table["Datetime"], utc=True, errors="coerce")
    if "Closed" in table.columns and "Bar End" in table.columns:
        ends = pd.to_datetime(table["Bar End"], utc=True, errors="coerce")
        closed = table["Closed"].astype(str).str.casefold() == "true"
    elif timeframe.key in BAR_LENGTH:
        length = BAR_LENGTH[timeframe.key]
        ends = pd.Series(
            [pd.NaT if pd.isna(s) else bar_end(s, length, spec) for s in starts],
            index=table.index, dtype="datetime64[ns, UTC]",
        )
        closed = pd.Series(True, index=table.index)
    else:
        return []
    usable = closed & starts.notna() & ends.notna() & (ends >= now - max_age) & (ends <= now)
    events = []
    for signal, (prefix, direction, _label) in SIGNALS.items():
        columns = (f"{prefix} Direction", f"{prefix} Count")
        if not all(c in table.columns for c in columns):
            continue
        # The Chikou count is signed (-1 on the first bar below); the Cloud
        # and TK counts are not. Either way the first bar's size is 1.
        first = (
            usable
            & (pd.to_numeric(table[columns[0]], errors="coerce") == direction)
            & (pd.to_numeric(table[columns[1]], errors="coerce").abs() == 1)
        )
        for index in table.index[first]:
            row = table.loc[index]
            start = starts[index]
            events.append(
                {
                    "id": f"{signal}:{timeframe.label}:{spec.provider}:{row['Symbol']}:{_iso(start)}",
                    "signal": signal,
                    "timeframe": timeframe.label,
                    "provider": spec.provider,
                    "symbol": str(row["Symbol"]),
                    "name": "" if pd.isna(row["Name"]) else str(row["Name"]),
                    "markets": [spec.name],
                    "bar_start": _iso(start),
                    "bar_end": _iso(ends[index]),
                    "close": float(row["Close"]),
                }
            )
    return events


def detect(
    specs: Iterable[MarketSpec],
    timeframe_keys: Iterable[str] = TIMEFRAMES,
    now: pd.Timestamp | None = None,
    max_age: pd.Timedelta | None = None,
    tables_root: Path | str = ".",
) -> list[dict[str, Any]]:
    """Events in the recent signal tables of ``specs`` under ``tables_root``.

    ``tables_root`` is the directory holding ``output/cloud``: a checkout of
    the public repository. A market without a recent table for a timeframe
    (never scanned, or without that timeframe) is skipped; tables from older
    scans only hold bars older than ``max_age`` or already recorded. The same
    bar found in several markets (AAPL in the S&P 500, Nasdaq 100 and Russell
    1000) is one event. ``max_age`` defaults to each timeframe's own.
    """
    keys = list(timeframe_keys)
    unknown = set(keys) - set(TIMEFRAMES)
    if unknown:
        raise ValueError(f"Unknown timeframe(s): {', '.join(sorted(unknown))}")
    now = utc_now(now)
    found: dict[str, dict[str, Any]] = {}
    for spec in specs:
        for timeframe in spec.timeframes:
            if timeframe.key not in keys:
                continue
            path = Path(tables_root) / recent_cloud_path(spec, timeframe)
            if not path.is_file():
                continue
            try:
                table = pd.read_csv(path)
            except (OSError, ValueError, pd.errors.EmptyDataError):
                logger.exception("%s: could not read %s", spec.name, path)
                continue
            for event in find_events(table, spec, timeframe, now, max_age):
                known = found.get(event["id"])
                if known is None:
                    found[event["id"]] = event
                elif spec.name not in known["markets"]:
                    known["markets"].append(spec.name)
    return sorted(
        found.values(), key=lambda e: (e["bar_end"], e["timeframe"], e["symbol"], e["signal"])
    )


# ------------------------------------------------------------------ store


def load_events(path: Path = EVENTS_FILE) -> list[dict[str, Any]]:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []
    except (OSError, ValueError):
        logger.exception("Could not read %s; starting a new event list", path)
        return []
    events = data.get("events", []) if isinstance(data, dict) else []
    return [e for e in events if isinstance(e, dict) and "id" in e]


def readable(path: Path) -> bool:
    """Whether the file holds an event list, so a run can add to it."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return isinstance(data, dict) and isinstance(data.get("events"), list)


def save_events(events: list[dict[str, Any]], path: Path = EVENTS_FILE) -> None:
    """Write the events newest first, one per line, so each is a one-line diff."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = ",\n".join(f"    {json.dumps(e, sort_keys=True)}" for e in events)
    body = f'{{\n  "version": {FORMAT_VERSION},\n  "events": [\n{lines}\n  ]\n}}\n'
    if not events:
        body = f'{{\n  "version": {FORMAT_VERSION},\n  "events": []\n}}\n'
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(body, encoding="utf-8")
    os.replace(temporary, path)


@dataclass
class MergeResult:
    events: list[dict[str, Any]]   # everything kept, newest first
    new: list[dict[str, Any]]      # announced by this run
    changed: bool                  # whether the stored list differs


def merge_events(
    stored: list[dict[str, Any]],
    found: list[dict[str, Any]],
    now: pd.Timestamp,
    retention: pd.Timedelta = RETENTION,
) -> MergeResult:
    """Add the events not stored yet and drop those past ``retention``.

    A stored event found again keeps its detection time; only a market it
    was not listed under is added to it.
    """
    detected_at = _iso(now)
    by_id = {e["id"]: dict(e, markets=list(e.get("markets", []))) for e in stored}
    new = []
    changed = False
    for event in found:
        known = by_id.get(event["id"])
        if known is None:
            event = dict(event, detected_at=detected_at)
            by_id[event["id"]] = event
            new.append(event)
            changed = True
            continue
        extra = [m for m in event["markets"] if m not in known["markets"]]
        if extra:
            known["markets"] += extra
            changed = True
    cutoff = now - retention
    kept = [e for e in by_id.values() if _bar_closed(e) >= cutoff]
    changed = changed or len(kept) != len(by_id)
    kept.sort(
        key=lambda e: (e.get("bar_end") or e.get("bar_start", ""), e.get("symbol", "")),
        reverse=True,
    )
    return MergeResult(kept, new, changed)


def _bar_closed(event: dict[str, Any]) -> pd.Timestamp:
    """The event's bar end (else its start), or the earliest time if both are bad."""
    for key in ("bar_end", "bar_start"):
        when = pd.to_datetime(str(event.get(key, "")), utc=True, errors="coerce")
        if not pd.isna(when):
            return pd.Timestamp(when)
    return pd.Timestamp.min.tz_localize(UTC)


def run(
    specs: Iterable[MarketSpec],
    timeframe_keys: Iterable[str] = TIMEFRAMES,
    now: pd.Timestamp | None = None,
    max_age: pd.Timedelta | None = None,
    events_path: Path = EVENTS_FILE,
    tables_root: Path | str = ".",
) -> list[dict[str, Any]]:
    """Detect events in the published tables, store them, return the new ones."""
    now = utc_now(now)
    found = detect(specs, timeframe_keys, now, max_age, tables_root)
    result = merge_events(load_events(events_path), found, now)
    if result.changed:
        save_events(result.events, events_path)
    return result.new


def label(event: dict[str, Any]) -> str:
    """The signal's description, e.g. "bullish TK cross"."""
    known = SIGNALS.get(event.get("signal", ""))
    return known[2] if known else str(event.get("signal", "")).replace("_", " ")
