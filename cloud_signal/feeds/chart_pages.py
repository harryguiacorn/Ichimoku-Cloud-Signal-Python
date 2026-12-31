"""Chart data: each symbol's last closed bars with its Ichimoku lines, for the
price chart on the pro site's symbol page.

Reads the shared bars the public scans upload to the R2 bucket
``market-data`` (``<interval>/<file_prefix>.parquet``, RUNNERS.md "Shared
bars"), downloaded to a local folder, and works out the Ichimoku lines the
scans use (9/26/52, on dividend-adjusted prices) from the closed bars only.

Writes ``<out>/<timeframe>/<shard>.json``, where ``timeframe`` is the
lowercased label (``1h``, ``4h``, ``1d``, ``1w``, ``1m``, ``15d``) and
``shard`` the symbol's first two letters or digits, lowercased: one tab of the
symbol page loads one small file, and an hourly run changes only the ``1h``
files. Each file::

    {"version": 1, "generated_at": "...", "symbols": {"AAPL": {
        "t": [bar start, seconds since 1970 UTC, oldest first],
        "o": [open], "h": [high], "l": [low], "c": [close],
        "n": [Tenkan], "k": [Kijun],
        "a": [Senkou A], "b": [Senkou B],     # the cloud under each bar
        "fa": [...], "fb": [...],             # the cloud ahead, 26 bars
        "e": [[index, "cloud" | "tk" | "chikou", 1 | -1], ...],
        "r": {track record}}}}

Prices are dividend-adjusted, as the scans use them: open, high and low are
scaled by the bar's adjusted close over its close. Files from before ``o``,
``h`` and ``l`` were added have closes only.

``e`` lists the bars that start a new Cloud, TK or Chikou state (the bars the
alerts announce, ``cloud_signal.feeds.alerts``), worked out with the scans' own
signal classes: the index into ``t``, the signal and the direction it turns.

``r`` is the symbol's track record on that timeframe, over every bar in the
shared bars (up to 10 years of daily bars), from the scans' adjusted closes::

    {"since": first bar counted (seconds), "bars": bars counted,
     "h": [5, 10, 20],                         # bars after the change
     "base": [[n, rose, mean %], ...],         # every bar, per horizon
     "s": {"tk_cross_bullish": [[n, went its way, mean %], ...], ...}}

"Went its way" is a higher close for a bullish change and a lower one for a
bearish change; the mean is the average change in per cent, signed.

``s`` also has ``<signal>:agree`` for the changes the other two signals
already agreed with on that bar (a bullish TK cross above the cloud with
Chikou above price): the close above or below the cloud, Tenkan above or
below Kijun (held through ties) and Chikou above or below price (held
through neutral bars, as the scans count it). Inside the cloud agrees with
neither side.

Numbers have six significant figures; ``null`` where a line has too few bars.
A symbol scanned in several markets takes each timeframe from the first market
in ``config/markets.toml`` that has it, as the symbol files do.

With ``--dashboard`` (the watchlist dashboard, ``dashboard/symbols.json``,
for each symbol's markets) it also writes ``<out>/records/markets.json``:
the track records added up over each market's symbols, per timeframe::

    {"version": 1, "generated_at": "...", "markets": {"sp500": {"1D": {
        "symbols": symbols counted, "bars": bars counted,
        "since": the earliest first bar counted (seconds), "h": [5, 10, 20],
        "base": [[n, rose, mean %], ...], "s": {"tk_cross_bullish": [...], ...}}}}}

Counts are summed; means are weighted by their counts. A symbol in several
markets counts in each (AAPL in the S&P 500, Nasdaq 100 and XLK). The pro
site reads ``/api/premium/charts/records/markets``.

``<out>/hashes.json`` lists every file's SHA-256. With ``--previous`` (the
last run's hashes.json) the unchanged files are left out of ``<out>`` and the
files that no longer exist are listed in ``<out>/removed.txt``, so the
workflow uploads only what changed.

``--cache`` is a folder kept from one run to the next. It holds the finished
charts of each bars file with that file's hash, so a run works out only the
files the last scan changed. A change to the code that makes the charts, or to
its libraries, starts it again. The rest is shared between ``--workers``
processes (default: one per processor). Neither changes the output.

The pro site reads
``/api/premium/charts/<timeframe>/<shard>``. Run it from the project root:

    python -m cloud_signal.feeds.chart_pages --bars bars --out build/charts
"""

from __future__ import annotations

import argparse
import functools
import gzip
import hashlib
import json
import logging
import math
import os
import shutil
import sys
import traceback
from collections.abc import Callable
from concurrent.futures import Executor, ProcessPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

import cloud_signal
from cloud_signal.mvc.core.DataChikouSignalMVC import DataChikouSignal
from cloud_signal.mvc.core.DataCloudSignalMVC import DataCloudSignal
from cloud_signal.mvc.core.DataPandasMVC import adjust_for_dividends, calculate_ichimoku
from cloud_signal.mvc.core.DataTKxSignalMVC import DataTKxSignal
from cloud_signal.pipeline import MarketSpec, load_markets
from cloud_signal.shared_bars import INTERVALS

logger = logging.getLogger(__name__)

FORMAT_VERSION = 1
BARS = 120
AHEAD = 26  # the cloud is drawn this many bars ahead
# Senkou B needs 52 bars and is then moved 26 ahead.
WARMUP = 52 + AHEAD
# Bars after a signal change that the track record measures.
HORIZONS = (5, 10, 20)
SIGNAL_NAMES = {
    ("cloud", 1): "cloud_first_close_above", ("cloud", -1): "cloud_first_close_below",
    ("tk", 1): "tk_cross_bullish", ("tk", -1): "tk_cross_bearish",
    ("chikou", 1): "chikou_cross_above", ("chikou", -1): "chikou_cross_below",
}
COLUMNS = ["Symbol", "Datetime", "Open", "High", "Low", "Close", "Adj Close", "Closed"]
HASHES = "hashes.json"
REMOVED = "removed.txt"
MARKET_RECORDS = "records/markets"
# Fewer symbols than this are quicker to work out in one process.
MIN_SHARED = 40


def shard(symbol: str) -> str:
    """The file a symbol is in: its first two letters or digits, lowercased."""
    characters = [c.lower() for c in symbol if c.isascii() and c.isalnum()]
    return "".join(characters[:2]) or "0"


def folder(label: str) -> str:
    return label.lower()


def _round(value: float) -> float | None:
    if value is None or not math.isfinite(value):
        return None
    if value == 0:
        return 0.0
    digits = 6 - int(math.floor(math.log10(abs(value)))) - 1
    rounded = round(value, digits)
    return float(rounded) if digits > 0 else float(int(rounded))


def _numbers(series: pd.Series) -> list[float | None]:
    return [_round(float(value)) for value in series.to_numpy(dtype="float64")]


def _signals(ichimoku: pd.DataFrame) -> dict[str, tuple[list, list]]:
    """Each signal's direction and signed or unsigned count per bar, from the
    scans' own signal classes."""
    close = ichimoku["Close"]
    cloud = DataCloudSignal.getCloudDirection(close, ichimoku["senkou_span_a"], ichimoku["senkou_span_b"])
    tk = DataTKxSignal.getTKxDirection(ichimoku["tenkan_sen"], ichimoku["kijun_sen"])
    chikou = DataChikouSignal.getChikouSignal(close, ichimoku["High"], ichimoku["Low"])
    return {
        "cloud": (cloud, DataCloudSignal.getCloudSignalCount(cloud)),
        "tk": (tk, DataTKxSignal.getTKxSignalCount(tk)),
        "chikou": (chikou, DataChikouSignal.getChikouState(chikou)[0]),
    }


def states(ichimoku: pd.DataFrame, signals: dict[str, tuple[list, list]] | None = None) -> dict[str, np.ndarray]:
    """Each signal's state per bar: 1, -1 or 0. Chikou's is held through
    neutral bars (the sign of its signed count); TK's is held through ties
    already; the cloud's is 0 inside the cloud."""
    signals = signals or _signals(ichimoku)
    held_chikou = np.sign(pd.to_numeric(pd.Series(signals["chikou"][1]), errors="coerce").fillna(0).to_numpy())
    return {
        "cloud": np.asarray(signals["cloud"][0], dtype="int64"),
        "tk": np.asarray(signals["tk"][0], dtype="int64"),
        "chikou": held_chikou.astype("int64"),
    }


def changes(ichimoku: pd.DataFrame, signals: dict[str, tuple[list, list]] | None = None) -> list[tuple[int, str, int]]:
    """(position, signal, direction) of each bar that starts a new Cloud, TK
    or Chikou state: a direction of 1 or -1 on the first bar of its count, as
    the alerts read the scans' tables. The Chikou count is signed."""
    counts = signals or _signals(ichimoku)
    found = []
    for name, (directions, signal_counts) in counts.items():
        for position, (direction, count) in enumerate(zip(directions, signal_counts, strict=True)):
            if direction in (1, -1) and count is not None and math.isfinite(count) and abs(count) == 1:
                found.append((position, name, int(direction)))
    return sorted(found)


def _percent(value: float) -> float:
    return round(value * 100, 2)


def track_record(
    ichimoku: pd.DataFrame,
    found: list[tuple[int, str, int]],
    held: dict[str, np.ndarray] | None = None,
) -> dict[str, Any] | None:
    """How the close moved HORIZONS bars after each signal change, and after
    every bar, from the first bar with all the lines (the warm-up's states
    are not real changes). With ``held`` (``states``), also the changes the
    other two signals agreed with. None when no horizon fits."""
    close = ichimoku["Close"].to_numpy(dtype="float64")
    first = WARMUP + 1
    if len(close) <= first + min(HORIZONS):
        return None

    def moves(position: int) -> list[float | None]:
        start = close[position]
        return [
            close[position + h] / start - 1 if position + h < len(close) and start > 0 else None
            for h in HORIZONS
        ]

    base = []
    for h in HORIZONS:
        later = close[first + h:]
        now = close[first:len(close) - h] if h else close[first:]
        valid = (now > 0) & np.isfinite(now) & np.isfinite(later[:len(now)])
        change = later[:len(now)][valid] / now[valid] - 1
        base.append([int(change.size), int((change > 0).sum()), _percent(float(change.mean())) if change.size else 0.0])
    signals: dict[str, list[list[float]]] = {}
    for position, name, direction in found:
        if position < first:
            continue
        key = SIGNAL_NAMES[(name, direction)]
        keys = [key]
        if held is not None and all(
            held[other][position] == direction for other in ("cloud", "tk", "chikou") if other != name
        ):
            keys.append(f"{key}:agree")
        after = moves(position)
        for each in keys:
            cells = signals.setdefault(each, [[0, 0, 0.0] for _ in HORIZONS])
            for cell, move in zip(cells, after, strict=True):
                if move is None or not math.isfinite(move):
                    continue
                cell[0] += 1
                cell[1] += int(move * direction > 0)
                cell[2] += move
    for cells in signals.values():
        for cell in cells:
            cell[2] = _percent(cell[2] / cell[0]) if cell[0] else 0.0
    starts = pd.DatetimeIndex(pd.to_datetime(ichimoku.index, utc=True))
    return {
        "since": int(starts[first].timestamp()),
        "bars": int(len(close) - first),
        "h": list(HORIZONS),
        "base": base,
        "s": signals,
    }


def series(bars: pd.DataFrame, length: int = BARS) -> dict[str, list] | None:
    """One symbol's chart lines from its closed bars (oldest first), or None."""
    bars = bars.dropna(subset=["Close"]).sort_values("Datetime")
    # Every bar: the track record covers them all, and a state the shown bars
    # inherit (TK and Chikou hold through level bars) begins inside the data.
    bars = bars.drop_duplicates("Datetime", keep="last")
    if bars.empty:
        return None
    prices = bars.set_index("Datetime")[["Open", "High", "Low", "Close", "Adj Close"]]
    if prices["Adj Close"].isna().all():
        prices = prices.drop(columns="Adj Close")
    else:
        prices["Adj Close"] = prices["Adj Close"].fillna(prices["Close"])
    ichimoku = calculate_ichimoku(adjust_for_dividends(prices).copy())
    shown = ichimoku.tail(length)
    # The cloud ahead of the last bar: today's (Tenkan + Kijun) / 2 and the
    # 52-bar midpoint, before tapy moves them 26 bars on.
    tail = ichimoku.tail(AHEAD)
    high = ichimoku["High"].rolling(52).max().tail(AHEAD)
    low = ichimoku["Low"].rolling(52).min().tail(AHEAD)
    starts = pd.DatetimeIndex(pd.to_datetime(shown.index, utc=True))
    first = len(ichimoku) - len(shown)
    # The first bar read has no bar before it, so it always "starts" a state.
    signals = _signals(ichimoku)
    found = changes(ichimoku, signals)
    events = [
        [position - first, name, direction]
        for position, name, direction in found
        if position >= max(first, 1)
    ]
    return {
        "t": [int(stamp.timestamp()) for stamp in starts],
        "o": _numbers(shown["Open"]),
        "h": _numbers(shown["High"]),
        "l": _numbers(shown["Low"]),
        "c": _numbers(shown["Close"]),
        "n": _numbers(shown["tenkan_sen"]),
        "k": _numbers(shown["kijun_sen"]),
        "a": _numbers(shown["senkou_span_a"]),
        "b": _numbers(shown["senkou_span_b"]),
        "fa": _numbers((tail["tenkan_sen"] + tail["kijun_sen"]) / 2),
        "fb": _numbers((high + low) / 2),
        "e": events,
        "r": track_record(ichimoku, found, states(ichimoku, signals)),
    }


def read_table(path: Path) -> pd.DataFrame:
    table = pd.read_parquet(path)
    missing = [c for c in COLUMNS if c not in table.columns and c != "Adj Close"]
    if missing:
        raise ValueError(f"{path}: no {', '.join(missing)} column")
    if "Adj Close" not in table.columns:
        table["Adj Close"] = float("nan")
    table = table[COLUMNS]
    return table[table["Closed"].astype(bool)]


def _charts(table: pd.DataFrame, length: int) -> dict[str, tuple[dict[str, list] | None, str]]:
    """Symbol -> (its chart or None, the error that stopped it or "")."""
    charts: dict[str, tuple[dict[str, list] | None, str]] = {}
    for symbol, bars in table.groupby("Symbol", observed=True, sort=False):
        try:
            charts[str(symbol)] = series(bars, length), ""
        except Exception:
            charts[str(symbol)] = None, traceback.format_exc()
    return charts


def _all_charts(
    table: pd.DataFrame, symbols: list[str], length: int, pool: Executor | None, workers: int
) -> dict[str, tuple[dict[str, list] | None, str]]:
    """``_charts`` of these symbols, shared between the pool's processes."""
    table = table[table["Symbol"].isin(symbols)]
    if pool is None or len(symbols) < MIN_SHARED:
        return _charts(table, length)
    # Several parts per process, so one slow part doesn't hold up the rest.
    parts = min(workers * 4, len(symbols))
    tables = [table[table["Symbol"].isin(symbols[n::parts])] for n in range(parts)]
    charts: dict[str, tuple[dict[str, list] | None, str]] = {}
    for part in pool.map(_charts, tables, [length] * parts):
        charts.update(part)
    return charts


@functools.cache
def _code_version() -> str:
    """Changes with anything that could change a chart made from the same bars."""
    digest = hashlib.sha256(f"{sys.version} {np.__version__} {pd.__version__}".encode())
    package = Path(cloud_signal.__file__).parent
    for path in [Path(__file__), *sorted((package / "mvc" / "core").glob("*.py"))]:
        digest.update(path.name.encode() + b"\0" + path.read_bytes())
    lock = package.parent / "poetry.lock"
    if lock.is_file():
        digest.update(lock.read_bytes())
    return digest.hexdigest()


def _load_cached(path: Path | None, key: str) -> dict[str, Any] | None:
    """The charts kept for a bars file, if they were made from these bars."""
    if path is None or not path.is_file():
        return None
    try:
        kept = json.loads(gzip.decompress(path.read_bytes()))
        if kept["key"] == key and isinstance(kept["names"], list) and isinstance(kept["charts"], dict):
            return kept
    except (OSError, EOFError, ValueError, KeyError, TypeError):
        logger.warning("%s is not readable: working its charts out again", path)
    return None


def _file_charts(
    path: Path,
    cached: Path | None,
    wanted: Callable[[str], bool],
    length: int,
    pool: Executor | None,
    workers: int,
) -> dict[str, dict[str, list] | None]:
    """The charts of a bars file's wanted symbols, in the file's order."""
    key = hashlib.sha256(
        f"{_code_version()} {length} ".encode() + path.read_bytes()
    ).hexdigest()
    kept = _load_cached(cached, key)
    table = None
    if kept is None:
        table = read_table(path)
        names = [str(symbol) for symbol in table["Symbol"].dropna().unique()]
        kept = {"key": key, "names": names, "charts": {}}
    charts = kept["charts"]
    # Also those another market had when the file was kept, and failed ones.
    missing = [name for name in kept["names"] if name not in charts and wanted(name)]
    if missing:
        table = read_table(path) if table is None else table
        for name, (chart, error) in _all_charts(table, missing, length, pool, workers).items():
            if error:
                logger.error("%s: no chart for %s\n%s", path, name, error)
            else:
                charts[name] = chart
    if cached is not None and (missing or not cached.is_file()):
        cached.parent.mkdir(parents=True, exist_ok=True)
        body = json.dumps(kept, separators=(",", ":")).encode()
        cached.write_bytes(gzip.compress(body, compresslevel=3, mtime=0))
    return {name: charts.get(name) for name in kept["names"] if wanted(name)}


def build(
    bars_root: Path,
    specs: list[MarketSpec],
    now: datetime | None = None,
    length: int = BARS,
    cache: Path | None = None,
    workers: int = 1,
) -> dict[str, dict[str, Any]]:
    """``<timeframe>/<shard>`` -> document."""
    if workers > 1:
        with ProcessPoolExecutor(workers) as pool:
            return _build(bars_root, specs, now, length, cache, pool, workers)
    return _build(bars_root, specs, now, length, cache, None, 1)


def _build(
    bars_root: Path,
    specs: list[MarketSpec],
    now: datetime | None,
    length: int,
    cache: Path | None,
    pool: Executor | None,
    workers: int,
) -> dict[str, dict[str, Any]]:
    found: dict[str, dict[str, dict[str, list]]] = {}
    for spec in specs:
        for timeframe in spec.timeframes:
            interval = INTERVALS.get(timeframe.key)
            path = bars_root / interval / f"{spec.file_prefix}.parquet" if interval else None
            if path is None or not path.is_file():
                continue
            charts = found.get(timeframe.label, {})

            def wanted(symbol: str, charts: dict[str, dict[str, list]] = charts) -> bool:
                key = symbol.replace("/", "")
                return bool(key) and key not in charts  # the first market with this timeframe wins

            kept = cache / str(interval) / f"{spec.file_prefix}.json.gz" if cache else None
            try:
                lines = _file_charts(path, kept, wanted, length, pool, workers)
            except (OSError, ValueError) as error:
                logger.warning("%s %s: %s", spec.name, timeframe.label, error)
                continue
            found[timeframe.label] = charts
            for symbol, chart in lines.items():
                if chart:
                    charts.setdefault(symbol.replace("/", ""), chart)
    stamp = (now or datetime.now(UTC)).astimezone(UTC).isoformat(timespec="seconds")
    documents: dict[str, dict[str, Any]] = {}
    for label, charts in found.items():
        for key in sorted(charts):
            name = f"{folder(label)}/{shard(key)}"
            document = documents.setdefault(
                name, {"version": FORMAT_VERSION, "generated_at": stamp, "symbols": {}}
            )
            document["symbols"][key] = charts[key]
    return documents


def market_records(
    documents: dict[str, dict[str, Any]],
    dashboard: dict[str, Any],
    now: datetime | None = None,
) -> dict[str, Any]:
    """The track records of each market's symbols, added up per timeframe."""
    records: dict[str, dict[str, dict[str, Any]]] = {}
    for name, document in documents.items():
        if "/" not in name or name == MARKET_RECORDS:
            continue
        for key, chart in document.get("symbols", {}).items():
            record = chart.get("r")
            item = dashboard.get("symbols", {}).get(key)
            if not record or not isinstance(item, dict):
                continue
            label = _label(name.split("/")[0], dashboard)
            for slug in item.get("markets") or []:
                total = records.setdefault(str(slug), {}).setdefault(label, {
                    "symbols": 0, "bars": 0, "since": record["since"], "h": list(record["h"]),
                    "base": [[0, 0, 0.0] for _ in record["h"]], "s": {},
                })
                if total["h"] != list(record["h"]):
                    continue
                total["symbols"] += 1
                total["bars"] += record["bars"]
                total["since"] = min(total["since"], record["since"])
                _add(total["base"], record["base"])
                for signal, cells in record["s"].items():
                    _add(total["s"].setdefault(signal, [[0, 0, 0.0] for _ in cells]), cells)
    for timeframes in records.values():
        for total in timeframes.values():
            for cells in [total["base"], *total["s"].values()]:
                for cell in cells:
                    cell[2] = round(cell[2] / cell[0], 2) if cell[0] else 0.0
    stamp = (now or datetime.now(UTC)).astimezone(UTC).isoformat(timespec="seconds")
    return {"version": FORMAT_VERSION, "generated_at": stamp,
            "markets": {slug: records[slug] for slug in sorted(records)}}


def _label(name: str, dashboard: dict[str, Any]) -> str:
    """A timeframe's label (``1D``) from its folder name (``1d``)."""
    for label in dashboard.get("timeframes") or []:
        if folder(str(label)) == name:
            return str(label)
    return name.upper()


def _add(total: list[list[float]], cells: list[list[float]]) -> None:
    """Add a symbol's [n, went its way, mean %] cells; the mean is kept as a
    sum (mean × n) until all symbols are in."""
    for into, cell in zip(total, cells, strict=False):
        into[0] += int(cell[0])
        into[1] += int(cell[1])
        into[2] += float(cell[2]) * int(cell[0])


def _digest(document: dict[str, Any]) -> str:
    # generated_at changes every run; the hash is of the contents alone.
    contents = document["symbols"] if "symbols" in document else {
        key: value for key, value in document.items() if key != "generated_at"
    }
    body = json.dumps(contents, separators=(",", ":"), sort_keys=True)
    return hashlib.sha256(body.encode()).hexdigest()


def write(
    documents: dict[str, dict[str, Any]],
    out: Path,
    previous: dict[str, str] | None = None,
) -> tuple[int, list[str]]:
    """Write the changed files and hashes.json; (files written, files removed)."""
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    previous = previous or {}
    hashes: dict[str, str] = {}
    written = 0
    for name in sorted(documents):
        digest = _digest(documents[name])
        hashes[name] = digest
        if previous.get(name) == digest:
            continue
        path = out / f"{name}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(documents[name], separators=(",", ":")), encoding="utf-8")
        written += 1
    removed = sorted(set(previous) - set(hashes))
    (out / HASHES).write_text(json.dumps(hashes, indent=0, sort_keys=True), encoding="utf-8")
    (out / REMOVED).write_text("".join(f"{name}\n" for name in removed), encoding="utf-8")
    return written, removed


def load_hashes(path: Path | None) -> dict[str, str]:
    if path is None or not path.is_file():
        return {}
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        logger.warning("%s is not readable: writing every chart file", path)
        return {}
    return {str(k): str(v) for k, v in loaded.items()} if isinstance(loaded, dict) else {}


def load_dashboard(path: Path | None) -> dict[str, Any] | None:
    if path is None:
        return None
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        logger.warning("%s is not readable: no market track records", path)
        return None
    return loaded if isinstance(loaded, dict) and isinstance(loaded.get("symbols"), dict) else None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--bars", type=Path, required=True, help="folder of <interval>/<prefix>.parquet")
    parser.add_argument("--out", type=Path, required=True, help="directory to write")
    parser.add_argument("--previous", type=Path, help="the last run's hashes.json")
    parser.add_argument("--config", type=Path, help="markets.toml (default: the project's)")
    parser.add_argument("--dashboard", type=Path, help="dashboard symbols.json, for the market track records")
    parser.add_argument("--cache", type=Path, help="folder of finished charts kept between runs")
    parser.add_argument("--workers", type=int, default=os.process_cpu_count() or 1,
                        help="processes to share the work between (default: one per processor)")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")

    documents = build(args.bars, load_markets(args.config), cache=args.cache, workers=args.workers)
    if not documents:
        logger.error("No shared bars under %s: not writing empty chart files", args.bars)
        return 1
    dashboard = load_dashboard(args.dashboard)
    if dashboard:
        documents[MARKET_RECORDS] = market_records(documents, dashboard)
    previous = load_hashes(args.previous)
    if not dashboard:
        # Keep the last market records rather than deleting them.
        previous.pop(MARKET_RECORDS, None)
    written, removed = write(documents, args.out, previous)
    count = sum(len(d.get("symbols", {})) for d in documents.values())
    logger.info(
        "%d charts in %d files: %d changed, %d removed, written to %s",
        count, len(documents), written, len(removed), args.out,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
