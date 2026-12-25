"""Yahoo Finance market data with incremental refresh and Ichimoku columns.

Raw bars are kept in the shared cache (``cloud_signal.cache``) and refreshed
incrementally: only bars after the latest cached one (plus a small overlap
for corrections) are downloaded. Ichimoku columns are cached per source frame
and recalculated incrementally when only recent bars changed.

Daily and longer bars are downloaded and cached without dividend adjustment
(with Yahoo's ``Adj Close``), because the shared bars are published that way;
the scans get the adjusted prices calculated from them, as yfinance would.
Yahoo's intraday bars have no dividend adjustment to begin with.

A split or dividend changes all of a symbol's older prices. When the overlap
shows one, the symbol's full lookback is downloaded again. With
``CLOUD_SIGNAL_FULL_REFRESH=1`` that is done for every symbol, which also fills
holes. Saved bars are never dropped before their replacement has arrived.
"""

import datetime
import logging
import os
import time
import warnings

import pandas as pd
import yfinance as yf
from tapy import Indicators

from cloud_signal.cache import (
    discard_cached,
    frame_fingerprint,
    get_cached_dataframe,
    get_latest_dataframe,
    record_metric,
    save_cached_dataframe,
    save_latest_dataframe,
)
from cloud_signal.mvc import Util
from cloud_signal.mvc.core._csv_utils import debug_files_enabled
from cloud_signal.patches import apply_patch

logger = logging.getLogger(__name__)

RAW_CACHE_VERSION = "yahoo-raw-v1"
ICHIMOKU_CACHE_VERSION = "tapy-ichimoku-v1"
ICHIMOKU_WARMUP_BARS = 104
ICHIMOKU_BACKWARD_SHIFT_BARS = 26
DOWNLOAD_BATCH_SIZE = int(os.getenv("CLOUD_SIGNAL_YAHOO_BATCH_SIZE", "50"))
DOWNLOAD_ATTEMPTS = 3
DOWNLOAD_BACKOFF_SECONDS = 5.0
FULL_REFRESH_VARIABLE = "CLOUD_SIGNAL_FULL_REFRESH"
# In a long download Yahoo leaves symbols out; ask again for those, later.
MISSING_RETRIES = 4
MISSING_RETRY_SECONDS = 30.0
# Old and new prices this far apart, by one steady ratio, are a split or
# dividend and not a corrected bar.
RESTATED_RATIO = 1e-4
# Share of the saved bars that a download must hold to replace them.
REPLACEMENT_COVERAGE = 0.98
OVERLAP_DAYS = {"1h": 7, "60m": 7, "1d": 14, "1wk": 60, "1mo": 180}
LOOKBACK_OFFSETS = {
    "1d": pd.DateOffset(days=1),
    "5d": pd.DateOffset(days=5),
    "1mo": pd.DateOffset(months=1),
    "3mo": pd.DateOffset(months=3),
    "6mo": pd.DateOffset(months=6),
    "1y": pd.DateOffset(years=1),
    "2y": pd.DateOffset(years=2),
    "5y": pd.DateOffset(years=5),
    "10y": pd.DateOffset(years=10),
}


INTRADAY_INTERVALS = {"1m", "2m", "5m", "15m", "30m", "60m", "90m", "1h"}
SHARED_INTRADAY_MAX_AGE = datetime.timedelta(minutes=15)


def _download_yahoo(**kwargs):
    with warnings.catch_warnings():
        pandas_warning = getattr(pd.errors, "Pandas4Warning", None)
        if pandas_warning is not None:
            warnings.filterwarnings(
                "ignore",
                category=pandas_warning,
                module=r"^yfinance(?:\.|$)",
            )
        return yf.download(**kwargs)


def _parse_time(value):
    if not value:
        return None
    try:
        parsed = datetime.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=datetime.UTC)


def adjust_for_dividends(data: pd.DataFrame) -> pd.DataFrame:
    """Dividend-adjusted OHLC, the same as yfinance's ``auto_adjust=True``."""
    if "Adj Close" not in data.columns:
        return data
    ratio = data["Adj Close"] / data["Close"]
    adjusted = data.drop(columns="Adj Close")
    for column in data.columns.intersection(["Open", "High", "Low"]):
        adjusted[column] = data[column] * ratio
    adjusted["Close"] = data["Adj Close"]
    return adjusted


def _no_bars(data) -> bool:
    return data is None or data.dropna().empty


def _utc_index(data: pd.DataFrame) -> pd.DataFrame:
    if isinstance(data.index, pd.DatetimeIndex):
        data = data.copy(deep=False)
        data.index = pd.to_datetime(data.index, utc=True, errors="coerce")
    return data


def full_refresh_requested() -> bool:
    return os.getenv(FULL_REFRESH_VARIABLE, "").strip().lower() in {"1", "true"}


def history_restated(cached: pd.DataFrame, downloaded: pd.DataFrame) -> bool:
    """Whether a split or dividend changed the prices since ``cached`` was saved.

    The last cached bar is ignored: it may still have been forming.
    """
    common = cached.index[:-1].intersection(downloaded.index)
    for column in ("Close", "Adj Close"):
        if column not in cached.columns or column not in downloaded.columns:
            continue
        ratio = (downloaded.loc[common, column] / cached.loc[common, column]).dropna()
        if len(ratio) < 3:
            continue
        median = ratio.median()
        steady = ((ratio / median - 1).abs() < RESTATED_RATIO).mean() >= 0.8
        if steady and abs(median - 1) > RESTATED_RATIO:
            return True
    return False


def replaces(downloaded: pd.DataFrame, cached: pd.DataFrame) -> bool:
    """Whether a full download is complete enough to replace the saved bars."""
    if downloaded.empty or downloaded.index.max() < cached.index[:-1].max():
        return False
    return bool(cached.index.isin(downloaded.index).mean() >= REPLACEMENT_COVERAGE)


def calculate_ichimoku(data: pd.DataFrame) -> pd.DataFrame:
    indicators = Indicators(data)
    indicators.ichimoku_kinko_hyo()
    return indicators.df


class Model:
    def __init__(
        self,
        csvPath="data/",
        assetListPath="",
        interval="",
        lookbackPeriod="",
        bGetLatestDataFromYahoo=False,
    ):
        """csvPath: the market's data folder; assetListPath: its symbol list."""
        self.csvPath = csvPath
        self.assetListPath = assetListPath
        self.interval = interval
        self.lookbackPeriod = lookbackPeriod
        self.bGetLatestDataFromYahoo = bGetLatestDataFromYahoo
        self.symbols = None
        self.dataOHLC = None
        self._data_changed_from = {}
        self._previous_raw_data = {}
        # The last fetch's bars before dividend adjustment, and when each
        # symbol's bars were downloaded.
        self.source_bars = {}
        self.fetched_at = {}

    # ----------------------------------------------------------- symbols

    def readAssetList(self, csvPath, colName="symbol"):
        df = pd.read_csv(csvPath)
        df = df[df[colName].notna()]
        df[colName] = (
            df[colName].astype(str).str.strip().str.replace("/", "", regex=False)
        )
        df = df[df[colName] != ""]
        self.symbols = df[colName].tolist()
        logger.info("Read %d symbols from %s", len(self.symbols), csvPath)
        return self.symbols

    # -------------------------------------------------------------- bars

    def getDataOHLC(self):
        if self.bGetLatestDataFromYahoo:
            logger.info(
                "Loading %d symbols (%s, %s) from Yahoo",
                len(self.symbols or []),
                self.interval,
                self.lookbackPeriod,
            )
            self.dataOHLC = self.getLatestDataFromYahooByYFinance(
                self.symbols, self.lookbackPeriod, self.interval
            )
        else:
            self.dataOHLC = self.readLocalCsvData(self.symbols, self.csvPath)
        return self.dataOHLC

    def _load_shared_raw(self, symbol, interval, lookback):
        """Latest cached bars for a symbol, falling back to a 'max' entry."""
        for candidate in dict.fromkeys([lookback, "max"]):
            cached = get_latest_dataframe(
                "raw",
                self._raw_cache_identity(symbol, interval, candidate),
                RAW_CACHE_VERSION,
            )
            if cached is not None:
                data, metadata = cached
                data = self._without_intraday_adj_close(data, interval)
                return self._patched(symbol, interval, data), metadata
        return None

    @classmethod
    def _patched(cls, symbol, interval, data):
        """Hourly bars with those Yahoo leaves out filled in (see patches)."""
        return apply_patch(symbol, interval, data) if cls._is_intraday(interval) else data

    @classmethod
    def _without_intraday_adj_close(cls, data, interval):
        """Intraday bars have no dividend adjustment, but some old saved ones
        hold an empty ``Adj Close``, which would empty every price."""
        if data is None or not cls._is_intraday(interval):
            return data
        return data.drop(columns="Adj Close", errors="ignore")

    def _load_replaced_raw(self, symbol, interval, lookback):
        """Bars cached dividend-adjusted, before unadjusted ones were kept.

        Used only when Yahoo has no answer for the first unadjusted download.
        """
        cached = get_latest_dataframe(
            "raw",
            self._adjusted_identity(symbol, interval, lookback),
            RAW_CACHE_VERSION,
        )
        return cached[0] if cached is not None else None

    def getLatestDataFromYahooByYFinance(self, symbols, lookbackPeriods, interval):
        frames = {}
        self._data_changed_from = {}
        self._previous_raw_data = {}
        self.source_bars = {}
        self.fetched_at = {}
        overlap_days = OVERLAP_DAYS.get(interval, 14)
        caches = {}
        replaced = {}
        groups = {}
        cache_ttl = self._raw_cache_ttl(interval)
        max_shared_age = self._shared_max_age(interval)
        run_started_at = _parse_time(os.getenv("CLOUD_SIGNAL_RUN_STARTED_AT"))
        full_refresh = full_refresh_requested()
        if full_refresh:
            max_shared_age = None  # one full download per symbol and run

        for symbol in symbols:
            try:
                cached_data = None
                shared = self._load_shared_raw(symbol, interval, lookbackPeriods)
                if shared is not None:
                    cached_data, metadata = shared
                    self.fetched_at[symbol] = _parse_time(metadata.get("fetched_at"))
                    if self._cache_is_fresh(
                        metadata.get("fetched_at"),
                        cache_ttl,
                        run_started_at,
                        max_shared_age,
                    ):
                        data = self._trim_to_lookback(
                            cached_data.copy(), lookbackPeriods
                        )
                        self.source_bars[symbol] = data
                        data = adjust_for_dividends(data)
                        frames[symbol] = data
                        record_metric("raw.rows", len(data))
                        record_metric("raw.hit")
                        self._write_market_csv(symbol, data)
                        continue
                    record_metric("raw.stale")
                else:
                    record_metric("raw.miss")
                    cached_data = self._without_intraday_adj_close(
                        self._read_market_data_cache(
                            os.path.join(self.csvPath, symbol + ".csv"), symbol
                        ),
                        interval,
                    )
                    if (
                        cached_data is not None
                        and not self._is_intraday(interval)
                        and "Adj Close" not in cached_data.columns
                    ):
                        # Adjusted prices: they cannot extend unadjusted ones.
                        cached_data = None
                    if cached_data is None and not self._is_intraday(interval):
                        replaced[symbol] = self._load_replaced_raw(
                            symbol, interval, lookbackPeriods
                        )

                caches[symbol] = cached_data
                if cached_data is None or cached_data.empty:
                    request = ("period", lookbackPeriods)
                elif full_refresh:
                    self._previous_raw_data[symbol] = adjust_for_dividends(cached_data)
                    request = ("period", lookbackPeriods)
                else:
                    self._previous_raw_data[symbol] = adjust_for_dividends(cached_data)
                    start_date = cached_data.index.max() - datetime.timedelta(
                        days=overlap_days
                    )
                    request = ("start", start_date.strftime("%Y-%m-%d"))
            except Exception:
                logger.exception("Unable to prepare cached data for %s", symbol)
                caches[symbol] = None
                request = ("period", lookbackPeriods)
            groups.setdefault(request, []).append(symbol)

        for request, request_symbols in groups.items():
            step = len(request_symbols) if full_refresh else DOWNLOAD_BATCH_SIZE
            for offset in range(0, len(request_symbols), step):
                tickers = request_symbols[offset : offset + step]
                download_started = datetime.datetime.now(datetime.UTC)
                if full_refresh:
                    batch_data = self.download_full(tickers, request[1], interval)
                else:
                    batch_data = self._download_batch(
                        tickers, {request[0]: request[1]}, interval
                    )
                # A refused symbol comes back as empty rows: not an answer.
                batch_data = {
                    symbol: None if _no_bars(data) else data
                    for symbol, data in batch_data.items()
                }
                self._replace_restated(
                    batch_data, caches, lookbackPeriods, interval, request
                )
                for symbol in tickers:
                    data = self._combine(
                        symbol, batch_data.get(symbol), caches.get(symbol)
                    )
                    if data is None:
                        data = replaced.get(symbol)
                        if data is not None:
                            # Good for the scan, but not to publish.
                            frames[symbol] = self._trim_to_lookback(
                                data, lookbackPeriods
                            )
                        continue
                    data = self._patched(symbol, interval, data)
                    data = self._trim_to_lookback(data, lookbackPeriods)
                    self.source_bars[symbol] = data
                    frames[symbol] = adjust_for_dividends(data)
                    record_metric("raw.rows", len(data))
                    downloaded = batch_data.get(symbol)
                    if downloaded is not None and not downloaded.empty:
                        self.fetched_at[symbol] = download_started
                        save_latest_dataframe(
                            "raw",
                            self._raw_cache_identity(
                                symbol, interval, lookbackPeriods
                            ),
                            data,
                            RAW_CACHE_VERSION,
                            fetched_at=download_started,
                        )
                        if not self._is_intraday(interval):
                            # Replaced by the unadjusted bars saved above.
                            discard_cached(
                                "raw",
                                self._adjusted_identity(
                                    symbol, interval, lookbackPeriods
                                ),
                            )
                    self._write_market_csv(symbol, frames[symbol])
        return frames

    def download_full(self, symbols, lookback, interval):
        """Every symbol's bars over ``lookback``, asking again for missing ones."""
        return self._download_all(symbols, {"period": lookback}, interval)

    def download_window(self, symbols, start, end, interval):
        """The bars of every symbol Yahoo answers for, in UTC, ``end`` excluded."""
        frames = self._download_all(symbols, {"start": start, "end": end}, interval)
        return {
            symbol: _utc_index(data).dropna()
            for symbol, data in frames.items()
            if not _no_bars(data)
        }

    def _download_all(self, symbols, window, interval):
        frames = {}
        missing = list(symbols)
        for attempt in range(1 + MISSING_RETRIES):
            if attempt:
                time.sleep(MISSING_RETRY_SECONDS)
            for offset in range(0, len(missing), DOWNLOAD_BATCH_SIZE):
                batch = missing[offset : offset + DOWNLOAD_BATCH_SIZE]
                frames.update(self._download_batch(batch, window, interval))
            missing = [s for s in missing if _no_bars(frames.get(s))]
            if not missing:
                break
        if missing:
            logger.warning(
                "Full download (%s): Yahoo sent nothing for %s",
                interval,
                ", ".join(missing),
            )
        return frames

    def _replace_restated(self, batch_data, caches, lookback, interval, request):
        """Swap in the full history of symbols with a new split or dividend.

        The saved bars are on the old price scale, so they are never merged
        with the new ones. If the full history does not arrive, the symbol
        keeps its saved bars unchanged and the next run finds it again.
        """
        restated = []
        for symbol, data in batch_data.items():
            cached = caches.get(symbol)
            if cached is None or cached.empty or _no_bars(data):
                continue
            data = _utc_index(data).dropna()
            if history_restated(cached, data):
                restated.append(symbol)
        if not restated:
            return
        logger.info(
            "%s: split or dividend found for %s", interval, ", ".join(restated)
        )
        full_request = ("period", lookback)
        histories = (
            batch_data
            if request == full_request
            else self._download_batch(restated, {"period": lookback}, interval)
        )
        for symbol in restated:
            history = histories.get(symbol)
            if not _no_bars(history):
                history = _utc_index(history).dropna()
                if replaces(history, self._trim_to_lookback(caches[symbol], lookback)):
                    batch_data[symbol] = history
                    caches[symbol] = None
                    record_metric("raw.restated")
                    continue
            logger.warning(
                "%s %s: its full history did not arrive; keeping the saved bars "
                "until the next run",
                symbol,
                interval,
            )
            batch_data[symbol] = None

    def _download_batch(self, tickers, window, interval):
        """Download one batch, retrying with backoff, then per symbol.

        ``window`` holds yfinance's ``period``, or ``start`` and maybe ``end``.
        """
        request_kwargs = {**window, "interval": interval}
        for attempt in range(DOWNLOAD_ATTEMPTS):
            try:
                downloaded = _download_yahoo(
                    tickers=tickers,
                    auto_adjust=self._is_intraday(interval),
                    progress=False,
                    threads=True,
                    group_by="ticker",
                    **request_kwargs,
                )
                record_metric("yahoo.download_batches")
                record_metric("yahoo.download_symbols", len(tickers))
                return self._split_yfinance_batch(downloaded, tickers)
            except Exception:
                if attempt + 1 == DOWNLOAD_ATTEMPTS:
                    logger.exception(
                        "Batch download failed for %s; retrying symbols "
                        "individually",
                        tickers,
                    )
                    break
                delay = DOWNLOAD_BACKOFF_SECONDS * 2**attempt
                logger.warning(
                    "Batch download failed (attempt %d); retrying in %.0fs",
                    attempt + 1,
                    delay,
                )
                time.sleep(delay)

        batch_data = {}
        for symbol in tickers:
            try:
                single = _download_yahoo(
                    tickers=symbol,
                    auto_adjust=self._is_intraday(interval),
                    progress=False,
                    **request_kwargs,
                )
                batch_data[symbol] = self._split_yfinance_batch(
                    single, [symbol]
                )[symbol]
                record_metric("yahoo.retry_symbols")
            except Exception:
                logger.exception("Yahoo download failed for symbol %s", symbol)
                batch_data[symbol] = None
        return batch_data

    def _combine(self, symbol, downloaded, cached_data):
        """Merge freshly downloaded bars into the cached history."""
        if downloaded is None or downloaded.empty:
            if cached_data is None or cached_data.empty:
                logger.warning("No Yahoo data returned for symbol %s", symbol)
                return None
            return cached_data
        downloaded = _utc_index(downloaded).dropna()
        if cached_data is None or cached_data.empty:
            return downloaded
        self._data_changed_from[symbol] = self._earliest_changed_index(
            adjust_for_dividends(cached_data), adjust_for_dividends(downloaded)
        )
        data = pd.concat([cached_data, downloaded])
        data = data.loc[~data.index.duplicated(keep="last")]
        return data.sort_index()

    @staticmethod
    def _is_intraday(interval):
        return str(interval).lower() in INTRADAY_INTERVALS

    @classmethod
    def _raw_cache_identity(cls, symbol, interval, lookback):
        """Cache key of a symbol's downloaded bars."""
        identity = cls._adjusted_identity(symbol, interval, lookback)
        if cls._is_intraday(interval):
            return identity
        return identity.replace(":auto-adjusted:", ":unadjusted:")

    @staticmethod
    def _adjusted_identity(symbol, interval, lookback):
        """Cache key of the dividend-adjusted bars and what is computed from them."""
        return (
            f"yahoo:{str(symbol).strip().upper()}:"
            f"{str(interval).strip().lower()}:"
            f"auto-adjusted:{str(lookback).strip().lower()}"
        )

    @staticmethod
    def _raw_cache_ttl(interval):
        """How long bars count as fresh regardless of the run: by default
        never, so every run checks Yahoo for newer bars (an incremental,
        overlap-window request). Set CLOUD_SIGNAL_RAW_CACHE_TTL_SECONDS only
        for development or offline runs."""
        configured = os.getenv("CLOUD_SIGNAL_RAW_CACHE_TTL_SECONDS")
        if configured:
            return datetime.timedelta(seconds=max(0, int(configured)))
        return datetime.timedelta(0)

    @staticmethod
    def _shared_max_age(interval):
        """Oldest bars another market of the same run may hand over.

        Intraday bars can gain a new bar during a run, so they are shared only
        while recent; longer bars are shared for the whole run.
        """
        if Model._is_intraday(interval):
            return SHARED_INTRADAY_MAX_AGE
        return None

    @staticmethod
    def _cache_is_fresh(
        fetched_at, ttl, run_started_at=None, max_shared_age=None
    ):
        """Whether cached bars can be used without asking Yahoo again.

        Bars are reused only when another market downloaded them during this
        run (``run_started_at``, from CLOUD_SIGNAL_RUN_STARTED_AT, set by
        ``cloud_signal.runners.main``), e.g. the Russell 1000 for the S&P 500,
        and, for intraday bars, only within ``max_shared_age``. Bars from an
        earlier run are always refreshed. A symbol whose download failed keeps
        its old fetch time, so the next market requests it again.
        """
        refreshed = _parse_time(fetched_at)
        if refreshed is None:
            return False
        age = datetime.datetime.now(datetime.UTC) - refreshed
        if run_started_at is not None and refreshed >= run_started_at:
            if max_shared_age is None or age < max_shared_age:
                return True
        return age < ttl

    def _write_market_csv(self, symbol, data):
        """Raw bars in the market folder: debug output only."""
        if not debug_files_enabled():
            return
        path = os.path.join(self.csvPath, symbol + ".csv")
        data.to_csv(path)
        record_metric("raw.market_csv_writes")

    @staticmethod
    def _earliest_changed_index(old_data, new_data):
        if old_data is None or old_data.empty:
            return None
        columns = old_data.columns.intersection(new_data.columns)
        if columns.empty:
            return new_data.index.min()
        common_index = old_data.index.intersection(new_data.index)
        changed = []
        if not common_index.empty:
            old_values = old_data.loc[common_index, columns]
            new_values = new_data.loc[common_index, columns]
            differences = old_values.ne(new_values) & ~(
                old_values.isna() & new_values.isna()
            )
            changed.extend(differences.index[differences.any(axis=1)].tolist())
        changed.extend(new_data.index.difference(old_data.index).tolist())
        return min(changed) if changed else None

    @staticmethod
    def _split_yfinance_batch(data, symbols):
        if data is None or data.empty:
            return {symbol: pd.DataFrame() for symbol in symbols}
        if not isinstance(data.columns, pd.MultiIndex):
            if len(symbols) != 1:
                raise ValueError(
                    "Yahoo batch response has flat columns for multiple symbols"
                )
            return {symbols[0]: data}

        result = {}
        for symbol in symbols:
            selected = None
            for level in range(data.columns.nlevels):
                if symbol in data.columns.get_level_values(level):
                    selected = data.xs(symbol, axis=1, level=level)
                    break
            result[symbol] = (
                pd.DataFrame(index=data.index) if selected is None else selected
            )
        return result

    @staticmethod
    def _trim_to_lookback(data, lookback):
        if data.empty or not isinstance(data.index, pd.DatetimeIndex):
            return data
        normalized_lookback = str(lookback).lower()
        index_timezone = getattr(data.index, "tz", None)
        now = pd.Timestamp.now(tz=index_timezone)
        if normalized_lookback == "ytd":
            cutoff = pd.Timestamp(now.year, 1, 1, tz=index_timezone)
        elif normalized_lookback in LOOKBACK_OFFSETS:
            cutoff = now - LOOKBACK_OFFSETS[normalized_lookback]
        else:
            return data
        return data.loc[data.index >= cutoff]

    @staticmethod
    def _read_market_data_cache(path, symbol):
        """Read raw bars from a market-folder CSV (debug output or older runs)."""
        if not os.path.exists(path):
            return None

        cached_data = pd.read_csv(path, index_col=0)
        parsed_index = pd.to_datetime(
            cached_data.index, errors="coerce", utc=True, format="mixed"
        )
        if parsed_index.isna().any():
            cached_data = pd.read_csv(path, header=[0, 1], index_col=0)
            if isinstance(cached_data.columns, pd.MultiIndex):
                if symbol in cached_data.columns.get_level_values(-1):
                    cached_data = cached_data.xs(symbol, axis=1, level=-1)
                else:
                    cached_data.columns = cached_data.columns.droplevel(-1)
            parsed_index = pd.to_datetime(
                cached_data.index, errors="coerce", utc=True, format="mixed"
            )

        if parsed_index.isna().any():
            raise ValueError(f"Cached market data has invalid dates: {path}")
        cached_data.index = parsed_index
        return cached_data

    def readLocalCsvData(self, symbols, csvPath):
        frames = {}
        for symbol in symbols:
            path = os.path.join(csvPath, symbol + ".csv")
            try:
                frames[symbol] = pd.read_csv(path)
            except FileNotFoundError:
                logger.warning("%s not found", path)
        return frames

    def getSymbolData(self, symbol):
        if self.bGetLatestDataFromYahoo:
            return self.getLatestDataFromYahooByYFinance(
                [symbol], self.lookbackPeriod, self.interval
            ).get(symbol)
        path = os.path.join(self.csvPath, symbol + ".csv")
        try:
            return pd.read_csv(path)
        except FileNotFoundError:
            logger.warning("%s not found", path)
            return None

    # ---------------------------------------------------------- Ichimoku

    def createIchimokuData(self):
        return {
            symbol: self.createIchimokuDataTapyForSymbol(symbol, data)
            for symbol, data in self.dataOHLC.items()
        }

    def createIchimokuDataTapyForSymbol(self, symbol, data):
        """Ichimoku frame for a symbol, from cache when the bars are unchanged."""
        identity = "ichimoku:" + self._adjusted_identity(
            symbol, self.interval, self.lookbackPeriod
        )
        fingerprint = frame_fingerprint(data)
        ichimoku_data = get_cached_dataframe(
            "ichimoku",
            identity,
            data,
            ICHIMOKU_CACHE_VERSION,
            fingerprint=fingerprint,
        )
        if ichimoku_data is not None:
            record_metric("ichimoku.hit")
        else:
            ichimoku_data = self._calculate_incremental_ichimoku(
                symbol, data, identity
            )
            if ichimoku_data is None:
                ichimoku_data = self.calculateIchimokuData(data)
                record_metric("ichimoku.full_calculations")
            else:
                record_metric("ichimoku.incremental_calculations")
            save_cached_dataframe(
                "ichimoku",
                identity,
                data,
                ichimoku_data,
                ICHIMOKU_CACHE_VERSION,
                fingerprint=fingerprint,
            )
        self.saveIchimokuData(symbol, ichimoku_data)
        return ichimoku_data

    def _calculate_incremental_ichimoku(self, symbol, data, identity):
        previous_source = self._previous_raw_data.get(symbol)
        changed_from = self._data_changed_from.get(symbol)
        if (
            previous_source is None
            or changed_from is None
            or changed_from not in data.index
        ):
            return None

        latest = get_latest_dataframe("ichimoku", identity, ICHIMOKU_CACHE_VERSION)
        if latest is None:
            return None
        previous_result, metadata = latest
        if metadata.get("source_fingerprint") != frame_fingerprint(previous_source):
            return None

        changed_position = data.index.get_loc(changed_from)
        if not isinstance(changed_position, int):
            return None
        start_position = max(0, changed_position - ICHIMOKU_WARMUP_BARS)
        tail = self.calculateIchimokuData(data.iloc[start_position:])
        if start_position == 0:
            return tail

        accurate_tail_position = start_position + (
            ICHIMOKU_WARMUP_BARS - ICHIMOKU_BACKWARD_SHIFT_BARS
        )
        tail_start = data.index[accurate_tail_position]
        tail = tail.loc[tail.index >= tail_start]
        previous_result = previous_result.loc[previous_result.index < tail_start]
        result = pd.concat([previous_result, tail]).sort_index()
        return result.reindex(data.index)

    @staticmethod
    def calculateIchimokuData(data):
        return calculate_ichimoku(data)

    def saveIchimokuData(self, symbol, ichimoku_data):
        """Ichimoku columns in the market folder: debug output only."""
        if debug_files_enabled():
            ichimoku_data.to_csv(
                os.path.join(self.csvPath, symbol + "_ichimokuTapy.csv")
            )


class View:
    @staticmethod
    def showAssetList(symbols):
        pass


class Control:
    def __init__(self, model, view=None):
        self.model = model
        self.view = view

    def getAssetList(self):
        Util.create_folder(self.model.csvPath)
        return self.model.readAssetList(self.model.assetListPath)

    def main(self):
        self.getAssetList()
        self.model.getDataOHLC()
        return self.model.createIchimokuData()

    def process_symbol(self, symbol):
        return self.process_data(symbol, self.model.getSymbolData(symbol))

    def process_data(self, symbol, data):
        """Ichimoku frame for one symbol with its date index as a column."""
        if data is None:
            return None
        if self.model.bGetLatestDataFromYahoo or isinstance(
            data.index, pd.DatetimeIndex
        ):
            ichimoku_data = self.model.createIchimokuDataTapyForSymbol(
                symbol, data
            )
        else:
            ichimoku_data = self.model.calculateIchimokuData(data)
            self.model.saveIchimokuData(symbol, ichimoku_data)
        date_column = ichimoku_data.index.name
        if date_column in {"Date", "Datetime"} and date_column not in ichimoku_data:
            ichimoku_data = ichimoku_data.copy()
            ichimoku_data[date_column] = ichimoku_data.index
        return ichimoku_data
