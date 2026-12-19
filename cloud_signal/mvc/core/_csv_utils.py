"""Per-symbol signal output: the latest-signal store and optional debug files.

The aggregators only need the latest row of each symbol's signal, so that row
is kept in a small SQLite store per data directory. Full-history CSVs
(``<SYMBOL>_cloudCount.csv`` and friends) are only written when
``CLOUD_SIGNAL_WRITE_DEBUG_FILES`` is enabled, because nothing in the
pipeline reads them and they dominate disk and run time on large markets.
"""

import atexit
import json
import logging
import math
import os
import sqlite3
from pathlib import Path
from threading import RLock

import pandas as pd

logger = logging.getLogger(__name__)

_LATEST_SIGNAL_CONNECTIONS: dict[Path, sqlite3.Connection] = {}
_LATEST_SIGNAL_LOCK = RLock()
_SIGNAL_FILE_SUFFIXES = {
    "_cloudCount": "cloud",
    "_tkxCount": "tkx",
    "_chikouCount": "chikou",
}
_TRUE_VALUES = {"1", "true", "yes", "on"}
PRICE_SIGNIFICANT_DIGITS = 6


def debug_files_enabled() -> bool:
    """Whether to write full-history per-symbol CSVs for inspection."""
    value = os.getenv("CLOUD_SIGNAL_WRITE_DEBUG_FILES", "")
    return value.strip().lower() in _TRUE_VALUES


def round_significant(value, digits: int = PRICE_SIGNIFICANT_DIGITS):
    """Round a price to significant figures so sub-cent prices survive."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return value
    if not math.isfinite(number) or number == 0:
        return number
    decimals = digits - 1 - math.floor(math.log10(abs(number)))
    return round(number, max(decimals, 0))


def _round_close(data: pd.DataFrame) -> pd.DataFrame:
    if "Close" not in data.columns:
        return data
    data = data.copy()
    data["Close"] = data["Close"].map(round_significant)
    return data


def latest_csv_path(path: str) -> Path:
    source_path = Path(path)
    latest_path = source_path.with_name(
        f"{source_path.stem}_latest{source_path.suffix}"
    )
    return latest_path if latest_path.exists() else source_path


def write_signal_outputs(data: pd.DataFrame, header: list, path: str) -> None:
    """Record a symbol's signal: latest row always, full history if enabled."""
    output = data[header]
    if debug_files_enabled():
        _round_close(output).to_csv(path, index=False)
        write_latest_row(output, path)
    else:
        update_latest_signal_store(output, Path(path))


def write_latest_row(data: pd.DataFrame, path: str) -> None:
    source_path = Path(path)
    latest_path = source_path.with_name(
        f"{source_path.stem}_latest{source_path.suffix}"
    )
    _round_close(data.tail(1)).to_csv(latest_path, index=False)
    update_latest_signal_store(data, source_path)


def _signal_type_and_symbol(path: Path) -> tuple[str, str] | None:
    for suffix, signal in _SIGNAL_FILE_SUFFIXES.items():
        if path.stem.endswith(suffix):
            return signal, path.stem[: -len(suffix)]
    return None


def _latest_signal_connection(directory: Path) -> sqlite3.Connection:
    # Key by absolute path: a relative data path names a different store
    # whenever the working directory changes.
    database_path = (Path(directory) / ".latest_signals.sqlite3").absolute()
    with _LATEST_SIGNAL_LOCK:
        connection = _LATEST_SIGNAL_CONNECTIONS.get(database_path)
        if connection is None:
            database_path.parent.mkdir(parents=True, exist_ok=True)
            connection = sqlite3.connect(database_path, timeout=30)
            # A derived, rebuildable store: favour speed over durability.
            connection.execute("PRAGMA journal_mode=WAL")
            connection.execute("PRAGMA synchronous=OFF")
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS latest_signals (
                    signal TEXT NOT NULL,
                    symbol TEXT NOT NULL,
                    payload TEXT NOT NULL,
                    PRIMARY KEY (signal, symbol)
                )
                """
            )
            connection.commit()
            _LATEST_SIGNAL_CONNECTIONS[database_path] = connection
        return connection


def update_latest_signal_store(data: pd.DataFrame, path: Path) -> None:
    identity = _signal_type_and_symbol(path)
    if identity is None or data.empty:
        return
    signal, symbol = identity
    latest = _round_close(data.tail(1))
    for column in latest.columns:
        if pd.api.types.is_datetime64_any_dtype(latest[column]):
            latest[column] = latest[column].astype(str)
    payload = latest.to_json(
        orient="records", date_format="iso", double_precision=15
    )
    with _LATEST_SIGNAL_LOCK:
        _latest_signal_connection(path.parent).execute(
            """
            INSERT INTO latest_signals (signal, symbol, payload)
            VALUES (?, ?, ?)
            ON CONFLICT(signal, symbol) DO UPDATE SET payload = excluded.payload
            """,
            (signal, symbol, payload),
        )


def flush_latest_signal_store() -> None:
    """Commit pending latest-signal writes in every open store."""
    with _LATEST_SIGNAL_LOCK:
        for connection in _LATEST_SIGNAL_CONNECTIONS.values():
            connection.commit()


def read_latest_signal_data(
    symbols: list[str], csv_path: str, suffix: str, signal: str
) -> dict[str, pd.DataFrame]:
    directory = Path(csv_path)
    data_by_symbol: dict[str, pd.DataFrame] = {}
    if (directory / ".latest_signals.sqlite3").is_file():
        with _LATEST_SIGNAL_LOCK:
            connection = _latest_signal_connection(directory)
            connection.commit()
            rows = connection.execute(
                "SELECT symbol, payload FROM latest_signals WHERE signal = ?",
                (signal,),
            ).fetchall()
        stored = dict(rows)
        for symbol in symbols:
            payload = stored.get(str(symbol).strip())
            if payload is None:
                continue
            try:
                records = json.loads(payload)
            except json.JSONDecodeError:
                logger.warning(
                    "Ignoring malformed latest signal row for %s",
                    symbol,
                    exc_info=True,
                )
                continue
            if records:
                data_by_symbol[str(symbol).strip()] = pd.DataFrame(records)

    # Fall back to sidecar CSVs (debug output or older runs) and migrate them.
    for symbol in symbols:
        symbol = str(symbol).strip()
        if not symbol or symbol.lower() == "nan" or symbol in data_by_symbol:
            continue
        source_path = directory / f"{symbol}{suffix}.csv"
        try:
            data = pd.read_csv(latest_csv_path(str(source_path)))
        except FileNotFoundError:
            logger.debug("Latest signal file not found: %s", source_path)
            continue
        if data.empty:
            continue
        data_by_symbol[symbol] = data
        update_latest_signal_store(data, source_path)
    flush_latest_signal_store()
    return data_by_symbol


@atexit.register
def _close_latest_signal_connections() -> None:
    with _LATEST_SIGNAL_LOCK:
        for connection in _LATEST_SIGNAL_CONNECTIONS.values():
            connection.commit()
            connection.close()
        _LATEST_SIGNAL_CONNECTIONS.clear()
