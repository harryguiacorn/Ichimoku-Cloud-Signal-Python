"""History of scan runs for the site status page (status.html).

Each ``python -m cloud_signal.runners.main --record-status`` run appends one
entry to ``status/runs.json``: when it ran, which workflow started it, and per
market its time, stages, symbol coverage and result. The newest runs come
first and only the last ``KEEP_RUNS`` are kept.

The file is written one run per line so that each run is a one-line diff.
``status/latest.json`` holds a small summary for the screener's status badge
and the status page's headline: the newest run, and every market's current
status (``market_statuses``), which a later run of other markets never hides.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from cloud_signal.paths import PROJECT_ROOT

STATUS_FILE = PROJECT_ROOT / "status" / "runs.json"
LATEST_FILE_NAME = "latest.json"
KEEP_RUNS = 240  # ~10 days of hourly and daily runs
FORMAT_VERSION = 1
MAX_LISTED = 25  # symbols listed per timeframe as missing or stale


def _iso(when: datetime) -> str:
    return when.astimezone(UTC).isoformat(timespec="seconds")


def _github_run() -> dict[str, Any]:
    """Where the run comes from, read from GitHub Actions' variables."""
    env = os.environ
    info: dict[str, Any] = {
        "workflow": env.get("GITHUB_WORKFLOW") or "Local run",
        "event": env.get("GITHUB_EVENT_NAME") or "manual",
    }
    run_id = env.get("GITHUB_RUN_ID")
    if run_id:
        server = env.get("GITHUB_SERVER_URL", "https://github.com")
        repository = env.get("GITHUB_REPOSITORY", "")
        attempt = env.get("GITHUB_RUN_ATTEMPT", "1")
        info["id"] = f"{run_id}-{attempt}"
        if repository:
            info["url"] = f"{server}/{repository}/actions/runs/{run_id}"
    return info


def _symbol_notes(result) -> dict[str, list[str]]:
    """The timeframe's symbols without data and those left out as stale."""
    notes = {}
    for key in ("missing", "stale"):
        symbols = list(getattr(result, key, None) or [])
        if symbols:
            notes[key] = symbols[:MAX_LISTED]
    return notes


@dataclass
class RunStatus:
    """Collects one run's market results, then appends them to the history."""

    timeframes: list[str] | None = None
    started: datetime = field(default_factory=lambda: datetime.now(UTC))
    markets: list[dict[str, Any]] = field(default_factory=list)

    def add_market(
        self,
        name: str,
        *,
        title: str,
        seconds: float,
        status: str,
        stages: dict[str, float],
        results=None,
        error: str | None = None,
    ) -> None:
        prefix = f"{name} "
        entry: dict[str, Any] = {
            "name": name,
            "title": title,
            "seconds": round(seconds, 2),
            "status": status,
            "stages": [
                [stage.removeprefix(prefix), round(elapsed, 2)]
                for stage, elapsed in stages.items()
            ],
            "timeframes": [
                {
                    "label": result.timeframe.label,
                    "symbols": result.symbols,
                    "processed": result.processed,
                    **_symbol_notes(result),
                }
                for result in results or ()
            ],
        }
        if error:
            entry["error"] = error[:500]
        self.markets.append(entry)

    def as_entry(self, finished: datetime | None = None) -> dict[str, Any]:
        finished = finished or datetime.now(UTC)
        entry = {
            "id": _iso(self.started),
            **_github_run(),
            "started": _iso(self.started),
            "finished": _iso(finished),
            "seconds": round((finished - self.started).total_seconds(), 2),
            "timeframes": self.timeframes,
            "ok": all(market["status"] == "ok" for market in self.markets),
            "markets": self.markets,
        }
        return entry

    def write(self, path: Path = STATUS_FILE) -> Path:
        return append_run(self.as_entry(), path)


def read_runs(path: Path = STATUS_FILE) -> list[dict[str, Any]]:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return []
    runs = data.get("runs") if isinstance(data, dict) else None
    return [run for run in runs or [] if isinstance(run, dict)]


_SEVERITY = {"ok": 0, "incomplete": 1, "failed": 2}


def market_statuses(runs: list[dict[str, Any]]) -> dict[str, str]:
    """Each market's current status, from ``runs`` (newest first).

    A problem lasts until a later run has scanned the same timeframes again:
    a failed full scan is not cleared by a good 1H refresh, which only
    replaces the 1H column.
    """
    statuses: dict[str, str] = {}
    scanned: dict[str, set[str]] = {}
    complete: set[str] = set()  # markets whose newest full scan was seen
    for run in runs:
        timeframes = set(run.get("timeframes") or ())
        for market in run.get("markets") or ():
            name, status = market.get("name"), market.get("status")
            if not name or name in complete:
                continue
            seen = scanned.setdefault(name, set())
            if not timeframes:
                complete.add(name)
            elif timeframes <= seen:
                continue
            seen |= timeframes
            current = statuses.get(name, "ok")
            if name not in statuses or _SEVERITY.get(status, 0) > _SEVERITY.get(current, 0):
                statuses[name] = status
    return statuses


def append_run(entry: dict[str, Any], path: Path = STATUS_FILE) -> Path:
    """Put ``entry`` first in the history (replacing a re-run of the same id)."""
    path = Path(path)
    runs = [run for run in read_runs(path) if run.get("id") != entry["id"]]
    runs = [entry, *runs][:KEEP_RUNS]
    lines = ",\n".join(json.dumps(run, separators=(",", ":")) for run in runs)
    text = (
        f'{{"version":{FORMAT_VERSION},"updated":"{entry["finished"]}","runs":[\n'
        f"{lines}\n]}}\n"
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    latest = {
        key: runs[0].get(key)
        for key in ("id", "workflow", "started", "finished", "seconds", "timeframes", "ok")
    }
    latest["markets"] = market_statuses(runs)
    (path.parent / LATEST_FILE_NAME).write_text(
        json.dumps(latest, indent=2) + "\n", encoding="utf-8"
    )
    return path
