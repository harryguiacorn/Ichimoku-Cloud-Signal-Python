"""Cloud alerts: closed-bar rule, first close above the cloud, event store."""

import json

import numpy as np
import pandas as pd
import pytest

from cloud_signal import alerts, pipeline
from cloud_signal.runners import detect_alerts


def _spec(name="US", provider="yahoo", timezone=None, ends=(), timeframes=("1h", "d")):
    raw = {
        "name": name,
        "provider": provider,
        "asset_list": "assets.csv",
        "data_dir": f"data/{name.lower()}",
        "file_prefix": name,
        "cloud_title": f"{name} Cloud Scan",
        "chikou_title": f"{name} Chikou Scan",
        "timeframes": list(timeframes),
    }
    if timezone:
        raw["session_timezone"] = timezone
        raw["session_ends"] = list(ends)
    return pipeline._build_spec(raw)


US = _spec("US", timezone="America/New_York", ends=["16:00"])
HK = _spec("HK", timezone="Asia/Hong_Kong", ends=["12:00", "16:00"])
CRYPTO = _spec("Crypto", provider="kraken", timeframes=("1h", "4h"))
HOUR = pd.Timedelta(hours=1)


def _utc(text):
    return pd.Timestamp(text, tz="UTC")


def _hourly(spec):
    return next(t for t in spec.timeframes if t.key == "1h")


def _table(rows):
    """rows: (bar start, symbol, direction, count)."""
    return pd.DataFrame(
        [
            {
                "Datetime": start,
                "Symbol": symbol,
                "Name": f"{symbol} Inc",
                "Close": 100.5,
                "Cloud Direction": direction,
                "Cloud Count": count,
            }
            for start, symbol, direction, count in rows
        ]
    )


# ------------------------------------------------------------- bar ends


@pytest.mark.parametrize(
    ("spec", "start", "end"),
    [
        # US winter (EST): the 15:30 bar is cut at the 16:00 close (21:00 UTC).
        (US, "2026-12-21 20:30", "2026-12-21 21:00"),
        (US, "2026-12-21 19:30", "2026-12-21 20:30"),
        # US summer (EDT): the close is at 20:00 UTC.
        (US, "2026-07-14 19:30", "2026-07-14 20:00"),
        # Hong Kong: the 11:30 bar ends at the 12:00 lunch break (04:00 UTC).
        (HK, "2026-12-21 03:30", "2026-12-21 04:00"),
        (HK, "2026-12-21 07:00", "2026-12-21 08:00"),
        # No session: always a full bar.
        (CRYPTO, "2026-12-21 23:00", "2026-12-22 00:00"),
    ],
)
def test_bar_end_is_cut_at_session_ends(spec, start, end):
    assert alerts.bar_end(_utc(start), HOUR, spec) == _utc(end)


# ------------------------------------------------------------- breakouts


def test_only_closed_first_bars_above_the_cloud_are_breakouts():
    now = _utc("2026-12-21 16:37")  # 11:37 New York
    table = _table(
        [
            ("2026-12-21 15:30:00+00:00", "NEW", 1, 1),     # closed 16:30: event
            ("2026-12-21 16:30:00+00:00", "OPEN", 1, 1),    # still forming
            ("2026-12-21 15:30:00+00:00", "SECOND", 1, 2),  # already above
            ("2026-12-21 15:30:00+00:00", "BELOW", -1, 1),  # first close below
            ("2026-12-21 15:30:00+00:00", "INSIDE", 0, 0),
            ("2026-12-21 11:30:00+00:00", "OLD", 1, 1),     # closed > 3 hours ago
        ]
    )
    events = alerts.find_breakouts(table, US, _hourly(US), now)
    assert [e["symbol"] for e in events] == ["NEW"]
    event = events[0]
    assert event["bar_start"] == "2026-12-21T15:30:00+00:00"
    assert event["bar_end"] == "2026-12-21T16:30:00+00:00"
    assert event["markets"] == ["US"]
    assert event["timeframe"] == "1H"
    assert event["id"] == "cloud_first_close_above:1H:yahoo:NEW:2026-12-21T15:30:00+00:00"


def test_last_bar_of_the_day_counts_once_the_market_closes():
    # 16:07 New York: the 15:30 bar closed at 16:00, half an hour early.
    table = _table([("2026-12-21 20:30:00+00:00", "LATE", 1, 1)])
    events = alerts.find_breakouts(table, US, _hourly(US), _utc("2026-12-21 21:07"))
    assert [e["symbol"] for e in events] == ["LATE"]
    # Without the session end it would still look open.
    assert alerts.find_breakouts(table, CRYPTO, _hourly(CRYPTO), _utc("2026-12-21 21:07")) == []


def test_naive_bar_times_are_utc():
    # Kraken bars have no time zone.
    table = _table([("2026-12-19 21:00:00", "BTCUSD", 1, 1), ("2026-12-19 22:00:00", "ETHUSD", 1, 1)])
    events = alerts.find_breakouts(table, CRYPTO, _hourly(CRYPTO), _utc("2026-12-19 22:59:51"))
    assert [e["symbol"] for e in events] == ["BTCUSD"]


# ------------------------------------------------------------- detect


@pytest.fixture
def workdir(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    return tmp_path


def _write_recent(spec, rows):
    path = pipeline.recent_cloud_path(spec, _hourly(spec))
    path.parent.mkdir(parents=True, exist_ok=True)
    _table(rows).to_csv(path, index=False)


def test_symbol_in_several_markets_is_one_event(workdir):
    sp500 = _spec("SP500", timezone="America/New_York", ends=["16:00"])
    nasdaq = _spec("Nasdaq", timezone="America/New_York", ends=["16:00"])
    not_scanned = _spec("Dow", timezone="America/New_York", ends=["16:00"])
    bar = "2026-12-21 15:30:00+00:00"
    _write_recent(sp500, [(bar, "AAPL", 1, 1), (bar, "XOM", 1, 1)])
    _write_recent(nasdaq, [(bar, "AAPL", 1, 1)])

    events = alerts.detect([sp500, nasdaq, not_scanned], now=_utc("2026-12-21 16:37"))
    assert [(e["symbol"], e["markets"]) for e in events] == [
        ("AAPL", ["SP500", "Nasdaq"]),
        ("XOM", ["SP500"]),
    ]


def test_daily_alerts_are_refused():
    with pytest.raises(ValueError, match="intraday"):
        alerts.detect([US], timeframe_key="d")


# ------------------------------------------------------------- store


def test_run_announces_each_bar_once_and_rewrites_only_on_change(workdir):
    path = workdir / "alerts" / "events.json"
    bar = "2026-12-21 15:30:00+00:00"
    _write_recent(US, [(bar, "AAPL", 1, 1)])

    first = alerts.run([US], now=_utc("2026-12-21 16:37"), events_path=path)
    assert [e["symbol"] for e in first] == ["AAPL"]
    assert first[0]["detected_at"] == "2026-12-21T16:37:00+00:00"
    stored = json.loads(path.read_text())
    assert stored["version"] == 1
    assert [e["symbol"] for e in stored["events"]] == ["AAPL"]

    # A rerun in the same hour finds the same bar: nothing new, file untouched.
    before = path.read_bytes()
    path.touch()
    mtime = path.stat().st_mtime_ns
    again = alerts.run([US], now=_utc("2026-12-21 16:52"), events_path=path)
    assert again == []
    assert path.read_bytes() == before
    assert path.stat().st_mtime_ns == mtime


def test_known_event_gains_new_markets_but_keeps_its_detection_time():
    event = {
        "id": "x",
        "symbol": "AAPL",
        "markets": ["SP500"],
        "bar_start": "2026-12-21T15:30:00+00:00",
        "detected_at": "2026-12-21T16:37:00+00:00",
    }
    found = [dict(event, markets=["Nasdaq"], detected_at=None)]
    result = alerts.merge_events([event], found, _utc("2026-12-21 16:52"))
    assert result.new == []
    assert result.changed
    assert result.events[0]["markets"] == ["SP500", "Nasdaq"]
    assert result.events[0]["detected_at"] == "2026-12-21T16:37:00+00:00"
    assert event["markets"] == ["SP500"]  # the stored list is not mutated


def test_old_events_are_dropped_after_retention():
    old = {"id": "old", "symbol": "A", "markets": [], "bar_start": "2026-12-10T15:30:00+00:00"}
    recent = {"id": "new", "symbol": "B", "markets": [], "bar_start": "2026-12-20T15:30:00+00:00"}
    result = alerts.merge_events([old, recent], [], _utc("2026-12-21 16:37"))
    assert [e["id"] for e in result.events] == ["new"]
    assert result.changed


def test_unreadable_store_starts_empty(tmp_path):
    path = tmp_path / "events.json"
    path.write_text("{not json", encoding="utf-8")
    assert alerts.load_events(path) == []


def test_cli_writes_step_summary(workdir, monkeypatch):
    config = workdir / "markets.toml"
    config.write_text(
        """
[[market]]
name = "US"
provider = "yahoo"
asset_list = "assets.csv"
data_dir = "data/us"
file_prefix = "US"
cloud_title = "US Cloud Scan"
chikou_title = "US Chikou Scan"
timeframes = ["1h", "d"]
session_timezone = "America/New_York"
session_ends = ["16:00"]
""",
        encoding="utf-8",
    )
    monkeypatch.setenv("CLOUD_SIGNAL_MARKETS_CONFIG", str(config))
    summary = workdir / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    _write_recent(US, [("2026-12-21 20:30:00+00:00", "AAPL", 1, 1)])

    assert detect_alerts.cli(["--now", "2026-12-21T21:07:00Z"]) == 0
    text = summary.read_text()
    assert "| AAPL | AAPL Inc | US | 1H | 2026-12-21 21:00:00 | 100.5 |" in text
    assert json.loads((workdir / "alerts/events.json").read_text())["events"][0]["symbol"] == "AAPL"


# ------------------------------------------------------------- config


@pytest.mark.parametrize(
    ("extra", "message"),
    [
        ({"session_ends": ["16:00"]}, "needs session_timezone"),
        ({"session_timezone": "Mars/Base"}, "unknown session_timezone"),
        ({"session_timezone": "UTC", "session_ends": ["4pm"]}, "HH:MM"),
    ],
)
def test_bad_session_config_is_rejected(extra, message):
    raw = {
        "name": "Bad",
        "provider": "yahoo",
        "asset_list": "a.csv",
        "data_dir": "d",
        "file_prefix": "Bad",
        "cloud_title": "t",
        "chikou_title": "t",
        "timeframes": ["1h"],
        **extra,
    }
    with pytest.raises(ValueError, match=message):
        pipeline._build_spec(raw)


# ------------------------------------------------------------- pipeline


def test_scan_writes_recent_cloud_table_for_intraday_only(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("CLOUD_SIGNAL_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.delenv("CLOUD_SIGNAL_WRITE_DEBUG_FILES", raising=False)
    (tmp_path / "assets.csv").write_text(
        "symbol,name\nUP/USD,Rising\nDOWN/USD,Falling\n", encoding="utf-8"
    )

    def bars(periods, freq, drift):
        close = 100 + np.cumsum(np.full(periods, drift))
        return pd.DataFrame(
            {
                "Datetime": pd.date_range("2026-01-01", periods=periods, freq=freq),
                "Open": close - 0.5,
                "High": close + 1,
                "Low": close - 1,
                "Close": close,
                "Volume": 1000.0,
            }
        )

    def fake_fetch(symbols, interval, lookback, data_path):
        freq = "h" if interval == "60" else "D"
        return {"UPUSD": bars(200, freq, 0.5), "DOWNUSD": bars(200, freq, -0.5)}

    monkeypatch.setitem(pipeline.FETCHERS, "kraken", fake_fetch)
    spec = _spec("TestMarket", provider="kraken", timeframes=("1h", "d"))
    pipeline.run(spec, update_symbols=False)

    hourly = pd.read_csv(tmp_path / "output/cloud/TestMarket-cloud-1H-recent.csv")
    assert not (tmp_path / "output/cloud/TestMarket-cloud-D-recent.csv").exists()
    assert list(hourly.columns) == [
        "Datetime", "Symbol", "Name", "Close", "Cloud Direction", "Cloud Count",
    ]
    assert hourly.groupby("Symbol").size().to_dict() == {
        "DOWNUSD": pipeline.RECENT_BARS,
        "UPUSD": pipeline.RECENT_BARS,
    }
    up = hourly[hourly["Symbol"] == "UPUSD"]
    assert set(up["Name"]) == {"Rising"}
    assert set(up["Cloud Direction"]) == {1}
    # The last row matches the latest-row table the pages use.
    latest = pd.read_csv(tmp_path / "output/cloud/TestMarket-cloud-1H.csv").set_index("Symbol")
    assert up.iloc[-1]["Cloud Count"] == latest.loc["UPUSD", "1H Cloud Count"]
    assert up.iloc[-1]["Datetime"] == latest.loc["UPUSD", "Datetime"]
