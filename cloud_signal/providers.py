"""Market data providers: each returns {symbol: OHLC frame} for a timeframe.

Yahoo goes through ``DataPandasMVC.Model`` (shared, incrementally refreshed
cache). The Kraken and Oanda providers wrap their API clients, which keep their
own JSON response caches. One failing symbol never stops the others.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pandas as pd

from cloud_signal.mvc.core._csv_utils import debug_files_enabled
from cloud_signal.mvc.core.DataPandasMVC import Model as YahooModel
from cloud_signal.mvc.core.kraken.DataKrakenAPI import Controller as KrakenController
from cloud_signal.mvc.core.kraken.DataKrakenAPI import KrakenAPIError
from cloud_signal.mvc.core.kraken.DataKrakenAPI import Model as KrakenModel
from cloud_signal.mvc.core.kraken.DataKrakenAPI import View as KrakenView
from cloud_signal.mvc.core.oanda.DataOandaAPI import DataOandaAPI

logger = logging.getLogger(__name__)

# Requests in flight at once. Oanda allows over 100 a second. Kraken's public
# limit is much lower, and a refused symbol would be left out of the scan.
OANDA_WORKERS = 6
KRAKEN_WORKERS = 2
KRAKEN_LIMIT_RETRIES = 2
KRAKEN_LIMIT_RETRY_SECONDS = 5.0


def read_symbols(asset_list: str) -> list[str]:
    """Symbols exactly as the provider expects them (slashes kept)."""
    data = pd.read_csv(asset_list)
    symbols = data["symbol"].dropna().astype(str).str.strip()
    # dict.fromkeys drops repeated symbols and keeps the list order.
    return list(
        dict.fromkeys(s for s in symbols if s and s.lower() != "nan")
    )


def _key(symbol: str) -> str:
    """File and table key for a symbol: no slashes."""
    return symbol.replace("/", "")


def _save_debug(frame: pd.DataFrame, data_path: str, key: str, **kwargs) -> None:
    if debug_files_enabled():
        frame.to_csv(Path(data_path) / f"{key}.csv", **kwargs)


def _mark_fetched(frame: pd.DataFrame, client) -> None:
    """Note on the frame when its candles were downloaded (see shared_bars)."""
    fetched_at = getattr(client, "fetched_at", None)
    if fetched_at is not None:
        frame.attrs["fetched_at"] = fetched_at.isoformat()


def fetch_yahoo(symbols, interval, lookback, data_path, model=None):
    model = model or YahooModel(data_path, "", interval, lookback, True)
    model.symbols = [_key(symbol) for symbol in symbols]
    return model.getLatestDataFromYahooByYFinance(
        model.symbols, lookback, interval
    )


def _fetch_each(
    fetch_one: Callable[[str], pd.DataFrame | None], symbols: Iterable[str], workers: int
) -> dict[str, pd.DataFrame]:
    """``fetch_one`` for every symbol, a few at once; results in the list's order."""
    symbols = list(symbols)
    with ThreadPoolExecutor(max_workers=workers) as pool:
        frames = list(pool.map(fetch_one, symbols))
    return {
        _key(symbol): frame
        for symbol, frame in zip(symbols, frames)
        if frame is not None
    }


def _run_kraken(symbol: str, interval, lookback) -> KrakenModel:
    """Download one symbol, waiting and asking again when Kraken is rate limiting."""
    for attempt in range(KRAKEN_LIMIT_RETRIES + 1):
        model = KrakenModel(
            time_frame=interval, instrument=symbol, lookbackPeriod=lookback
        )
        try:
            KrakenController(model, KrakenView()).run()
            limited = getattr(model.response, "status_code", None) == 429
        except KrakenAPIError as error:
            limited = "Too many requests" in str(error)
            if not limited or attempt == KRAKEN_LIMIT_RETRIES:
                raise
        if not limited:
            break
        if attempt < KRAKEN_LIMIT_RETRIES:
            logger.warning("Kraken is rate limiting; asking again for %s", symbol)
            time.sleep(KRAKEN_LIMIT_RETRY_SECONDS * (attempt + 1))
    return model


def fetch_kraken(symbols, interval, lookback, data_path):
    def fetch_one(symbol):
        try:
            model = _run_kraken(symbol, interval, lookback)
            frame = model.get_data()
        except KrakenAPIError as error:
            # Kraken's own reason, e.g. "Unknown asset pair"; no traceback.
            logger.error("Kraken download failed for %s: %s", symbol, error)
            return None
        except Exception:
            logger.exception("Kraken download failed for %s", symbol)
            return None
        if frame is None or frame.empty:
            logger.warning("No Kraken data for %s", symbol)
            return None
        _mark_fetched(frame, model)
        _save_debug(frame, data_path, _key(symbol))
        return frame

    return _fetch_each(fetch_one, symbols, KRAKEN_WORKERS)


def fetch_oanda(symbols, interval, lookback, data_path):
    def fetch_one(symbol):
        try:
            # A client per symbol: it holds the time of its last download.
            api = DataOandaAPI()
            payload = api.get_oanda_data(symbol, lookback, interval)
            frame = api.candles_to_frame(payload)
        except Exception:
            logger.exception("Oanda download failed for %s", symbol)
            return None
        _mark_fetched(frame, api)
        _save_debug(frame, data_path, _key(symbol), index=False)
        return frame

    return _fetch_each(fetch_one, symbols, OANDA_WORKERS)


FETCHERS = {
    "yahoo": fetch_yahoo,
    "kraken": fetch_kraken,
    "oanda": fetch_oanda,
}

# Provider interval code and lookback for each timeframe key.
# Ichimoku needs at least 52 + 26 bars, so every lookback must exceed 78.
PROVIDER_TIMEFRAMES = {
    "yahoo": {
        "1h": ("1h", "1y"),
        # Ten years is ample for Ichimoku and streak counts, and avoids
        # carrying decades of daily bars for long-listed stocks.
        "d": ("1d", "10y"),
        "w": ("1wk", "max"),
        "m": ("1mo", "max"),
    },
    "oanda": {
        "1h": ("H1", "300"),
        "4h": ("H4", "300"),
        "d": ("D", "300"),
        "w": ("W", "300"),
        "m": ("M", "300"),
    },
    "kraken": {
        "1h": ("60", "720"),
        "4h": ("240", "720"),
        "d": ("1440", "720"),
        "w": ("10080", "720"),
        "m": ("21600", "720"),
    },
}
