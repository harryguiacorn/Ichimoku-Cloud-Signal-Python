"""Add the alerts missed while the feeds were not running.

``detect_alerts`` leaves out 1H and 4H bars that closed over 3 hours ago (4 days
for longer bars), and the tables hold only the last few bars of a symbol. So
after an outage this goes through the tables published since then, oldest
first, the last of every two hours. The site branch keeps no history, but GitHub
lists its pushes and still serves the commits they replaced. Before the site
branch (RUNNERS.md), scans were pushed to master.

Run it from a git checkout of the public repository, before ``detect_alerts``
(needs the ``gh`` command, signed in):

    python -m cloud_signal.feeds.catch_up --hours 30 --events events.json
"""

from __future__ import annotations

import argparse
import io
import logging
import subprocess
import tarfile
import tempfile
from pathlib import Path

import pandas as pd

from cloud_signal.feeds import alerts
from cloud_signal.pipeline import load_markets

logger = logging.getLogger(__name__)

REPOSITORY = "harryguiacorn/Ichimoku-Cloud-Signal-Python"
SWITCHED = pd.Timestamp("2026-12-31T01:39:00Z")  # scans go to the site branch from here
SLOT = pd.Timedelta(hours=2)
MAX_HOURS = 7 * 24  # each two hours of tables take a few seconds


def list_pushes(branch: str) -> list[tuple[pd.Timestamp, str]]:
    """The branch's pushes of the last month, as (time, commit)."""
    out = subprocess.run(
        ["gh", "api", "--paginate",
         f"repos/{REPOSITORY}/activity?ref=refs/heads/{branch}&time_period=month&per_page=100",
         "--jq", '.[] | "\\(.timestamp) \\(.after)"'],
        check=True, capture_output=True, text=True,
    ).stdout
    rows = (line.split() for line in out.splitlines())
    return [(pd.Timestamp(time), commit) for time, commit in rows if commit.strip("0")]


def choose(
    site: list[tuple[pd.Timestamp, str]],
    master: list[tuple[pd.Timestamp, str]],
    now: pd.Timestamp,
    hours: int,
) -> list[str]:
    """The last commit of every two hours since ``hours`` ago, oldest first."""
    pushes = [push for push in site if push[0] >= SWITCHED]
    pushes += [push for push in master if push[0] < SWITCHED]
    since = now - pd.Timedelta(hours=hours)
    last = {time.floor(SLOT): commit for time, commit in sorted(pushes) if time >= since}
    return list(last.values())


def extract_tables(commit: str, folder: Path) -> bool:
    """Write the commit's ``output/cloud`` under ``folder``; False if GitHub no longer has it."""
    fetched = subprocess.run(["git", "fetch", "-q", "--depth", "1", "origin", commit], check=False)
    if fetched.returncode:
        return False
    archive = subprocess.run(
        ["git", "archive", "--format=tar", commit, "output/cloud"], check=False, capture_output=True
    )
    if archive.returncode:
        return False
    with tarfile.open(fileobj=io.BytesIO(archive.stdout)) as tar:
        tar.extractall(folder, filter="data")
    return True


def cli(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--hours", type=int, required=True, help=f"how far back, up to {MAX_HOURS}")
    parser.add_argument("--events", type=Path, required=True)
    args = parser.parse_args(argv)
    if not 1 <= args.hours <= MAX_HOURS:
        parser.error(f"--hours must be from 1 to {MAX_HOURS}")
    if not alerts.readable(args.events):
        logger.error("%s is missing or not an event list: nothing added", args.events)
        return 1

    now = alerts.utc_now()
    commits = choose(list_pushes("site"), list_pushes("master"), now, args.hours)
    specs = load_markets()
    age = pd.Timedelta(hours=args.hours)
    # detect_alerts, which runs next, finds the longer bars of the last 4 days.
    timeframes = alerts.TIMEFRAMES if age > alerts.LONGER_MAX_AGE else ("1h", "4h")
    added = skipped = 0
    for commit in commits:
        with tempfile.TemporaryDirectory() as folder:
            if not extract_tables(commit, Path(folder)):
                logger.warning("No tables for %s: skipped", commit)
                skipped += 1
                continue
            added += len(alerts.run(specs, timeframes, now=now, max_age=age,
                                    events_path=args.events, tables_root=folder))
    # Counts only: this repository's logs are public.
    logger.info("%d missed alert(s) added from %d publish(es), %d skipped",
                added, len(commits) - skipped, skipped)
    return 1 if commits and skipped == len(commits) else 0


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    raise SystemExit(cli())
