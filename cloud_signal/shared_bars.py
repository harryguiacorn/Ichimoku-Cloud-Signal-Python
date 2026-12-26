"""Raw OHLC bars published for the other repositories (Cloudflare R2).

With ``CLOUD_SIGNAL_SHARED_BARS_DIR`` set, every scanned timeframe also writes
its bars to ``<dir>/<interval>/<file_prefix>.parquet``, one file per market.
``scan.yml`` uploads the folder after the scan, then the manifest that
``python -m cloud_signal.shared_bars manifest`` builds, so a reader that sees
a manifest finds the files it lists. Without the variable nothing is written.

Prices are adjusted for splits but not for dividends; ``Adj Close`` holds the
dividend-adjusted close (equal to ``Close`` where there are no dividends, and
on every intraday bar). ``Datetime`` is the bar's start in UTC; Yahoo's daily
and longer bars carry their trading date at 00:00 UTC.
"""

from __future__ import annotations

import argparse
import functools
import hashlib
import json
import logging
import os
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

import pandas as pd

from cloud_signal.mvc.core._signal_base import DATE_COLUMNS

if TYPE_CHECKING:
    from cloud_signal.pipeline import MarketSpec, Timeframe

logger = logging.getLogger(__name__)

DIRECTORY_VARIABLE = "CLOUD_SIGNAL_SHARED_BARS_DIR"
SCHEMA_VERSION = 1
INTERVALS = {"1h": "1h", "4h": "4h", "d": "1d", "w": "1wk", "m": "1mo"}
PRICE_COLUMNS = ["Open", "High", "Low", "Close", "Adj Close", "Volume"]
COLUMNS = ["Symbol", "Datetime", *PRICE_COLUMNS, "Bar End", "Closed"]
# Closing auctions print after the session end (London 16:35, Hong Kong 16:10),
# and the day's bar has its final close only then.
KRAKEN_LONGEST_BAR = pd.Timedelta(days=15)  # what it returns for "m"
CLOSING_AUCTION = pd.Timedelta(minutes=10)
# Yahoo drops hours of its futures around US holidays. Shorter gaps than this
# are thin trading, not missing data.
FUTURES_SUFFIX = "=F"
MIN_MISSING_BARS = 3
USUAL_SHARE = 0.8


def shared_bars_dir() -> Path | None:
    configured = os.getenv(DIRECTORY_VARIABLE, "").strip()
    return Path(configured) if configured else None


@functools.lru_cache(maxsize=100_000)
def _intraday_bar_end(start: pd.Timestamp, key: str, spec: MarketSpec) -> pd.Timestamp:
    # Cached: a market's symbols mostly share the same bar times.
    from cloud_signal.pipeline import BAR_LENGTH, bar_end

    return bar_end(start, BAR_LENGTH[key], spec).tz_convert("UTC")


def _longer_bar_ends(starts: pd.DatetimeIndex, key: str, spec: MarketSpec) -> pd.DatetimeIndex:
    """Ends (UTC) of daily, weekly and monthly bars, never too early.

    A holiday at the end of a week or month makes the real end earlier than
    the one given here; the bar is then only marked closed a little late.
    """
    if spec.session_timezone and spec.session_ends:
        days = starts.tz_localize(None).normalize()
        if key == "w":
            days = days + pd.Timedelta(days=4)
        elif key == "m":
            days = days + pd.offsets.BMonthEnd(0)
        last = max(spec.session_ends)
        closes = days + pd.Timedelta(hours=last.hour, minutes=last.minute)
        return pd.DatetimeIndex(closes.tz_localize(spec.session_timezone).tz_convert("UTC"))
    if key == "m" and spec.provider == "kraken":
        return starts + KRAKEN_LONGEST_BAR
    if key == "m":
        # Oanda's months start on the evening before the 1st (New York time).
        month = (starts + pd.Timedelta(days=2)).tz_localize(None).to_period("M")
        return pd.DatetimeIndex((month + 1).to_timestamp().tz_localize("UTC"))
    return starts + pd.Timedelta(days=7 if key == "w" else 1)


def bar_ends(starts: pd.DatetimeIndex, key: str, spec: MarketSpec) -> pd.DatetimeIndex:
    """Ends (UTC) of the bars of timeframe ``key`` starting at ``starts`` (UTC)."""
    from cloud_signal.pipeline import INTRADAY

    if key in INTRADAY:
        return pd.DatetimeIndex([_intraday_bar_end(start, key, spec) for start in starts])
    return _longer_bar_ends(starts, key, spec)


def final_from(ends: pd.DatetimeIndex, key: str) -> pd.DatetimeIndex:
    """When bars ending at ``ends`` have their final values: daily and longer
    bars wait for the closing auction."""
    from cloud_signal.pipeline import INTRADAY

    return ends if key in INTRADAY else ends + CLOSING_AUCTION


def shared_frame(
    symbol: str,
    bars: pd.DataFrame,
    spec: MarketSpec,
    timeframe: Timeframe,
    fetched_at: pd.Timestamp,
) -> pd.DataFrame:
    """One symbol's bars in the published columns, oldest first."""
    if isinstance(bars.index, pd.DatetimeIndex):
        dates = bars.index
    else:
        column = next(c for c in DATE_COLUMNS if c in bars.columns)
        dates = pd.DatetimeIndex(pd.to_datetime(bars[column], utc=True))
    starts = pd.DatetimeIndex(pd.to_datetime(dates, utc=True)).as_unit("us")
    ends = bar_ends(starts, timeframe.key, spec)
    closed = final_from(ends, timeframe.key) <= fetched_at

    data: dict[str, object] = {"Symbol": symbol, "Datetime": starts}
    for name in PRICE_COLUMNS:
        # Oanda has no Volume here; intraday bars have no Adj Close.
        source = "Close" if name == "Adj Close" and name not in bars else name
        data[name] = (
            pd.to_numeric(bars[source]).to_numpy(dtype="float64")
            if source in bars
            else float("nan")
        )
    data["Bar End"] = ends.as_unit("us")
    data["Closed"] = closed
    frame = pd.DataFrame(data, columns=COLUMNS).dropna(subset=["Close"])
    return frame.sort_values("Datetime").drop_duplicates("Datetime", keep="last")


def write_shared_bars(
    spec: MarketSpec,
    timeframe: Timeframe,
    frames: Mapping[str, pd.DataFrame],
    fetched_at: Mapping[str, pd.Timestamp],
    *,
    names: Mapping[str, str],
    coverage: float,
    root: Path | None = None,
) -> Path | None:
    """Write the timeframe's bars for upload; None when there is nothing to publish.

    ``names`` maps the scans' slash-free keys to the provider's symbols, and
    ``fetched_at`` says when each symbol's bars were downloaded.
    """
    root = root or shared_bars_dir()
    if root is None:
        return None
    if spec.provider == "kraken" and timeframe.key == "m":
        return None  # Kraken's longest interval is 15 days, not a month
    if coverage < spec.min_coverage:
        logger.warning(
            "%s %s: too few symbols (%.0f%%); keeping the last published bars",
            spec.name,
            timeframe.label,
            100 * coverage,
        )
        return None
    parts = [
        shared_frame(names.get(key, key), bars, spec, timeframe, fetched_at[key])
        for key, bars in frames.items()
    ]
    if not parts:
        return None
    table = pd.concat(parts, ignore_index=True).sort_values(
        ["Symbol", "Datetime"], ignore_index=True
    )
    table["Symbol"] = table["Symbol"].astype("category")
    table.attrs = {}
    path = root / INTERVALS[timeframe.key] / f"{spec.file_prefix}.parquet"
    path.parent.mkdir(parents=True, exist_ok=True)
    table.to_parquet(path, index=False, compression="zstd")
    logger.info(
        "%s %s: %d shared bars of %d symbols (%.1f MB)",
        spec.name,
        timeframe.label,
        len(table),
        len(parts),
        path.stat().st_size / 1e6,
    )
    return path


def futures_gaps(table: pd.DataFrame) -> list[dict[str, object]]:
    """Stretches of hourly futures bars that are missing, oldest first.

    An hour of the week (New York time, so summer time does not move it) is
    usual for a symbol with a bar there in over ``USUAL_SHARE`` of its weeks. A
    gap is listed when at least ``MIN_MISSING_BARS`` usual hours fall between
    two consecutive bars. Exchange holidays are listed too: the bars alone
    cannot tell them from hours that Yahoo left out.
    """
    found: dict[tuple[pd.Timestamp, pd.Timestamp, int], list[str]] = {}
    futures = table[table["Symbol"].astype(str).str.endswith(FUTURES_SUFFIX)]
    for symbol, bars in futures.groupby("Symbol", observed=True):
        bars = bars.sort_values("Datetime")
        # Half-day bars start at half past; they count for the hour they start in.
        have = pd.DatetimeIndex(bars["Datetime"]).floor("h").unique()
        hours = pd.date_range(have[0], have[-1], freq="h")
        local = hours.tz_convert("America/New_York")
        present = pd.Series(hours.isin(have), index=hours)
        share = present.groupby(local.day_of_week * 24 + local.hour).transform("mean")
        missing = hours[(share > USUAL_SHARE) & ~present]
        after = pd.DatetimeIndex(bars["Datetime"]).searchsorted(missing)
        for position, count in pd.Series(after).value_counts().items():
            if count >= MIN_MISSING_BARS:
                start = bars["Bar End"].iloc[position - 1]
                key = (start, bars["Datetime"].iloc[position], int(count))
                found.setdefault(key, []).append(str(symbol))
    return [
        {
            "from": start.isoformat(),
            "to": end.isoformat(),
            "missing_bars": count,
            "symbols": sorted(symbols),
        }
        for (start, end, count), symbols in sorted(found.items())
    ]


def build_manifest(root: Path, scope: str) -> Path | None:
    """List the files of this run in ``manifest/<scope>.json``; None without files."""
    files = {}
    for path in sorted(root.glob("*/*.parquet")):
        table = pd.read_parquet(path, columns=["Symbol", "Datetime", "Bar End", "Closed"])
        closed = table.loc[table["Closed"], "Datetime"]
        entry: dict[str, object] = {
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
            "bytes": path.stat().st_size,
            "rows": len(table),
            "symbols": int(table["Symbol"].nunique()),
            "last_closed_bar": None if closed.empty else closed.max().isoformat(),
        }
        if path.parent.name == "1h" and table["Symbol"].astype(str).str.endswith(FUTURES_SUFFIX).any():
            entry["gaps"] = futures_gaps(table)
        files[path.relative_to(root).as_posix()] = entry
    if not files:
        return None
    manifest = {
        "schema": SCHEMA_VERSION,
        "scope": scope,
        "published_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "run_id": os.getenv("GITHUB_RUN_ID"),
        "files": files,
    }
    path = root / "manifest" / f"{scope}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return path


def build_daily_manifest(manifest: Path) -> Path | None:
    """Also list the run's 4-hour and longer files in ``<scope>_daily.json``.

    The next hourly run replaces ``<scope>.json`` with only its own files; this
    copy keeps the others' checksums. None when the run had only hourly files.
    """
    content = json.loads(manifest.read_text(encoding="utf-8"))
    content["files"] = {
        name: entry
        for name, entry in content["files"].items()
        if not name.startswith("1h/")
    }
    if not content["files"]:
        return None
    content["scope"] = f"{content['scope']}_daily"
    path = manifest.with_name(f"{content['scope']}.json")
    path.write_text(json.dumps(content, indent=2) + "\n", encoding="utf-8")
    return path


def cli(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Shared bars for the other repositories.")
    parser.add_argument("command", choices=["manifest"])
    parser.add_argument("--scope", required=True, help="Name of the manifest, e.g. us")
    args = parser.parse_args(argv)
    root = shared_bars_dir()
    if root is None:
        parser.error(f"{DIRECTORY_VARIABLE} is not set")
    path = build_manifest(root, args.scope)
    print(path or "No shared bars were written")
    if path is not None:
        print(build_daily_manifest(path) or "Only hourly files")
    return 0


if __name__ == "__main__":
    raise SystemExit(cli())
