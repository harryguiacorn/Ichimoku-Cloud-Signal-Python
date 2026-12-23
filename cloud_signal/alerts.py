"""Alert events: a symbol's first closed intraday bar above the cloud.

The scan writes the last few bars of every symbol's Cloud signal to
``output/cloud/<prefix>-cloud-<suffix>-recent.csv``. An event is a bar that

* has closed: the providers also return the bar that is still forming, so
  a bar counts only once its end (clipped to the market's session ends, see
  ``session_ends`` in config/markets.toml) is past;
* closed above both cloud spans for the first time: Cloud Direction 1 and
  Cloud Count 1;
* closed within ``max_age``, so a lost state file or a scan after a long
  gap does not announce old bars.

Events are kept in ``alerts/events.json``, one per provider, symbol,
timeframe and bar, with every market the symbol was found in. A bar already
there is not announced again, so reruns and hourly runs without a new bar add
nothing. The file is rewritten only when its events change, so quiet runs do
not commit it.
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

from cloud_signal.pipeline import INTRADAY, MarketSpec, Timeframe, recent_cloud_path

logger = logging.getLogger(__name__)

SIGNAL = "cloud_first_close_above"
EVENTS_FILE = Path("alerts") / "events.json"
FORMAT_VERSION = 1
DEFAULT_MAX_AGE = pd.Timedelta(hours=3)
RETENTION = pd.Timedelta(days=7)
BAR_LENGTH = {"1h": pd.Timedelta(hours=1), "4h": pd.Timedelta(hours=4)}


def utc_now(now: pd.Timestamp | datetime | str | None = None) -> pd.Timestamp:
    """``now`` as a UTC timestamp (naive times are taken as UTC); default: now."""
    stamp = pd.Timestamp(datetime.now(UTC) if now is None else now)
    return stamp.tz_localize(UTC) if stamp.tzinfo is None else stamp.tz_convert(UTC)


def _iso(when: pd.Timestamp | datetime) -> str:
    return pd.Timestamp(when).tz_convert(UTC).isoformat(timespec="seconds")


def bar_end(start: pd.Timestamp, length: pd.Timedelta, spec: MarketSpec) -> pd.Timestamp:
    """When a bar starting at ``start`` (UTC) closes.

    That is ``start + length``, unless one of the market's session ends falls
    inside the bar: the 15:30 bar of a US stock closes at 16:00 New York time,
    the 11:30 bar of a Hong Kong stock at the 12:00 lunch break.
    """
    end = start + length
    if not spec.session_timezone or not spec.session_ends:
        return end
    local_start = start.tz_convert(spec.session_timezone)
    # A bar can span midnight (4H bars), so check its first and last day.
    days = {local_start.date(), (local_start + length).date()}
    for day in sorted(days):
        for clock in spec.session_ends:
            boundary = pd.Timestamp.combine(day, clock).tz_localize(spec.session_timezone)
            if start < boundary < end:
                end = boundary
    return end


def find_breakouts(
    table: pd.DataFrame,
    spec: MarketSpec,
    timeframe: Timeframe,
    now: pd.Timestamp,
    max_age: pd.Timedelta = DEFAULT_MAX_AGE,
) -> list[dict[str, Any]]:
    """The closed bars in a recent Cloud table that are a first close above."""
    if table.empty:
        return []
    length = BAR_LENGTH[timeframe.key]
    starts = pd.to_datetime(table["Datetime"], utc=True, errors="coerce")
    direction = pd.to_numeric(table["Cloud Direction"], errors="coerce")
    count = pd.to_numeric(table["Cloud Count"], errors="coerce")
    # Bars that could have closed inside the window: cheap filter first.
    candidate = (
        (direction == 1)
        & (count == 1)
        & starts.notna()
        & (starts >= now - max_age - length)
        & (starts < now)
    )
    events = []
    for index in table.index[candidate]:
        start = starts[index]
        end = bar_end(start, length, spec)
        if not (now - max_age <= end <= now):
            continue
        row = table.loc[index]
        events.append(
            {
                "id": f"{SIGNAL}:{timeframe.label}:{spec.provider}:{row['Symbol']}:{_iso(start)}",
                "signal": SIGNAL,
                "timeframe": timeframe.label,
                "provider": spec.provider,
                "symbol": str(row["Symbol"]),
                "name": "" if pd.isna(row["Name"]) else str(row["Name"]),
                "markets": [spec.name],
                "bar_start": _iso(start),
                "bar_end": _iso(end),
                "close": float(row["Close"]),
            }
        )
    return events


def detect(
    specs: Iterable[MarketSpec],
    timeframe_key: str = "1h",
    now: pd.Timestamp | None = None,
    max_age: pd.Timedelta = DEFAULT_MAX_AGE,
) -> list[dict[str, Any]]:
    """Breakouts in the recent Cloud tables of ``specs`` that this run wrote.

    A market without a recent table for the timeframe (not scanned in this
    run, or without that timeframe) is skipped. The same bar found in several
    markets (AAPL in the S&P 500, Nasdaq 100 and Russell 1000) is one event.
    """
    if timeframe_key not in INTRADAY:
        raise ValueError(f"Alerts are for intraday timeframes only, not {timeframe_key!r}")
    now = utc_now(now)
    found: dict[str, dict[str, Any]] = {}
    for spec in specs:
        timeframe = next((t for t in spec.timeframes if t.key == timeframe_key), None)
        if timeframe is None:
            continue
        path = recent_cloud_path(spec, timeframe)
        if not path.is_file():
            continue
        try:
            table = pd.read_csv(path)
        except (OSError, ValueError, pd.errors.EmptyDataError):
            logger.exception("%s: could not read %s", spec.name, path)
            continue
        for event in find_breakouts(table, spec, timeframe, now, max_age):
            known = found.get(event["id"])
            if known is None:
                found[event["id"]] = event
            elif spec.name not in known["markets"]:
                known["markets"].append(spec.name)
    return sorted(found.values(), key=lambda e: (e["bar_start"], e["symbol"]))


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
    kept = [e for e in by_id.values() if _bar_start(e) >= cutoff]
    changed = changed or len(kept) != len(by_id)
    kept.sort(key=lambda e: (e.get("bar_start", ""), e.get("symbol", "")), reverse=True)
    return MergeResult(kept, new, changed)


def _bar_start(event: dict[str, Any]) -> pd.Timestamp:
    """The event's bar start, or the earliest time if it is missing or bad."""
    start = pd.to_datetime(str(event.get("bar_start", "")), utc=True, errors="coerce")
    return pd.Timestamp.min.tz_localize(UTC) if pd.isna(start) else pd.Timestamp(start)


def run(
    specs: Iterable[MarketSpec],
    timeframe_key: str = "1h",
    now: pd.Timestamp | None = None,
    max_age: pd.Timedelta = DEFAULT_MAX_AGE,
    events_path: Path = EVENTS_FILE,
) -> list[dict[str, Any]]:
    """Detect this run's breakouts, store them, and return the new ones."""
    now = utc_now(now)
    found = detect(specs, timeframe_key, now, max_age)
    result = merge_events(load_events(events_path), found, now)
    if result.changed:
        save_events(result.events, events_path)
    return result.new


def summary_markdown(events: list[dict[str, Any]]) -> str:
    """A Markdown table of new events, for the GitHub Actions run summary."""
    if not events:
        return "### Cloud alerts\n\nNo new first closes above the cloud.\n"
    rows = [
        "### Cloud alerts: first close above the cloud",
        "",
        "| Symbol | Name | Markets | Timeframe | Bar closed (UTC) | Close |",
        "|---|---|---|---|---|---|",
    ]
    for e in events:
        name = e["name"].replace("|", "\\|")
        rows.append(
            f"| {e['symbol']} | {name} | {', '.join(e['markets'])} | {e['timeframe']} "
            f"| {e['bar_end'].replace('T', ' ').removesuffix('+00:00')} | {e['close']:g} |"
        )
    return "\n".join(rows) + "\n"
