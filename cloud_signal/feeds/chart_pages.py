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
workflow uploads only what changed. The pro site reads
``/api/premium/charts/<timeframe>/<shard>``. Run it from the project root:

    python -m cloud_signal.feeds.chart_pages --bars bars --out build/charts
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import math
import shutil
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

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


def build(
    bars_root: Path,
    specs: list[MarketSpec],
    now: datetime | None = None,
    length: int = BARS,
) -> dict[str, dict[str, Any]]:
    """``<timeframe>/<shard>`` -> document."""
    found: dict[str, dict[str, dict[str, list]]] = {}
    for spec in specs:
        for timeframe in spec.timeframes:
            interval = INTERVALS.get(timeframe.key)
            path = bars_root / interval / f"{spec.file_prefix}.parquet" if interval else None
            if path is None or not path.is_file():
                continue
            try:
                table = read_table(path)
            except (OSError, ValueError) as error:
                logger.warning("%s %s: %s", spec.name, timeframe.label, error)
                continue
            charts = found.setdefault(timeframe.label, {})
            for symbol, bars in table.groupby("Symbol", observed=True, sort=False):
                key = str(symbol).replace("/", "")
                if not key or key in charts:
                    continue  # the first market with this timeframe wins
                try:
                    lines = series(bars, length)
                except Exception:
                    logger.exception("%s %s: no chart for %s", spec.name, timeframe.label, key)
                    continue
                if lines:
                    charts[key] = lines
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
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")

    documents = build(args.bars, load_markets(args.config))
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
