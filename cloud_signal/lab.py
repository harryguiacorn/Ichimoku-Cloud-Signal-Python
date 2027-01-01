"""Daily market history for the Lab pages (lab/*.html).

For every market in scans/markets.json this keeps one small JSON file,
lab/data/history/<slug>.json, with one entry per session date:

* breadth: % bullish, % bearish and median score for each scan
  (Cloud, TK Cross, Chikou) and timeframe;
* new crosses: how many symbols crossed the cloud (or Tenkan/Kijun) that
  session;
* agreement: % of symbols whose 1D Cloud, TK Cross and Chikou all agree;
* an equal-weight index built from the symbols' closes, and risk measures
  (volatility, distance from highs, correlation) from a rolling price window;
* the 1D/1W Cloud Score of the instruments the risk-on/off gauge watches
  (lab/config.json).

Prices: a full scan hands its split-adjusted daily closes to
remember_daily_closes(); update_market() then rebuilds the market's price
window from them and recalculates the index and risk measures of every past
session they cover, so a stock split never shows up as a crash. Runs without
daily bars (the hourly scans) add the session's close to the stored window.

The scan pipeline calls update_market() each time it writes a market's scan
page (see site_pages.record_page_update), so the files refresh with the daily
scans.

The site branch keeps only its latest commit, so the earlier versions of these
files are not in git. Two things protect them (RUNNERS.md, "The Lab's data"):
`python -m cloud_signal.lab check` puts a market's files back when a run lost
sessions, and archive_session() keeps each session's tables, from which
`python -m cloud_signal.lab backfill` can fill gaps in the history.

Each market's history and price files are its own, so scans of different
markets running in parallel never edit the same file.
"""

from __future__ import annotations

import gzip
import io
import json
import logging
import math
import os
import shutil
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from datetime import date as calendar_date
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

from cloud_signal.site_pages import REPO_ROOT, markets

logger = logging.getLogger(__name__)

LAB_DIR = Path("lab")
CONFIG_FILE = LAB_DIR / "config.json"
HISTORY_DIR = LAB_DIR / "data" / "history"
PRICES_DIR = LAB_DIR / "data" / "prices"

TIMEFRAMES = ("1H", "4H", "1D", "1W", "15D", "1M", "Sum")
# Timeframes stored under an earlier label: Kraken's 15-day bars were "1M".
RENAMED_TIMEFRAMES = {"kraken": {"1M": "15D"}}
# scan key -> (CSV kind, per-timeframe column pattern, sum column)
SCANS = {
    "cloud": ("cloud", "{tf} Cloud Score", "Cloud Score Sum"),
    "tk": ("cloud", "{tf} TKx Score", "TKx Score Sum"),
    "chikou": ("chikou", "{tf} Chikou Count", "Chikou Score Sum"),
}

PRICE_WINDOW = 260        # sessions of closes kept per market (about a year)
VOL_WINDOW = 20           # sessions for realized volatility
HIGH_WINDOW = 252         # sessions for the 52-week high
HIGH_MIN = 126            # need at least this much history to judge "off highs"
CORR_WINDOW = 60          # sessions for average correlation
CORR_MIN = 40
CORR_MAX_SYMBOLS = 300    # cap the correlation matrix for very large markets
MAX_DAILY_MOVE = 0.5      # a daily move beyond ±50% is treated as a data error
# A scan is filed under the calendar date in its market's time zone
# (the optional "timezone" of its entry in scans/markets.json). New York time
# keeps a US close scan that ends after midnight UTC on the session it covers;
# Hong Kong time keeps HK's morning hourly scans (02:37 UTC is 10:37 HKT) on
# their own day instead of the previous session's.
DEFAULT_TIMEZONE = "America/New_York"


# ---------------------------------------------------------------- helpers

def market_timezone(market: dict | None) -> str:
    return (market or {}).get("timezone") or DEFAULT_TIMEZONE


def trades_weekends(market: dict | None) -> bool:
    """Only markets marked "weekends": true in scans/markets.json (crypto) trade on weekends."""
    return bool((market or {}).get("weekends"))


def session_date(when: datetime, timezone: str = DEFAULT_TIMEZONE, weekends: bool = False) -> str:
    """The trading session a scan finished at `when` belongs to (YYYY-MM-DD).

    A weekend scan of a market that is closed on weekends sees Friday's close,
    so it belongs to Friday's session.
    """
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    return trading_day(when.astimezone(ZoneInfo(timezone)).date().isoformat(), weekends)


def trading_day(date: str, weekends: bool = False) -> str:
    """`date`, or the Friday before it if it falls on a weekend the market is closed."""
    day = calendar_date.fromisoformat(date)
    if weekends or day.weekday() < 5:
        return date
    return (day - timedelta(days=day.weekday() - 4)).isoformat()


def last_session(symbols, timezone: str = DEFAULT_TIMEZONE, weekends: bool = False) -> str | None:
    """The newest session these symbols traded in, from this run's hourly bars."""
    last = sorted(_LAST_BARS[s] for s in map(str, symbols) if s in _LAST_BARS)
    if not last:
        return None
    # As in pipeline.split_stale: one odd timestamp must not decide.
    return session_date(last[int(0.75 * (len(last) - 1))].to_pydatetime(), timezone, weekends)


def drop_closed_days(history: dict, prices: pd.DataFrame) -> int:
    """Remove entries for days inside the price window on which nothing traded."""
    if prices.empty:
        return 0
    traded = set(prices.index)
    first, last = min(traded), max(traded)
    closed = [d for d in history["dates"] if first <= d <= last and d not in traded]
    for date in closed:
        index = history["dates"].index(date)
        history["dates"].pop(index)
        for column in history["series"].values():
            column.pop(index)
    return len(closed)


def fold_weekends(history: dict, weekends: bool = False) -> int:
    """Merge weekend entries into their Friday (later values win); returns how many."""
    if weekends:
        return 0
    folded = 0
    for date in [d for d in history["dates"] if trading_day(d) != d]:
        index = history["dates"].index(date)
        values = {key: column[index] for key, column in history["series"].items() if column[index] is not None}
        history["dates"].pop(index)
        for column in history["series"].values():
            column.pop(index)
        put_entry(history, trading_day(date), values)
        folded += 1
    return folded


def fold_weekend_prices(prices: pd.DataFrame, weekends: bool = False) -> pd.DataFrame:
    """The price window with weekend rows filed under Friday (later rows win)."""
    if weekends or prices.empty:
        return prices
    prices = prices.rename(index=lambda d: trading_day(str(d)))
    return prices[~prices.index.duplicated(keep="last")].sort_index()


def csv_paths(market: dict, root: Path) -> dict:
    sum_dir = root / "output" / "sum"
    return {
        "cloud": sum_dir / f"{market['cloud']}-sum-cloud-tkx-merged.csv",
        "chikou": sum_dir / f"{market['chikou']}-chikou-merged.csv",
    }


def load_config(root: Path = REPO_ROOT) -> dict:
    return json.loads((root / CONFIG_FILE).read_text(encoding="utf-8"))


def tracked_symbols(slug: str, config: dict) -> list[str]:
    return [c["symbol"] for c in config["gauge"]["components"] if c["market"] == slug]


def _round(value, digits=1):
    if value is None:
        return None
    try:
        value = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(value):
        return None
    return round(value, digits)


def _numeric(frame: pd.DataFrame, column: str) -> pd.Series:
    return pd.to_numeric(frame[column], errors="coerce") if column in frame else pd.Series(dtype=float)


def _clean_symbols(frame: pd.DataFrame | None) -> pd.DataFrame | None:
    if frame is None or frame.empty or "Symbol" not in frame:
        return None
    frame = frame.copy()
    frame["Symbol"] = frame["Symbol"].astype(str).str.strip()
    return frame.drop_duplicates("Symbol", keep="last").set_index("Symbol")


# ---------------------------------------------------------------- score metrics

def score_metrics(cloud: pd.DataFrame | None, chikou: pd.DataFrame | None, tracked=()) -> dict:
    """Breadth, new crosses, agreement and tracked scores for one session."""
    cloud, chikou = _clean_symbols(cloud), _clean_symbols(chikou)
    frames = {"cloud": cloud, "chikou": chikou}
    out: dict[str, float | None] = {}

    for scan, (kind, pattern, sum_column) in SCANS.items():
        frame = frames[kind]
        if frame is None:
            continue
        for tf in TIMEFRAMES:
            column = sum_column if tf == "Sum" else pattern.format(tf=tf)
            values = _numeric(frame, column).dropna()
            if values.empty:
                continue
            out[f"{scan}.{tf}.bull"] = _round((values > 0).mean() * 100)
            out[f"{scan}.{tf}.bear"] = _round((values < 0).mean() * 100)
            out[f"{scan}.{tf}.median"] = _round(values.median())
        # New crosses: a score of ±1 means the cross happened on the latest bar.
        for tf in ("1D", "1W"):
            values = _numeric(frame, pattern.format(tf=tf)).dropna()
            if not values.empty:
                out[f"cross.{scan}.{tf}.up"] = int((values == 1).sum())
                out[f"cross.{scan}.{tf}.down"] = int((values == -1).sum())

    if cloud is not None:
        out["n"] = int(len(cloud))
        if chikou is not None:
            parts = [
                _numeric(cloud, "1D Cloud Score"),
                _numeric(cloud, "1D TKx Score"),
                _numeric(chikou, "1D Chikou Count"),
            ]
            joined = pd.concat(parts, axis=1, join="inner").dropna()
            if not joined.empty:
                out["agree.bull"] = _round((joined > 0).all(axis=1).mean() * 100)
                out["agree.bear"] = _round((joined < 0).all(axis=1).mean() * 100)
        for symbol in tracked:
            if symbol in cloud.index:
                for tf in ("1D", "1W"):
                    value = _numeric(cloud.loc[[symbol]], f"{tf} Cloud Score")
                    out[f"track.{symbol}.{tf}"] = _round(value.iloc[0]) if len(value) else None
    return out


def closes(cloud: pd.DataFrame | None) -> pd.Series:
    """Each symbol's close from the Cloud CSV (empty when the CSV has none)."""
    cloud = _clean_symbols(cloud)
    if cloud is None or "Close" not in cloud:
        return pd.Series(dtype=float)
    series = pd.to_numeric(cloud["Close"], errors="coerce")
    return series[series > 0]


# ---------------------------------------------------------------- price metrics

def daily_returns(prices: pd.DataFrame) -> pd.DataFrame:
    returns = prices.astype(float).pct_change(fill_method=None)
    return returns.where(returns.abs() <= MAX_DAILY_MOVE)


def equal_weight_return(prev: pd.Series, today: pd.Series) -> float | None:
    """Average one-session return of the symbols priced on both days."""
    both = pd.concat([prev, today], axis=1, join="inner").dropna()
    if both.empty:
        return None
    moves = both.iloc[:, 1] / both.iloc[:, 0] - 1
    moves = moves[moves.abs() <= MAX_DAILY_MOVE]
    return float(moves.mean()) if len(moves) else None


def risk_metrics(prices: pd.DataFrame, returns: pd.DataFrame | None = None) -> dict:
    """Risk measures at the last row of a (dates x symbols) close table.

    ``returns`` are the rows' ``daily_returns``, for a caller that has them.
    """
    out: dict[str, float | None] = {}
    if len(prices) < 2:
        return out
    if returns is None:
        returns = daily_returns(prices)

    # NumPy where it gives the same numbers: a rebuild comes here for hundreds
    # of sessions, and on small tables pandas' overhead was most of the time.
    recent = returns.tail(VOL_WINDOW).to_numpy(dtype=float)
    enough = (~np.isnan(recent)).sum(axis=0) >= VOL_WINDOW * 0.75
    if enough.any():
        vol = np.nanstd(recent[:, enough], axis=0, ddof=1) * math.sqrt(252) * 100
        out["risk.vol"] = _round(np.median(vol))

    if len(prices) >= HIGH_MIN:
        window = prices.tail(HIGH_WINDOW).to_numpy(dtype=float)
        last = window[-1]
        high = np.fmax.reduce(window)
        valid = ~np.isnan(last) & ((~np.isnan(window)).sum(axis=0) >= HIGH_MIN)
        if valid.any():
            out["risk.offHigh"] = _round((last[valid] < high[valid] * 0.8).mean() * 100)

    corr_window = returns.tail(CORR_WINDOW).to_numpy(dtype=float)
    if len(corr_window) >= CORR_MIN:
        filled = (~np.isnan(corr_window)).sum(axis=0) >= len(corr_window) * 0.9
        names = returns.columns
        chosen = sorted(np.flatnonzero(filled), key=lambda n: names[n])[:CORR_MAX_SYMBOLS]
        if len(chosen) >= 3:
            matrix = pd.DataFrame(corr_window[:, chosen]).corr(min_periods=CORR_MIN).to_numpy()
            off_diagonal = matrix[~np.eye(len(chosen), dtype=bool)]
            off_diagonal = off_diagonal[np.isfinite(off_diagonal)]
            if off_diagonal.size:
                out["risk.corr"] = _round(off_diagonal.mean(), 3)
    return out


# ---------------------------------------------------------------- history files

# ---------------------------------------------------------------- adjusted closes

# symbol -> split-adjusted daily closes (index: session date), from this run's scan.
_DAILY_CLOSES: dict[str, pd.Series] = {}
# Markets already rebuilt in this run: each scan page write calls
# update_market(), and one rebuild per run is enough.
_REBUILT: set[str] = set()
# symbol -> start (UTC) of its newest hourly bar in this run. On a market holiday
# it is still the previous session's.
_LAST_BARS: dict[str, pd.Timestamp] = {}
MIN_ADJUSTED_SHARE = 0.5  # rebuild only when most of a market's symbols are known


def daily_closes(frame: pd.DataFrame) -> pd.Series:
    """A provider frame's closes, indexed by session date (YYYY-MM-DD).

    Daily bars are stamped at the session's start: midnight UTC (Yahoo,
    Kraken) or the evening before (OANDA, 21:00/22:00 UTC). Adding 6 hours
    files both under the session they belong to.
    """
    from cloud_signal.pipeline import bar_times

    if "Close" not in frame:
        return pd.Series(dtype=float)
    times = bar_times(frame)
    closes = pd.to_numeric(frame.loc[times.index, "Close"] if not isinstance(frame.index, pd.DatetimeIndex)
                           else frame["Close"], errors="coerce")
    dates = (times + pd.Timedelta(hours=6)).dt.strftime("%Y-%m-%d")
    series = pd.Series(closes.to_numpy(), index=dates.to_numpy(), dtype=float)
    series = series[series > 0]
    return series[~series.index.duplicated(keep="last")]


def remember_last_bars(frames: dict) -> None:
    """Keep the newest hourly bar of each symbol for update_market()."""
    from cloud_signal.pipeline import bar_times

    for symbol, frame in frames.items():
        try:
            times = bar_times(frame)
        except Exception:  # noqa: BLE001 - the Lab is optional
            logger.exception("Could not read the last bar of %s", symbol)
            continue
        if not times.empty:
            _LAST_BARS[str(symbol)] = times.max()


def remember_daily_closes(frames: dict) -> None:
    """Keep this run's daily closes for update_market(), by symbol."""
    for symbol, frame in frames.items():
        try:
            closes = daily_closes(frame)
        except Exception:  # noqa: BLE001 - the Lab is optional
            logger.exception("Could not read daily closes for %s", symbol)
            continue
        if not closes.empty:
            _DAILY_CLOSES[str(symbol)] = closes
    _REBUILT.clear()  # new closes: let each market rebuild once more


def adjusted_prices(symbols) -> pd.DataFrame | None:
    """(dates x symbols) adjusted closes for these symbols, if this run has them."""
    symbols = [str(s) for s in symbols]
    known = [s for s in symbols if s in _DAILY_CLOSES]
    if not symbols or len(known) < len(symbols) * MIN_ADJUSTED_SHARE:
        return None
    prices = pd.DataFrame({s: _DAILY_CLOSES[s] for s in known}).sort_index()
    return prices


def rebuild_from_prices(history: dict, prices: pd.DataFrame) -> int:
    """Recalculate index and risk of the sessions `prices` covers; returns how many."""
    dates, series = history["dates"], history["series"]
    if prices.empty or not dates:
        return 0
    price_dates = list(prices.index)
    covered = [i for i, d in enumerate(dates) if d >= price_dates[0]]
    if not covered:
        return 0
    # Once for all sessions: working them out again for each one took seconds.
    returns = daily_returns(prices)
    level_series = (1 + returns.mean(axis=1).fillna(0.0)).cumprod()

    def level_on(date: str) -> float:
        return float(level_series[level_series.index <= date].iloc[-1])

    index = series.setdefault("index", [None] * len(dates))
    first = covered[0]
    anchor = index[first] if index[first] is not None else 100.0
    base = level_on(dates[first])
    for i in covered:
        index[i] = _round(anchor * level_on(dates[i]) / base, 3)
        for key in [k for k in series if k.startswith("risk.")]:
            series[key][i] = None
        # risk_metrics looks back at most HIGH_WINDOW sessions.
        end = int(prices.index.searchsorted(dates[i], side="right"))
        window = slice(max(0, end - HIGH_WINDOW - 1), end)
        for key, value in risk_metrics(prices.iloc[window], returns.iloc[window]).items():
            series.setdefault(key, [None] * len(dates))[i] = value
    return len(covered)


def empty_history(slug: str) -> dict:
    return {"market": slug, "dates": [], "series": {}}


# On disk a history is {"market", "updated", "keys": ["date", ...], "rows": [[...], ...]}
# with one session per line, so a daily update changes one line in git.
# In memory it is {"market", "updated", "dates": [...], "series": {key: [...]}}.

def _current_key(slug: str, key: str) -> str:
    renamed = RENAMED_TIMEFRAMES.get(slug, {})
    return ".".join(renamed.get(part, part) for part in key.split("."))


def read_history(slug: str, root: Path = REPO_ROOT) -> dict:
    path = root / HISTORY_DIR / f"{slug}.json"
    try:
        stored = json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return empty_history(slug)
    keys, rows = stored.get("keys", ["date"]), stored.get("rows", [])
    history = empty_history(slug)
    history["updated"] = stored.get("updated")
    history["dates"] = [row[0] for row in rows]
    history["series"] = {
        _current_key(slug, key): [row[i] for row in rows] for i, key in enumerate(keys) if i
    }
    return history


def write_history(history: dict, root: Path = REPO_ROOT) -> Path:
    path = root / HISTORY_DIR / f"{history['market']}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    keys = sorted(history["series"])
    head = {"market": history["market"], "updated": history.get("updated"), "keys": ["date", *keys]}
    lines = [json.dumps([date, *(history["series"][k][i] for k in keys)], separators=(",", ":"))
             for i, date in enumerate(history["dates"])]
    text = json.dumps(head, separators=(",", ":"))[:-1] + ',"rows":[\n' + ",\n".join(lines) + "\n]}\n"
    path.write_text(text, encoding="utf-8")
    return path


def put_entry(history: dict, date: str, values: dict) -> None:
    """Insert or replace the entry for `date`, keeping dates sorted."""
    dates, series = history["dates"], history["series"]
    if date in dates:
        index = dates.index(date)
    else:
        index = next((i for i, d in enumerate(dates) if d > date), len(dates))
        dates.insert(index, date)
        for column in series.values():
            column.insert(index, None)
    for key, value in values.items():
        column = series.setdefault(key, [None] * len(dates))
        column[index] = value


def read_prices(slug: str, root: Path = REPO_ROOT) -> pd.DataFrame:
    path = root / PRICES_DIR / f"{slug}.csv"
    if not path.exists():
        return pd.DataFrame()
    return pd.read_csv(path, index_col="Date")


def write_prices(slug: str, prices: pd.DataFrame, root: Path = REPO_ROOT) -> Path:
    path = root / PRICES_DIR / f"{slug}.csv"
    path.parent.mkdir(parents=True, exist_ok=True)
    prices = prices.sort_index().tail(PRICE_WINDOW)
    prices = prices.loc[:, sorted(prices.columns)]
    prices.index.name = "Date"
    prices.to_csv(path, float_format="%.6g")
    return path


def add_session(history: dict, prices: pd.DataFrame, date: str,
                cloud: pd.DataFrame | None, chikou: pd.DataFrame | None,
                tracked=()) -> pd.DataFrame:
    """Fold one session's CSVs into history and the price window; returns the new window."""
    values = score_metrics(cloud, chikou, tracked)
    today = closes(cloud)
    if not today.empty:
        row = today.rename(date).to_frame().T
        prices = prices.drop(index=date, errors="ignore")
        prices = pd.concat([prices, row]).sort_index().tail(PRICE_WINDOW)

        earlier = [d for d in history["dates"] if d < date]
        index_series = history["series"].get("index", [])
        prev_level = None
        if earlier and index_series:
            prev_level = index_series[history["dates"].index(earlier[-1])]
        prev_dates = [d for d in prices.index if d < date]
        move = equal_weight_return(prices.loc[prev_dates[-1]], prices.loc[date]) if prev_dates else None
        if prev_level is None:
            values["index"] = 100.0
        elif move is None:
            values["index"] = prev_level
        else:
            values["index"] = _round(prev_level * (1 + move), 3)
        values.update(risk_metrics(prices.loc[prices.index <= date]))
    put_entry(history, date, values)
    return prices


def _read_csv(path: Path) -> pd.DataFrame | None:
    try:
        return pd.read_csv(path)
    except (FileNotFoundError, pd.errors.EmptyDataError, pd.errors.ParserError):
        return None


def update_market(slug: str, root: Path = REPO_ROOT, when: datetime | None = None) -> Path | None:
    """Record today's session for one market from its current CSVs."""
    market = next((m for m in markets() if m["slug"] == slug), None)
    if market is None:
        return None
    paths = csv_paths(market, root)
    cloud, chikou = _read_csv(paths["cloud"]), _read_csv(paths["chikou"])
    if cloud is None and chikou is None:
        return None
    try:
        tracked = tracked_symbols(slug, load_config(root))
    except (FileNotFoundError, ValueError, KeyError):
        tracked = []
    weekends = trades_weekends(market)
    date = session_date(when or datetime.now(UTC), market_timezone(market), weekends)
    symbols = closes(cloud).index if cloud is not None else []
    # On a holiday the scan sees the previous session's bars: file it there.
    traded = last_session(symbols, market_timezone(market), weekends)
    if traded is not None:
        date = min(date, traded)
    history = read_history(slug, root)
    fold_weekends(history, weekends)
    prices = fold_weekend_prices(read_prices(slug, root), weekends)
    adjusted = adjusted_prices(symbols) if slug not in _REBUILT else None
    if adjusted is not None:
        _REBUILT.add(slug)
        # Replace the stored window (raw closes, possibly across splits).
        prices = adjusted.loc[adjusted.index < date]
        # Holidays recorded as sessions before scans checked for them.
        dropped = drop_closed_days(history, fold_weekend_prices(prices, weekends))
        if dropped:
            logger.info("Lab %s: removed %d days without trading", slug, dropped)
        rebuilt = rebuild_from_prices(history, prices)
        logger.info("Lab %s: rebuilt %d sessions from adjusted closes", slug, rebuilt)
    prices = add_session(history, prices, date, cloud, chikou, tracked)
    archive_session(slug, date, paths)
    history["updated"] = (when or datetime.now(UTC)).astimezone(UTC).isoformat(timespec="seconds")
    write_prices(slug, prices, root)
    return write_history(history, root)


# ---------------------------------------------------------------- keeping the data safe

ARCHIVE_DIR_VARIABLE = "CLOUD_SIGNAL_LAB_ARCHIVE_DIR"
# A run may drop a few sessions: holidays recorded before the prices showed
# that nothing traded (drop_closed_days). More than this is a fault.
MAX_DROPPED_SESSIONS = 3


def _archive_file(root: Path, slug: str, date: str, kind: str) -> Path:
    return root / "sessions" / slug / f"{date}-{kind}.csv.gz"


def archive_session(slug: str, date: str, paths: dict) -> None:
    """Copy the session's CSVs to the archive folder, when one is set.

    scan.yml uploads the folder to R2. A later run of the same session replaces
    the files, so the archive ends up with each session's last tables.
    """
    folder = os.environ.get(ARCHIVE_DIR_VARIABLE)
    if not folder:
        return
    for kind, path in paths.items():
        if path.is_file():
            target = _archive_file(Path(folder), slug, date, kind)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(gzip.compress(path.read_bytes(), mtime=0))


def history_problem(before: dict, after: dict) -> str | None:
    """What `after` lost of the sessions and measures in `before`, if anything."""
    lost = sorted(set(before["dates"]) - set(after["dates"]))
    if len(lost) > MAX_DROPPED_SESSIONS:
        return f"{len(lost)} of {len(before['dates'])} sessions are gone ({lost[0]} to {lost[-1]})"
    keys = sorted(set(before["series"]) - set(after["series"]))
    if keys:
        return f"measures are gone: {', '.join(keys[:5])}"
    return None


def protect_history(before: Path, root: Path = REPO_ROOT) -> dict[str, str]:
    """Put back the files of each market whose history lost data; {slug: problem}.

    `before` holds a copy of lab/data from before the run.
    """
    problems = {}
    for path in sorted((before / HISTORY_DIR).glob("*.json")):
        slug = path.stem
        problem = history_problem(read_history(slug, before), read_history(slug, root))
        if problem is None:
            continue
        problems[slug] = problem
        for relative in (HISTORY_DIR / f"{slug}.json", PRICES_DIR / f"{slug}.csv"):
            if (before / relative).is_file():
                (root / relative).parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(before / relative, root / relative)
    return problems


# ---------------------------------------------------------------- backfill
# Sessions up to the move to the site branch come from master's git history,
# later ones from the archive (a local copy of lab-archive/ in R2).

def _git(root: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=root, check=True, capture_output=True, text=True).stdout


def _last_commit_per_session(root: Path, path: Path, timezone: str = DEFAULT_TIMEZONE,
                             weekends: bool = False) -> dict[str, str]:
    """session date -> hash of the last commit that changed `path` in that session."""
    relative = path.relative_to(root).as_posix()
    log = _git(root, "log", "--format=%H %cI", "--", relative)
    sessions: dict[str, tuple[str, str]] = {}
    for line in log.splitlines():
        commit, stamp = line.split(" ", 1)
        when = datetime.fromisoformat(stamp)
        date = session_date(when, timezone, weekends)
        if date not in sessions or when.isoformat() > sessions[date][1]:
            sessions[date] = (commit, when.isoformat())
    return {date: commit for date, (commit, _) in sessions.items()}


class _Blobs:
    """Reads file contents at many commits through one `git cat-file --batch`."""

    def __init__(self, root: Path):
        self.proc = subprocess.Popen(["git", "cat-file", "--batch"], cwd=root,
                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE)

    def read(self, commit: str, relative: str) -> bytes | None:
        self.proc.stdin.write(f"{commit}:{relative}\n".encode())
        self.proc.stdin.flush()
        header = self.proc.stdout.readline().decode().split()
        if len(header) < 3 or header[1] == "missing":
            return None
        size = int(header[2])
        data = self.proc.stdout.read(size)
        self.proc.stdout.read(1)  # trailing newline
        return data

    def close(self):
        self.proc.stdin.close()
        self.proc.wait()


def _archived_sessions(archive: Path | None, slug: str, kind: str) -> dict[str, Path]:
    if archive is None:
        return {}
    end = f"-{kind}.csv.gz"
    return {path.name.removesuffix(end): path for path in (archive / "sessions" / slug).glob(f"*{end}")}


def _match_index(history: dict, stored: dict) -> None:
    """Put `history`'s index, which starts at 100 again, on the stored one's level."""
    index = history["series"].get("index")
    levels = {d: v for d, v in zip(stored["dates"], stored["series"].get("index", []), strict=False) if v}
    common = [i for i, d in enumerate(history["dates"]) if index and index[i] and d in levels]
    if not index or not common:
        return
    factors = {i: levels[history["dates"][i]] / index[i] for i in common}
    history["series"]["index"] = [
        None if value is None else _round(value * factors[min(common, key=lambda c: abs(c - i))], 3)
        for i, value in enumerate(index)
    ]


def backfill_market(market: dict, root: Path = REPO_ROOT, config: dict | None = None,
                    archive: Path | None = None, replace: bool = False) -> Path | None:
    """Fill the gaps in one market's history from the sessions' tables.

    Stored values stay: some sessions cannot be rebuilt exactly, or at all, as
    their tables were saved under earlier rules. `replace` rebuilds every
    session that has tables, and keeps only the others.
    """
    slug = market["slug"]
    paths = csv_paths(market, root)
    timezone, weekends = market_timezone(market), trades_weekends(market)
    cloud_sessions: dict[str, str | Path] = {
        **_last_commit_per_session(root, paths["cloud"], timezone, weekends),
        **_archived_sessions(archive, slug, "cloud"),
    }
    if not cloud_sessions:
        return None
    chikou_sessions: dict[str, str | Path] = {
        **_last_commit_per_session(root, paths["chikou"], timezone, weekends),
        **_archived_sessions(archive, slug, "chikou"),
    }
    tracked = tracked_symbols(slug, config or load_config(root))
    blobs = _Blobs(root)
    stored = read_history(slug, root)
    history, prices = empty_history(slug), pd.DataFrame()

    def frame(source: str | Path | None, path: Path) -> pd.DataFrame | None:
        """The CSV in an archived file, or in a commit."""
        if source is None:
            return None
        if isinstance(source, Path):
            data = gzip.decompress(source.read_bytes())
        else:
            data = blobs.read(source, path.relative_to(root).as_posix())
        if not data:
            return None
        try:
            return pd.read_csv(io.BytesIO(data))
        except (pd.errors.EmptyDataError, pd.errors.ParserError):
            return None

    chikou_dates = sorted(chikou_sessions)
    try:
        for date in sorted(cloud_sessions):
            cloud = frame(cloud_sessions[date], paths["cloud"])
            if cloud is None:  # e.g. the commit that removed the file from master
                continue
            # Use the latest Chikou file from this session or up to 3 days before.
            earlier = [d for d in chikou_dates if d <= date]
            chikou_commit = None
            if earlier and (datetime.fromisoformat(date) - datetime.fromisoformat(earlier[-1])).days <= 3:
                chikou_commit = chikou_sessions[earlier[-1]]
            prices = add_session(history, prices, date,
                                 cloud,
                                 frame(chikou_commit, paths["chikou"]), tracked)
    finally:
        blobs.close()
    if not history["dates"]:
        return None
    if not replace:
        _match_index(history, stored)
    rebuilt = set(history["dates"])
    for i, date in enumerate(stored["dates"]):
        if not replace or date not in rebuilt:
            put_entry(history, date, {key: column[i] for key, column in stored["series"].items()
                                      if column[i] is not None})
    history["updated"] = datetime.now(UTC).isoformat(timespec="seconds")
    write_prices(slug, prices, root)
    return write_history(history, root)


def backfill(root: Path = REPO_ROOT, slugs: list[str] | None = None, archive: Path | None = None,
             replace: bool = False) -> None:
    config = load_config(root)
    for market in markets():
        if slugs and market["slug"] not in slugs:
            continue
        path = backfill_market(market, root, config, archive, replace)
        print(f"{market['slug']}: {path}")


if __name__ == "__main__":
    if len(sys.argv) >= 2 and sys.argv[1] == "backfill":
        rest = sys.argv[2:]
        folder, replace = None, "--replace" in rest
        rest = [argument for argument in rest if argument != "--replace"]
        if rest[:1] == ["--archive"]:
            folder, rest = Path(rest[1]), rest[2:]
            if not (folder / "sessions").is_dir():
                sys.exit(f"No sessions folder in {folder}")
        backfill(slugs=rest or None, archive=folder, replace=replace)
    elif len(sys.argv) == 3 and sys.argv[1] == "check":
        # The folder must hold a copy: checking against nothing protects nothing.
        if not any((Path(sys.argv[2]) / HISTORY_DIR).glob("*.json")):
            sys.exit(f"No Lab history in {sys.argv[2]}")
        found = protect_history(Path(sys.argv[2]))
        for slug, problem in found.items():
            print(f"::error::Lab history of {slug} put back: {problem}")
        sys.exit(1 if found else 0)
    elif len(sys.argv) >= 3 and sys.argv[1] == "update":
        for slug in sys.argv[2:]:
            print(update_market(slug))
    elif len(sys.argv) >= 2 and sys.argv[1] == "fold-weekends":
        for market in markets():
            weekends = trades_weekends(market)
            history = read_history(market["slug"])
            folded = fold_weekends(history, weekends)
            prices = read_prices(market["slug"])
            if folded:
                write_history(history)
            if not prices.empty:
                write_prices(market["slug"], fold_weekend_prices(prices, weekends))
            print(f"{market['slug']}: folded {folded} weekend sessions")
    else:
        print("usage: python -m cloud_signal.lab backfill [--archive DIR] [--replace] [slug ...] | check DIR | update <slug> ... | fold-weekends")
