"""Content-addressed cache for downloaded market data.

Only what cannot be calculated again is kept. Indicators and signals are not:
saving and reading them takes longer than calculating them, and GitHub's runs
restore and save the whole cache every time.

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
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Lock
from typing import Any, TypeGuard

import pandas as pd

from cloud_signal.paths import PROJECT_ROOT

logger = logging.getLogger(__name__)

_METRICS: Counter[str] = Counter()
_METRICS_LOCK = Lock()
_FRAME_SUFFIXES = (".parquet", ".csv")
# Written by older versions; nothing reads them any more.
_RETIRED_NAMESPACES = ("ichimoku", "signal_cloud", "signal_tkx", "signal_chikou")
_DOWNLOAD_NAMESPACES = ("raw", "oanda_raw", "kraken_raw")
# Downloads that no scan has read for this long belong to symbols or regions
# that this cache no longer serves.
UNUSED_AFTER = timedelta(days=14)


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


def _prune(directory: Path, version: str, keep: str) -> None:
    """Delete every saved version but ``keep``."""
    for path in directory.glob(f"{version}-*"):
        if path.name != keep and path.suffix in (*_FRAME_SUFFIXES, ".json"):
            path.unlink(missing_ok=True)


def _mark_used(directory: Path) -> None:
    """Note that a scan read this entry, so ``prune_unused`` keeps it."""
    try:
        os.utime(directory / "latest.json")
    except OSError:
        logger.debug("Could not mark %s as used", directory, exc_info=True)


def prune_unused(now: datetime | None = None) -> int:
    """Delete retired results and downloads unused for ``UNUSED_AFTER``.

    Returns the bytes freed. An entry's ``latest.json`` is touched whenever it
    is read or written, so the bars of a symbol that is still scanned stay,
    even if its provider has stopped sending new ones.
    """
    root = cache_root()
    oldest = ((now or datetime.now(UTC)) - UNUSED_AFTER).timestamp()
    unwanted = [root / name for name in _RETIRED_NAMESPACES if (root / name).is_dir()]
    for name in _DOWNLOAD_NAMESPACES:
        for metadata in (root / name).glob("*/latest.json"):
            if metadata.stat().st_mtime < oldest:
                unwanted.append(metadata.parent)
    freed = 0
    for directory in unwanted:
        freed += sum(p.stat().st_size for p in directory.rglob("*") if p.is_file())
        shutil.rmtree(directory)
    logger.info("Pruned %d cache folders (%.1f MB)", len(unwanted), freed / 1e6)
    return freed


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

    _mark_used(directory)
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
    _mark_used(directory)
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
    _prune(directory, version, filename)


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


if __name__ == "__main__":
    # python -m cloud_signal.cache: run by scan.yml before it saves the cache.
    logging.basicConfig(level=logging.INFO)
    prune_unused()
