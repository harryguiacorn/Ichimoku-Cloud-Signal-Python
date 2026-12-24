"""Content-addressed cache for market data, indicators and signals.

DataFrames are stored as Parquet (exact dtypes and time zones, compact, fast).
Entries written by older versions as CSV are still read, so switching formats
does not force a cold re-download; they are replaced on the next write.
JSON payloads (provider API responses) are stored as JSON.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import shutil
import tempfile
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from threading import Lock
from typing import Any, TypeGuard

import pandas as pd

from cloud_signal.paths import PROJECT_ROOT

logger = logging.getLogger(__name__)

_METRICS: Counter[str] = Counter()
_METRICS_LOCK = Lock()
_FRAME_SUFFIXES = (".parquet", ".csv")
# Results kept per cache key. A symbol's signals are cached under one key for
# all of its timeframes, so keep at least one entry per timeframe (five).
ENTRIES_PER_KEY = 6


def cache_root() -> Path:
    configured = os.environ.get("CLOUD_SIGNAL_CACHE_DIR")
    root = Path(configured) if configured else PROJECT_ROOT / ".cache" / "cloud_signal"
    if not root.is_absolute():
        root = PROJECT_ROOT / root
    return root


def frame_fingerprint(data: pd.DataFrame) -> str:
    digest = hashlib.sha256()
    digest.update(repr(tuple(data.columns)).encode("utf-8"))
    digest.update(repr(tuple(str(dtype) for dtype in data.dtypes)).encode("utf-8"))
    digest.update(pd.util.hash_pandas_object(data, index=True).to_numpy().tobytes())
    return digest.hexdigest()


def _record(name: str, amount: int = 1) -> None:
    with _METRICS_LOCK:
        _METRICS[name] += amount


def record_metric(name: str, amount: int = 1) -> None:
    _record(name, amount)


def _identity_directory(namespace: str, identity: str) -> Path:
    identity_hash = hashlib.sha256(identity.encode("utf-8")).hexdigest()
    return cache_root() / namespace / identity_hash


def _atomic_write(path: Path, write) -> None:
    """Write through a temporary file in the same folder, then rename."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        suffix=".tmp", dir=path.parent, delete=False
    ) as temporary:
        temporary_path = Path(temporary.name)
    try:
        write(temporary_path)
        os.replace(temporary_path, path)
    finally:
        temporary_path.unlink(missing_ok=True)


def _write_frame(path: Path, data: pd.DataFrame) -> None:
    frame = data.copy(deep=False)
    frame.columns = [str(column) for column in frame.columns]
    _atomic_write(path, lambda target: frame.to_parquet(target, index=True))
    _record("cache.bytes_written", path.stat().st_size)


def _write_json(path: Path, payload: Any) -> None:
    def write(target: Path) -> None:
        target.write_text(json.dumps(payload, sort_keys=True), encoding="utf-8")

    _atomic_write(path, write)


def _read_metadata(directory: Path) -> dict[str, Any] | None:
    metadata_path = directory / "latest.json"
    try:
        return json.loads(metadata_path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, json.JSONDecodeError):
        logger.warning(
            "Ignoring unreadable cache metadata %s", metadata_path, exc_info=True
        )
        return None


def _valid_filename(filename: Any, version: str) -> TypeGuard[str]:
    return (
        isinstance(filename, str)
        and Path(filename).name == filename
        and filename.startswith(f"{version}-")
    )


def _prune(directory: Path, version: str, keep: str, entries: int = 1) -> None:
    """Delete all but the ``entries`` most recently used files (and ``keep``)."""
    candidates = [
        path
        for path in directory.glob(f"{version}-*")
        if path.name != keep and path.suffix in (*_FRAME_SUFFIXES, ".json")
    ]
    candidates.sort(key=lambda path: path.stat().st_mtime, reverse=True)
    for path in candidates[max(entries - 1, 0):]:
        path.unlink(missing_ok=True)


def _restore_dtypes(data: pd.DataFrame, metadata: dict[str, Any]) -> None:
    dtypes = metadata.get("dtypes")
    if not isinstance(dtypes, list) or len(dtypes) != len(data.columns):
        return
    for column, dtype in zip(data.columns, dtypes):
        try:
            data[column] = data[column].astype(dtype)
        except (TypeError, ValueError):
            logger.warning(
                "Unable to restore cached dtype %s for column %s", dtype, column
            )


def _read_frame(path: Path, metadata: dict[str, Any] | None) -> pd.DataFrame | None:
    try:
        if path.suffix == ".parquet":
            data = pd.read_parquet(path)
        else:  # legacy CSV entry
            data = pd.read_csv(path, index_col=0)
            if metadata:
                _restore_dtypes(data, metadata)
                if metadata.get("index_type") == "DatetimeIndex":
                    data.index = pd.to_datetime(
                        data.index, utc=True, errors="coerce"
                    )
                if metadata.get("index_name"):
                    data.index.name = metadata["index_name"]
    except (OSError, ValueError, pd.errors.ParserError, pd.errors.EmptyDataError):
        logger.warning("Ignoring unreadable cache entry %s", path, exc_info=True)
        return None
    _record("cache.bytes_read", path.stat().st_size)
    return data


def _frame_metadata(data: pd.DataFrame, version: str, filename: str, fingerprint: str) -> dict[str, Any]:
    return {
        "version": version,
        "source_fingerprint": fingerprint,
        "file": filename,
        "updated_at": datetime.now(UTC).isoformat(),
        "index_type": type(data.index).__name__,
        "index_name": data.index.name,
        "dtypes": [str(dtype) for dtype in data.dtypes],
    }


# --------------------------------------------------------------------- JSON


def get_cached_json(
    namespace: str,
    identity: str,
    version: str,
    max_age_seconds: int,
    *,
    allow_stale: bool = False,
) -> tuple[Any, datetime, bool] | None:
    directory = _identity_directory(namespace, identity)
    metadata = _read_metadata(directory)
    filename = metadata.get("file") if metadata else None
    if not metadata or metadata.get("version") != version or not _valid_filename(filename, version):
        _record(f"{namespace}.miss")
        return None

    try:
        fetched_at = datetime.fromisoformat(metadata["fetched_at"])
        if fetched_at.tzinfo is None:
            fetched_at = fetched_at.replace(tzinfo=UTC)
        data_path = directory / filename
        payload = json.loads(data_path.read_text(encoding="utf-8"))
    except (KeyError, OSError, TypeError, ValueError):
        logger.warning(
            "Ignoring unreadable cached JSON in %s", directory, exc_info=True
        )
        _record(f"{namespace}.miss")
        return None

    age = (datetime.now(UTC) - fetched_at).total_seconds()
    is_fresh = age <= max_age_seconds
    if not is_fresh and not allow_stale:
        _record(f"{namespace}.miss")
        return None

    _record(f"{namespace}.hit" if is_fresh else f"{namespace}.stale")
    _record("cache.bytes_read", data_path.stat().st_size)
    return payload, fetched_at, is_fresh


def save_cached_json(
    namespace: str,
    identity: str,
    payload: Any,
    version: str,
    *,
    fetched_at: datetime | None = None,
) -> None:
    directory = _identity_directory(namespace, identity)
    digest = hashlib.sha256(
        json.dumps(payload, sort_keys=True).encode("utf-8")
    ).hexdigest()
    filename = f"{version}-{digest}.json"
    data_path = directory / filename
    if not data_path.is_file():
        _write_json(data_path, payload)
        _record("cache.bytes_written", data_path.stat().st_size)
    now = datetime.now(UTC)
    _write_json(
        directory / "latest.json",
        {
            "version": version,
            "file": filename,
            "fetched_at": (fetched_at or now).isoformat(),
            "updated_at": now.isoformat(),
        },
    )
    _prune(directory, version, filename)


# --------------------------------------------------------------- DataFrames


def get_cached_dataframe(
    namespace: str,
    identity: str,
    source: pd.DataFrame,
    version: str,
    *,
    fingerprint: str | None = None,
) -> pd.DataFrame | None:
    """Return the result cached for exactly this ``source`` frame, if any."""
    fingerprint = fingerprint or frame_fingerprint(source)
    directory = _identity_directory(namespace, identity)
    # Entries are content-addressed, so a key can hold several results.
    path = directory / f"{version}-{fingerprint}.parquet"
    metadata = None
    if not path.is_file():
        # Legacy CSV entries are found through latest.json.
        metadata = _read_metadata(directory)
        legacy = f"{version}-{fingerprint}.csv"
        if not metadata or metadata.get("file") != legacy:
            _record(f"{namespace}.miss")
            return None
        path = directory / legacy
    cached = _read_frame(path, metadata) if path.is_file() else None
    if cached is None or len(cached) != len(source.index):
        if cached is not None:
            logger.warning("Ignoring cache entry with mismatched rows: %s", path)
        _record(f"{namespace}.miss")
        return None
    cached.index = source.index
    os.utime(path)  # mark as recently used, so pruning keeps it
    _record(f"{namespace}.hit")
    return cached


def save_cached_dataframe(
    namespace: str,
    identity: str,
    source: pd.DataFrame,
    result: pd.DataFrame,
    version: str,
    *,
    fingerprint: str | None = None,
) -> None:
    """Cache ``result`` as the value computed from ``source``."""
    fingerprint = fingerprint or frame_fingerprint(source)
    _save_frame(
        namespace, identity, result, version, fingerprint, entries=ENTRIES_PER_KEY
    )


def get_latest_dataframe(
    namespace: str, identity: str, version: str
) -> tuple[pd.DataFrame, dict[str, Any]] | None:
    """Return the most recently saved frame for ``identity``, if any."""
    directory = _identity_directory(namespace, identity)
    metadata = _read_metadata(directory)
    if not metadata or metadata.get("version") != version:
        return None
    filename = metadata.get("file")
    if not _valid_filename(filename, version):
        logger.warning("Ignoring invalid cache filename in %s", directory)
        return None
    data_path = directory / filename
    if not data_path.is_file():
        return None
    data = _read_frame(data_path, metadata)
    if data is None:
        return None
    return data, metadata


def discard_cached(namespace: str, identity: str) -> None:
    """Delete everything cached for ``identity``, e.g. a replaced format."""
    shutil.rmtree(_identity_directory(namespace, identity), ignore_errors=True)


def save_latest_dataframe(
    namespace: str,
    identity: str,
    data: pd.DataFrame,
    version: str,
    *,
    fetched_at: datetime | None = None,
) -> None:
    _save_frame(
        namespace,
        identity,
        data,
        version,
        frame_fingerprint(data),
        fetched_at=fetched_at or datetime.now(UTC),
    )


def _save_frame(
    namespace: str,
    identity: str,
    data: pd.DataFrame,
    version: str,
    fingerprint: str,
    *,
    fetched_at: datetime | None = None,
    entries: int = 1,
) -> None:
    directory = _identity_directory(namespace, identity)
    filename = f"{version}-{fingerprint}.parquet"
    metadata = _frame_metadata(data, version, filename, fingerprint)
    if fetched_at is not None:
        metadata["fetched_at"] = fetched_at.isoformat()
    if (directory / filename).is_file():
        # Same content already stored: only refresh metadata when it matters.
        previous = _read_metadata(directory)
        if (
            previous
            and previous.get("file") == filename
            and fetched_at is None
        ):
            return
    else:
        _write_frame(directory / filename, data)
        _record(f"{namespace}.write")
    _write_json(directory / "latest.json", metadata)
    _prune(directory, version, filename, entries)


def log_cache_metrics() -> None:
    with _METRICS_LOCK:
        metrics = sorted(_METRICS.items())
        _METRICS.clear()
    if not metrics:
        return
    logger.info(
        "Cache and workload metrics: %s",
        ", ".join(f"{name}={value}" for name, value in metrics),
    )
