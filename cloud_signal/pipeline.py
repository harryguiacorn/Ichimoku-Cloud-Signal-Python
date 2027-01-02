"""Generic market scan, configured by ``config/markets.toml``.

For every timeframe of a market:

1. fetch OHLC bars for all symbols (provider caches make refreshes incremental)
   and set aside each symbol's last bar if it had not closed when the scan
   started (``drop_forming_bar``), so every signal is read from closed bars
2. calculate Ichimoku columns once per symbol
3. derive the Cloud, TK Cross and Chikou signals in memory from that frame; a
   market whose symbol another market of the run already had reuses the result
4. aggregate each signal's latest row per symbol into one table

then merge the timeframes into the multi-timeframe score tables and pages,
and run any market-specific extra steps.

Each timeframe's tables are also kept in the data cache, so an hourly run can
refresh only the 1H timeframe and merge it with the other timeframes' last
tables (``run(spec, ["1h"], merge=True)``).
"""

from __future__ import annotations

import importlib
import logging
import os
import shutil
import time
import tomllib
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import time as clock_time
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import pandas as pd

from cloud_signal.cache import (
    cache_root,
    frame_fingerprint,
    record_metric,
)
from cloud_signal.mvc.core import DataChikouSignalAggregatorMVC as chikou_aggregator
from cloud_signal.mvc.core import DataChikouSignalMultiTimeframeMerger as chikou_merger
from cloud_signal.mvc.core import DataCloudSignalAggregatorMVC as cloud_aggregator
from cloud_signal.mvc.core import DataCloudSignalMultiTimeframeMerger as cloud_merger
from cloud_signal.mvc.core import DataSumCloudTKxSignalMultiTimeframeMerger as sum_merger
from cloud_signal.mvc.core import DataTKxSignalAggregatorMVC as tkx_aggregator
from cloud_signal.mvc.core import DataTKxSignalMultiTimeframeMerger as tkx_merger
from cloud_signal.mvc.core._aggregator import read_asset_list
from cloud_signal.mvc.core._csv_utils import (
    debug_files_enabled,
    flush_latest_signal_store,
)
from cloud_signal.mvc.core._signal_base import DATE_COLUMNS, prepare_signal_frame
from cloud_signal.mvc.core.DataChikouSignalMVC import DataChikouSignal
from cloud_signal.mvc.core.DataCloudSignalMVC import DataCloudSignal
from cloud_signal.mvc.core.DataPandasMVC import Model as YahooModel
from cloud_signal.mvc.core.DataPandasMVC import calculate_ichimoku
from cloud_signal.mvc.core.DataTKxSignalMVC import DataTKxSignal
from cloud_signal.paths import PROJECT_ROOT
from cloud_signal.providers import (
    FETCHERS,
    PROVIDER_TIMEFRAMES,
    fetch_yahoo,
    read_symbols,
)
from cloud_signal.sector_pages import EXTRAS
from cloud_signal.shared_bars import bar_ends, final_from, shared_bars_dir, write_shared_bars

logger = logging.getLogger(__name__)

DEFAULT_CONFIG_PATH = PROJECT_ROOT / "config" / "markets.toml"
SIGNAL_PROCESSORS = (DataCloudSignal, DataTKxSignal, DataChikouSignal)
# (file suffix, column label) for each timeframe key.
TIMEFRAME_NAMES = {
    "1h": ("1H", "1H"),
    "4h": ("4H", "4H"),
    "d": ("D", "1D"),
    "w": ("W", "1W"),
    "m": ("M", "1M"),
}
# Kraken's longest interval is 15 days, so its "m" bars are not months.
PROVIDER_LABELS = {("kraken", "m"): "15D"}
INTRADAY = {"1h", "4h"}
# Bars of each symbol kept in the "recent" signal tables of every timeframe
# (output/cloud/<prefix>-cloud-<suffix>-recent.csv), which are published with
# the scan so that readers know each signal's bar and when it closed.
RECENT_BARS = 8
BAR_LENGTH = {"1h": pd.Timedelta(hours=1), "4h": pd.Timedelta(hours=4)}
DEFAULT_MIN_COVERAGE = 0.8
# A symbol whose last bar is this much older than its market's latest bars has
# stopped trading (delisted, merged, discontinued) and is left out of the scan.
STALE_AFTER = {
    "1h": pd.Timedelta(days=3),
    "4h": pd.Timedelta(days=4),
    "d": pd.Timedelta(days=7),
    "w": pd.Timedelta(days=21),
    "m": pd.Timedelta(days=70),
}


class IncompleteScanError(RuntimeError):
    """Raised after a market run in which too few symbols were processed.

    ``results`` holds the run's timeframe results, for the site status page.
    """

    def __init__(self, message: str, results: list[TimeframeResult] | None = None):
        super().__init__(message)
        self.results = results or []


@dataclass(frozen=True)
class Timeframe:
    key: str        # folder name, e.g. "d"
    suffix: str     # output file suffix, e.g. "D"
    label: str      # column prefix, e.g. "1D"
    interval: str   # provider interval code, e.g. "1d"
    lookback: str   # provider lookback, e.g. "10y"


@dataclass(frozen=True)
class MarketSpec:
    name: str
    provider: str
    asset_list: str
    data_dir: str
    file_prefix: str
    cloud_title: str
    chikou_title: str
    timeframes: tuple[Timeframe, ...]
    chikou_prefix: str = ""
    symbols: str | None = None
    extras: tuple[str, ...] = ()
    enabled: bool = True
    min_coverage: float = DEFAULT_MIN_COVERAGE
    # Exchange time zone and the local times at which a session ends (lunch
    # breaks included). An intraday bar that runs into one of these times
    # closes there, e.g. the 15:30 bar of a US stock at 16:00.
    session_timezone: str | None = None
    session_ends: tuple[clock_time, ...] = ()
    raw: dict = field(default_factory=dict, compare=False, repr=False)

    def data_path(self, timeframe: Timeframe) -> str:
        return f"{self.data_dir}/{timeframe.key}/"

    @property
    def chikou_name(self) -> str:
        return self.chikou_prefix or self.file_prefix

    def select(self, keys: Iterable[str] | None) -> tuple[Timeframe, ...]:
        if keys is None:
            return self.timeframes
        if isinstance(keys, str):
            keys = [keys]
        requested = {key.lower() for key in keys}
        available = {timeframe.key for timeframe in self.timeframes}
        unknown = requested - available
        if unknown:
            raise ValueError(
                f"Unsupported timeframe(s) for {self.name}: "
                f"{', '.join(sorted(unknown))}"
            )
        if not requested:
            raise ValueError("At least one timeframe must be selected")
        return tuple(t for t in self.timeframes if t.key in requested)


# ------------------------------------------------------------------ config


def _build_spec(raw: dict) -> MarketSpec:
    provider = raw["provider"]
    if provider not in FETCHERS:
        raise ValueError(f"{raw['name']}: unknown provider {provider!r}")
    provider_timeframes = PROVIDER_TIMEFRAMES[provider]
    overrides = raw.get("lookback", {})
    timeframes = []
    for key in raw["timeframes"]:
        if key not in provider_timeframes:
            raise ValueError(
                f"{raw['name']}: timeframe {key!r} is not offered by {provider}"
            )
        interval, lookback = provider_timeframes[key]
        suffix, label = TIMEFRAME_NAMES[key]
        label = PROVIDER_LABELS.get((provider, key), label)
        timeframes.append(
            Timeframe(key, suffix, label, interval, overrides.get(key, lookback))
        )
    unknown_extras = set(raw.get("extras", [])) - EXTRAS.keys()
    if unknown_extras:
        raise ValueError(f"{raw['name']}: unknown extras {sorted(unknown_extras)}")
    session_timezone, session_ends = _session(raw)
    return MarketSpec(
        name=raw["name"],
        provider=provider,
        asset_list=raw["asset_list"],
        data_dir=raw["data_dir"].rstrip("/"),
        file_prefix=raw["file_prefix"],
        chikou_prefix=raw.get("chikou_prefix", ""),
        cloud_title=raw["cloud_title"],
        chikou_title=raw["chikou_title"],
        symbols=raw.get("symbols"),
        timeframes=tuple(timeframes),
        extras=tuple(raw.get("extras", [])),
        enabled=raw.get("enabled", True),
        min_coverage=float(raw.get("min_coverage", DEFAULT_MIN_COVERAGE)),
        session_timezone=session_timezone,
        session_ends=session_ends,
        raw=dict(raw),
    )


def _session(raw: dict) -> tuple[str | None, tuple[clock_time, ...]]:
    """The market's session time zone and session end times, validated."""
    timezone = raw.get("session_timezone")
    ends = raw.get("session_ends", [])
    if ends and not timezone:
        raise ValueError(f"{raw['name']}: session_ends needs session_timezone")
    if timezone:
        try:
            ZoneInfo(timezone)
        except (ZoneInfoNotFoundError, ValueError) as error:
            raise ValueError(
                f"{raw['name']}: unknown session_timezone {timezone!r}"
            ) from error
    try:
        times = tuple(sorted(clock_time.fromisoformat(end) for end in ends))
    except (TypeError, ValueError) as error:
        raise ValueError(
            f"{raw['name']}: session_ends must be HH:MM times, got {ends!r}"
        ) from error
    return timezone, times


def load_markets(config_path: Path | str | None = None) -> list[MarketSpec]:
    path = Path(
        config_path
        or os.getenv("CLOUD_SIGNAL_MARKETS_CONFIG")
        or DEFAULT_CONFIG_PATH
    )
    with path.open("rb") as handle:
        return [_build_spec(raw) for raw in tomllib.load(handle)["market"]]


def get_market(name: str, config_path: Path | str | None = None) -> MarketSpec:
    for spec in load_markets(config_path):
        if spec.name.casefold() == name.casefold():
            return spec
    raise KeyError(f"Unknown market: {name}")


# --------------------------------------------------------------- per symbol


def _numeric_columns(frame: pd.DataFrame) -> pd.DataFrame:
    """Parse numeric text columns (some APIs return prices as strings)."""
    converted = {}
    for column in frame.columns:
        if column in DATE_COLUMNS or frame[column].dtype != object:
            continue
        try:
            converted[column] = pd.to_numeric(frame[column])
        except (TypeError, ValueError):
            continue
    return frame.assign(**converted) if converted else frame


def to_signal_frame(ichimoku: pd.DataFrame) -> pd.DataFrame:
    """Ichimoku frame with its date as a column, ready for the signals."""
    index_name = ichimoku.index.name
    if index_name in DATE_COLUMNS and index_name not in ichimoku.columns:
        return ichimoku.reset_index()
    return ichimoku


def _write_debug_ichimoku(data_path: str, symbol: str, ichimoku: pd.DataFrame):
    if debug_files_enabled():
        ichimoku.to_csv(Path(data_path) / f"{symbol}_ichimokuTapy.csv")


# The last rows of every symbol's signals in this run, by symbol and bars.
_RUN_SIGNALS: dict[tuple, pd.DataFrame] = {}


def forget_run_signals() -> None:
    """Start a run without the signals of an earlier one in this process."""
    _RUN_SIGNALS.clear()


def recent_signals(
    spec: MarketSpec,
    timeframe: Timeframe,
    symbol: str,
    data: pd.DataFrame,
    data_path: str,
    yahoo_model: YahooModel | None = None,
) -> pd.DataFrame:
    """The last ``RECENT_BARS`` rows of a symbol's bars with all of its signals.

    Markets share symbols (the Russell 1000 contains the S&P 500, Dow and most
    of the Nasdaq 100). When the bars are exactly those another market had, its
    result is recorded for this market too. Debug files need the full history,
    so with them every market calculates its own.
    """
    processors = [processor(symbol, data_path) for processor in SIGNAL_PROCESSORS]
    share = not debug_files_enabled()
    if share:
        key = (spec.provider, symbol, timeframe.interval, frame_fingerprint(data))
        if (shared := _RUN_SIGNALS.get(key)) is not None:
            for processor in processors:
                processor.write_outputs(shared)
            record_metric("signals.shared")
            return shared
    if yahoo_model is not None:
        ichimoku = yahoo_model.createIchimokuDataTapyForSymbol(symbol, data)
    else:
        ichimoku = calculate_ichimoku(_numeric_columns(data).copy())
        _write_debug_ichimoku(data_path, symbol, ichimoku)
    frame = prepare_signal_frame(to_signal_frame(ichimoku))
    recent = _joined(
        [processor.process_dataframe(frame).tail(RECENT_BARS) for processor in processors]
    )
    record_metric("signals.calculated")
    if share:
        _RUN_SIGNALS[key] = recent
    return recent


# -------------------------------------------------------------- timeframe


@dataclass
class TimeframeResult:
    timeframe: Timeframe
    symbols: int
    processed: int
    date_column: str
    missing: list[str] = field(default_factory=list)  # no bars, or failed
    stale: list[str] = field(default_factory=list)    # bars stopped long ago

    @property
    def coverage(self) -> float:
        return self.processed / self.symbols if self.symbols else 1.0


def bar_times(frame: pd.DataFrame) -> pd.Series:
    """Timestamps (UTC) of a provider frame's bars, from its index or date column."""
    return _row_times(frame).dropna()


def _row_times(frame: pd.DataFrame) -> pd.Series:
    # One timestamp (UTC) or NaT per row, in row order.
    if isinstance(frame.index, pd.DatetimeIndex):
        values = frame.index.to_series()
    else:
        column = next((c for c in DATE_COLUMNS if c in frame.columns), None)
        if column is None:
            return pd.Series(pd.NaT, index=frame.index, dtype="datetime64[ns, UTC]")
        values = frame[column]
    return pd.to_datetime(values, utc=True, errors="coerce")


def split_stale(frames: dict, timeframe: Timeframe) -> tuple[dict, list[str], list[str]]:
    """(frames with bars, symbols without bars, symbols whose bars stopped)."""
    usable, empty, last_bar = {}, [], {}
    for symbol, data in frames.items():
        times = bar_times(data) if data is not None else pd.Series(dtype=object)
        if data is None or data.empty or times.empty:
            empty.append(symbol)
            continue
        usable[symbol] = data
        last_bar[symbol] = times.max()
    stale = []
    if len(last_bar) >= 2:
        # Robust "latest": a single symbol with an odd timestamp cannot make
        # everything else look stale.
        ordered = sorted(last_bar.values())
        latest = ordered[int(0.75 * (len(ordered) - 1))]
        limit = STALE_AFTER.get(timeframe.key, pd.Timedelta(days=7))
        stale = sorted(s for s, when in last_bar.items() if when < latest - limit)
        for symbol in stale:
            logger.warning(
                "%s: %s last traded %s; left out as stale",
                timeframe.label,
                symbol,
                last_bar[symbol].date(),
            )
            usable.pop(symbol)
    return usable, empty, stale


def run_timeframe(spec: MarketSpec, timeframe: Timeframe) -> TimeframeResult:
    # Taken before any bar is fetched: a bar that had ended by then was closed
    # when it was downloaded (see write_recent_cloud).
    fetched_at = pd.Timestamp.now(tz="UTC")
    data_path = spec.data_path(timeframe)
    Path(data_path).mkdir(parents=True, exist_ok=True)
    symbols = read_symbols(spec.asset_list)

    yahoo_model = None
    if spec.provider == "yahoo":
        yahoo_model = YahooModel(
            data_path, spec.asset_list, timeframe.interval, timeframe.lookback, True
        )
        frames = fetch_yahoo(
            symbols, timeframe.interval, timeframe.lookback, data_path, yahoo_model
        )
    else:
        frames = FETCHERS[spec.provider](
            symbols, timeframe.interval, timeframe.lookback, data_path
        )

    frames, empty, stale = split_stale(frames, timeframe)
    failed = []
    if timeframe.key in {"1h", "d"}:
        from cloud_signal import lab

        if timeframe.key == "d":
            # Split-adjusted daily closes for the Lab's price history.
            lab.remember_daily_closes(frames)
        else:
            # The last hourly bars tell the Lab which session this is.
            lab.remember_last_bars(frames)
    processed = 0
    date_column = "Datetime" if timeframe.key in INTRADAY else "Date"
    recent: dict[str, pd.DataFrame] = {}
    for symbol, data in frames.items():
        try:
            # Signals from closed bars only: the providers also return the bar
            # still forming, whose values change until it closes. The frames
            # themselves are kept whole for the shared bars and the Lab.
            data = drop_forming_bar(data, timeframe, spec, fetched_at)
            if data.empty:
                raise ValueError("no closed bars")
            signals = recent_signals(spec, timeframe, symbol, data, data_path, yahoo_model)
            date_column = str(signals.index.name)
            recent[symbol] = signals
            processed += 1
        except Exception:
            failed.append(symbol)
            logger.exception(
                "%s %s: failed to process %s", spec.name, timeframe.label, symbol
            )
    flush_latest_signal_store()
    keys = {symbol.replace("/", "") for symbol in symbols}
    missing = sorted((keys - set(frames) - set(stale)) | set(empty) | set(failed))
    logger.info(
        "%s %s: processed %d of %d symbols",
        spec.name,
        timeframe.label,
        processed,
        len(symbols),
    )
    if missing or stale:
        logger.warning(
            "%s %s: no data for %s; stale %s",
            spec.name,
            timeframe.label,
            ", ".join(missing) or "none",
            ", ".join(stale) or "none",
        )
    if shared_bars_dir() is not None:
        _publish_bars(spec, timeframe, symbols, frames, yahoo_model, fetched_at, processed)
    _aggregate(spec, timeframe, date_column == "Datetime", list(recent))
    write_recent_cloud(spec, timeframe, recent, fetched_at)
    store_tables(spec, timeframe, keys)
    return TimeframeResult(
        timeframe, len(symbols), processed, date_column, missing, stale
    )


def _publish_bars(spec, timeframe, symbols, frames, yahoo_model, scan_started, processed):
    """Write the scanned symbols' bars for the other repositories.

    A failure here is logged and never fails the scan: the readers keep the
    last published bars.
    """
    try:
        bars, times = {}, {}
        for key, data in frames.items():
            fetched = data.attrs.get("fetched_at")
            if yahoo_model is not None:
                if key not in yahoo_model.source_bars:
                    continue  # only old adjusted prices were at hand
                data = yahoo_model.source_bars[key]
                fetched = yahoo_model.fetched_at.get(key)
            bars[key] = data
            times[key] = pd.Timestamp(fetched) if fetched else scan_started
        write_shared_bars(
            spec,
            timeframe,
            bars,
            times,
            names={symbol.replace("/", ""): symbol for symbol in symbols},
            coverage=min(processed, len(bars)) / len(symbols) if symbols else 1.0,
        )
    except Exception:
        logger.exception("%s %s: could not write the shared bars", spec.name, timeframe.label)


def _aggregate(
    spec: MarketSpec, timeframe: Timeframe, use_datetime: bool, symbols: list[str]
):
    """Write the timeframe's tables for the ``symbols`` processed in this run.

    The latest-signal store in the data folder outlives a run, so it can still
    hold old rows of symbols that have since stopped trading.
    """
    data_path = spec.data_path(timeframe)
    for module, kind, prefix in (
        (cloud_aggregator, "cloud", spec.file_prefix),
        (tkx_aggregator, "tkx", spec.file_prefix),
    ):
        module.Control(
            module.Model(
                data_path,
                spec.asset_list,
                f"output/{kind}/",
                f"{prefix}-{kind}-{timeframe.suffix}",
                timeframe.label,
                use_datetime,
                symbols,
            )
        ).main()
    chikou_aggregator.Control(
        chikou_aggregator.Model(
            data_path,
            spec.asset_list,
            "output/chikou/",
            f"{spec.chikou_name}-chikou-{timeframe.suffix}",
            timeframe.label,
            spec.chikou_title,
            symbols,
        )
    ).main()


def recent_cloud_path(spec: MarketSpec, timeframe: Timeframe) -> Path:
    return Path(f"output/cloud/{spec.file_prefix}-cloud-{timeframe.suffix}-recent.csv")


def bar_end(start: pd.Timestamp, length: pd.Timedelta, spec: MarketSpec) -> pd.Timestamp:
    """When an intraday bar starting at ``start`` (UTC) closes.

    That is ``start + length``, unless one of the market's session ends falls
    inside the bar: the 15:30 bar of a US stock closes at 16:00 New York time,
    the 11:30 bar of a Hong Kong stock at the 12:00 lunch break.
    """
    end = start + length
    if not spec.session_timezone or not spec.session_ends:
        return end
    local_start = start.tz_convert(spec.session_timezone)
    # A bar can span midnight (4H bars), so check its first and last day.
    days = {local_start.date(), (local_start + length).date()}
    for day in sorted(days):
        for clock in spec.session_ends:
            boundary = pd.Timestamp.combine(day, clock).tz_localize(spec.session_timezone)
            if start < boundary < end:
                end = boundary
    return end


def drop_forming_bar(
    frame: pd.DataFrame, timeframe: Timeframe, spec: MarketSpec, now: pd.Timestamp
) -> pd.DataFrame:
    """``frame`` without its last bar if that bar was still forming at ``now``.

    Providers also return the bar in progress, whose values change until it
    closes, so a signal read from it can vanish when it does. Bars count as
    closed when the shared bars mark them ``Closed`` (``shared_bars.bar_ends``).
    """
    times = bar_times(frame)
    if times.empty:
        return frame
    last_start = times.max()
    end = bar_ends(pd.DatetimeIndex([last_start]), timeframe.key, spec)
    if final_from(end, timeframe.key)[0] <= pd.Timestamp(now).tz_convert("UTC"):
        return frame
    return frame.iloc[(_row_times(frame) != last_start).to_numpy()]


RECENT_COLUMNS = [
    "Datetime", "Bar End", "Closed", "Symbol", "Name", "Close", "Cloud Direction", "Cloud Count",
    "TKx Direction", "TKx Count", "Chikou Direction", "Chikou Count",
]
# Recent table column: signal frame column. Directions are +1 (above), -1
# (below) or 0 (inside the cloud); a count of 1 is the first bar of a state.
RECENT_SIGNALS = {
    "Cloud Direction": "Cloud Signal",
    "Cloud Count": "Cloud Signal Count",
    "TKx Direction": "TKx Signal",
    "TKx Count": "TKx Signal Count",
    "Chikou Direction": "Chikou Signal",
    "Chikou Count": "Chikou Signal Count",
}


def _joined(frames: list[pd.DataFrame]) -> pd.DataFrame:
    # The signal frames of one symbol share their bars: add each frame's
    # columns the first one lacks.
    joined = frames[0].copy()
    for frame in frames[1:]:
        for column in frame.columns.difference(joined.columns):
            joined[column] = frame[column]
    return joined


def write_recent_cloud(
    spec: MarketSpec,
    timeframe: Timeframe,
    recent: dict[str, pd.DataFrame],
    fetched_at: pd.Timestamp,
) -> Path:
    """Write the last ``RECENT_BARS`` rows of every symbol's Cloud, TK Cross
    and Chikou signals.

    Each row carries its ``Bar End`` (UTC: cut at the market's session ends;
    for daily and longer bars, the session close of the day, Friday or the
    month's last weekday) and whether the bar had ``Closed`` when the bars were
    fetched (``shared_bars.bar_ends``). The scan sets aside the bar still
    forming before it reads any signal (``drop_forming_bar``), so every row is
    closed; the column stays so that readers can keep checking it. Written for
    this run's symbols only, and never restored from the cache, so it is never
    stale. A signal missing from a frame is left blank.
    """
    assets = read_asset_list(spec.asset_list)
    names = dict(zip(assets["symbol"], assets["name"].fillna("").astype(str)))
    fetched_at = pd.Timestamp(fetched_at).tz_convert("UTC")
    parts = []
    for symbol, signals in recent.items():
        if not any(c in signals.columns for c in DATE_COLUMNS):
            signals = signals.reset_index()
        date_column = next(c for c in DATE_COLUMNS if c in signals.columns)
        starts = pd.DatetimeIndex(pd.to_datetime(signals[date_column], utc=True, errors="coerce"))
        valid = starts.notna()
        filled = pd.Series(pd.NaT, index=range(len(starts)), dtype="datetime64[us, UTC]")
        if valid.any():
            filled[valid] = bar_ends(starts[valid], timeframe.key, spec).as_unit("us")
        ends = pd.DatetimeIndex(filled)
        closed = ends.notna() & (final_from(ends, timeframe.key) <= fetched_at)
        part = {
            "Datetime": signals[date_column].to_numpy(),
            "Bar End": ["" if pd.isna(end) else end.isoformat(timespec="seconds") for end in ends],
            "Closed": closed,
            "Symbol": symbol,
            "Name": names.get(symbol, ""),
            "Close": signals["Close"].to_numpy(),
        }
        for column, source in RECENT_SIGNALS.items():
            part[column] = signals[source].to_numpy() if source in signals else pd.NA
        parts.append(pd.DataFrame(part, columns=RECENT_COLUMNS))
    table = (
        pd.concat(parts, ignore_index=True) if parts else pd.DataFrame(columns=RECENT_COLUMNS)
    )
    path = recent_cloud_path(spec, timeframe)
    path.parent.mkdir(parents=True, exist_ok=True)
    table.to_csv(path, index=False)
    return path


# ------------------------------------------------------------------ tables


def table_paths(spec: MarketSpec, timeframe: Timeframe) -> list[Path]:
    """The timeframe's Cloud, TK Cross and Chikou tables, read by the merges."""
    return [
        Path(f"output/cloud/{spec.file_prefix}-cloud-{timeframe.suffix}.csv"),
        Path(f"output/tkx/{spec.file_prefix}-tkx-{timeframe.suffix}.csv"),
        Path(f"output/chikou/{spec.chikou_name}-chikou-{timeframe.suffix}.csv"),
    ]


def _stored_table(path: Path) -> Path:
    # output/cloud/X.csv -> <cache>/tables/cloud/X.csv
    return cache_root() / "tables" / path.parent.name / path.name


def _scanned_symbols_file(spec: MarketSpec, timeframe: Timeframe) -> Path:
    return cache_root() / "tables" / "symbols" / f"{spec.file_prefix}-{timeframe.suffix}.txt"


def store_tables(
    spec: MarketSpec, timeframe: Timeframe, symbols: Iterable[str] | None = None
) -> None:
    """Keep a copy of the timeframe's tables in the data cache.

    ``output/{cloud,tkx,chikou}`` is not committed, so in CI the copies in the
    cache are what a later run that skips this timeframe merges with. The
    symbols the scan tried are kept too, so a later run can tell a symbol
    that is new to the asset list from one that has no data.
    """
    for path in table_paths(spec, timeframe):
        if path.is_file():
            stored = _stored_table(path)
            stored.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, stored)
    if symbols is not None:
        record = _scanned_symbols_file(spec, timeframe)
        record.parent.mkdir(parents=True, exist_ok=True)
        record.write_text("\n".join(sorted(symbols)) + "\n", encoding="utf-8")


def unscanned_symbols(spec: MarketSpec, timeframe: Timeframe) -> list[str]:
    """Asset-list symbols the timeframe's stored tables never tried.

    The merges keep only symbols present on every timeframe, so a symbol
    added to the asset list would be left out until each skipped timeframe
    is scanned again. Symbols that were tried and had no data (delisted,
    stale) do not count: rescanning would not bring them back.
    """
    wanted = {symbol.replace("/", "") for symbol in read_symbols(spec.asset_list)}
    record = _scanned_symbols_file(spec, timeframe)
    if record.is_file():
        tried = set(record.read_text(encoding="utf-8").split())
    else:
        # Tables stored before the scanned symbols were recorded.
        table = table_paths(spec, timeframe)[0]
        tried = set(pd.read_csv(table)["Symbol"].astype(str)) if table.is_file() else set()
    return sorted(wanted - tried)


def restore_tables(spec: MarketSpec, timeframe: Timeframe) -> bool:
    """Make the timeframe's last tables available for the merges.

    Returns False when a table is in neither ``output/`` nor the cache, or was
    stored under another column label, in which case the timeframe has to be
    scanned.
    """
    for path in table_paths(spec, timeframe):
        stored = _stored_table(path)
        if stored.is_file() and (
            not path.is_file() or stored.stat().st_mtime > path.stat().st_mtime
        ):
            path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(stored, path)
        if not path.is_file():
            return False
        columns = pd.read_csv(path, nrows=0).columns
        if not any(column.startswith(f"{timeframe.label} ") for column in columns):
            return False  # the merges would leave the timeframe out of the scores
    age_hours = (time.time() - table_paths(spec, timeframe)[0].stat().st_mtime) / 3600
    logger.info(
        "%s %s: reusing the last tables (%.1f hours old)",
        spec.name,
        timeframe.label,
        age_hours,
    )
    return True


# ------------------------------------------------------------------ merges


def merge_timeframes(spec: MarketSpec) -> None:
    labels = [t.label for t in spec.timeframes]
    suffixes = [t.suffix for t in spec.timeframes]
    prefix = spec.file_prefix
    for module, kind, label in (
        (cloud_merger, "cloud", "Cloud"),
        (tkx_merger, "tkx", "TKx"),
    ):
        module.Control(
            module.Model(
                [f"output/{kind}/{prefix}-{kind}-{s}.csv" for s in suffixes],
                f"output/{kind}/{prefix}-{kind}-merged.csv",
                [[f"{lb} {label} Direction", f"{lb} {label} Count"] for lb in labels],
                [f"{lb} {label} Score" for lb in labels] + [f"{label} Score Sum"],
            )
        ).main()

    sum_merger.Control(
        sum_merger.Model(
            [
                f"output/cloud/{prefix}-cloud-merged.csv",
                f"output/tkx/{prefix}-tkx-merged.csv",
            ],
            f"output/sum/{prefix}-sum-cloud-tkx-merged.csv",
            ["Cloud Score Sum", "TKx Score Sum"],
            ["Total Score Sum"],
            spec.cloud_title,
        ),
        sum_merger.View(),
    ).main()

    chikou = spec.chikou_name
    chikou_merger.Control(
        chikou_merger.Model(
            [f"output/chikou/{chikou}-chikou-{s}.csv" for s in suffixes],
            f"output/sum/{chikou}-chikou-merged.csv",
            [[f"{lb} Chikou Direction", f"{lb} Chikou Count"] for lb in labels],
            ["Chikou Score Sum"],
            spec.chikou_title,
        ),
        chikou_merger.View(),
    ).main()


# -------------------------------------------------------------------- run


def refresh_symbols(spec: MarketSpec) -> None:
    """Update the market's asset list from its source, if it has one."""
    if not spec.symbols:
        return
    module = importlib.import_module(f"cloud_signal.mvc.controllers.{spec.symbols}")
    try:
        module.main(True)
    except Exception:
        logger.exception(
            "%s: symbol refresh failed; using the existing asset list", spec.name
        )


def run(
    spec: MarketSpec,
    timeframes: Iterable[str] | None = None,
    *,
    update_symbols: bool = True,
    merge: bool = False,
) -> list[TimeframeResult]:
    """Run a market scan.

    A partial timeframe selection skips the merges, unless ``merge`` is set:
    then the other timeframes' last tables are reused, and only a timeframe
    without stored tables is scanned as well. This is how the hourly runs
    refresh the 1H column without downloading daily, weekly or monthly bars.
    """
    from cloud_signal.runners._bootstrap import timed_stage

    selected = spec.select(timeframes)
    # Refresh the asset list first, so new symbols are known before deciding
    # which timeframes to scan.
    if update_symbols:
        with timed_stage(logger, f"{spec.name} symbol refresh"):
            refresh_symbols(spec)
    if merge and len(selected) < len(spec.timeframes):
        missing = []
        for t in spec.timeframes:
            if t in selected:
                continue
            if not restore_tables(spec, t):
                logger.info("%s: no stored tables for %s; scanning it too", spec.name, t.label)
                missing.append(t)
            elif new := unscanned_symbols(spec, t):
                logger.info(
                    "%s: %s not scanned on %s yet; scanning it too",
                    spec.name,
                    ", ".join(new),
                    t.label,
                )
                missing.append(t)
        selected = tuple(
            t for t in spec.timeframes if t in selected or t in missing
        )
        complete = True
    else:
        complete = len(selected) == len(spec.timeframes)

    results = []
    for timeframe in selected:
        with timed_stage(logger, f"{spec.name} {timeframe.label} scan"):
            results.append(run_timeframe(spec, timeframe))

    if complete:
        with timed_stage(logger, f"{spec.name} multi-timeframe merge"):
            merge_timeframes(spec)
        for extra in spec.extras:
            with timed_stage(logger, f"{spec.name} {extra}"):
                EXTRAS[extra]()
    else:
        logger.info(
            "%s: partial timeframe selection; skipping merges", spec.name
        )

    incomplete = [r for r in results if r.coverage < spec.min_coverage]
    if incomplete:
        details = ", ".join(
            f"{r.timeframe.label} {r.processed}/{r.symbols}" for r in incomplete
        )
        raise IncompleteScanError(
            f"{spec.name}: too few symbols processed ({details}); "
            f"minimum coverage is {spec.min_coverage:.0%}",
            results,
        )
    return results
