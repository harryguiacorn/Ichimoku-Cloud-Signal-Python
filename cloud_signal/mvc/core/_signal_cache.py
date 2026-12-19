import pandas as pd

from cloud_signal.cache import get_cached_dataframe, save_cached_dataframe

SIGNAL_CACHE_VERSION = "signal-v1"


def _identity(signal: str, symbol: str) -> str:
    return f"{symbol.strip().upper()}::{signal}"


def get_cached_signal(
    signal: str,
    symbol: str,
    source: pd.DataFrame,
    *,
    fingerprint: str | None = None,
) -> pd.DataFrame | None:
    return get_cached_dataframe(
        f"signal_{signal}",
        _identity(signal, symbol),
        source,
        SIGNAL_CACHE_VERSION,
        fingerprint=fingerprint,
    )


def save_cached_signal(
    signal: str,
    symbol: str,
    source: pd.DataFrame,
    result: pd.DataFrame,
    columns: list[str],
    *,
    fingerprint: str | None = None,
) -> None:
    save_cached_dataframe(
        f"signal_{signal}",
        _identity(signal, symbol),
        source,
        result[columns],
        SIGNAL_CACHE_VERSION,
        fingerprint=fingerprint,
    )
