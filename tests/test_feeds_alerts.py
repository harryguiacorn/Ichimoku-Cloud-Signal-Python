"""Alerts: new Cloud, TK Cross and Chikou states, event store."""

import json

import pandas as pd
import pytest

from cloud_signal import pipeline
from cloud_signal.feeds import alerts, detect_alerts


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


# ------------------------------------------------------------- breakouts


def test_only_closed_first_bars_of_a_cloud_state_are_events():
    now = _utc("2026-12-21 16:37")  # 11:37 New York
    table = _table(
        [
            ("2026-12-21 15:30:00+00:00", "NEW", 1, 1),     # closed 16:30: event
            ("2026-12-21 16:30:00+00:00", "OPEN", 1, 1),    # still forming
            ("2026-12-21 15:30:00+00:00", "SECOND", 1, 2),  # already above
            ("2026-12-21 15:30:00+00:00", "BELOW", -1, 1),  # first close below: event
            ("2026-12-21 15:30:00+00:00", "INSIDE", 0, 0),
            ("2026-12-21 11:30:00+00:00", "OLD", 1, 1),     # closed > 3 hours ago
        ]
    )
    events = alerts.find_events(table, US, _hourly(US), now)
    assert [(e["symbol"], e["signal"]) for e in events] == [
        ("NEW", "cloud_first_close_above"),
        ("BELOW", "cloud_first_close_below"),
    ]
    event = events[0]
    assert event["bar_start"] == "2026-12-21T15:30:00+00:00"
    assert event["bar_end"] == "2026-12-21T16:30:00+00:00"
    assert event["markets"] == ["US"]
    assert event["timeframe"] == "1H"
    assert event["id"] == "cloud_first_close_above:1H:yahoo:NEW:2026-12-21T15:30:00+00:00"


def test_last_bar_of_the_day_counts_once_the_market_closes():
    # 16:07 New York: the 15:30 bar closed at 16:00, half an hour early.
    table = _table([("2026-12-21 20:30:00+00:00", "LATE", 1, 1)])
    events = alerts.find_events(table, US, _hourly(US), _utc("2026-12-21 21:07"))
    assert [e["symbol"] for e in events] == ["LATE"]
    # Without the session end it would still look open.
    assert alerts.find_events(table, CRYPTO, _hourly(CRYPTO), _utc("2026-12-21 21:07")) == []


def test_naive_bar_times_are_utc():
    # Kraken bars have no time zone.
    table = _table([("2026-12-19 21:00:00", "BTCUSD", 1, 1), ("2026-12-19 22:00:00", "ETHUSD", 1, 1)])
    events = alerts.find_events(table, CRYPTO, _hourly(CRYPTO), _utc("2026-12-19 22:59:51"))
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


def test_unknown_timeframes_are_refused():
    with pytest.raises(ValueError, match="Unknown timeframe"):
        alerts.detect([US], timeframe_keys=["2h"])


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
    # 30 days: the pro site's alerts page shows this much history.
    old = {"id": "old", "symbol": "A", "markets": [], "bar_start": "2026-11-20T15:30:00+00:00"}
    month = {"id": "month", "symbol": "C", "markets": [], "bar_start": "2026-11-25T15:30:00+00:00"}
    recent = {"id": "new", "symbol": "B", "markets": [], "bar_start": "2026-12-20T15:30:00+00:00"}
    result = alerts.merge_events([old, month, recent], [], _utc("2026-12-21 16:37"))
    assert [e["id"] for e in result.events] == ["new", "month"]  # newest first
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
    # Counts only: this repository's run summaries are public.
    text = summary.read_text()
    assert "1 new alert event(s)" in text and "AAPL" not in text
    assert json.loads((workdir / "build/alerts/events.json").read_text())["events"][0]["symbol"] == "AAPL"


# ------------------------------------------------------------- published tables


def _published(rows):
    """rows: (bar start, bar end, closed, symbol, direction, count), as the public scans write them."""
    return pd.DataFrame(
        [
            {
                "Datetime": start,
                "Bar End": end,
                "Closed": closed,
                "Symbol": symbol,
                "Name": f"{symbol} Inc",
                "Close": 100.5,
                "Cloud Direction": direction,
                "Cloud Count": count,
            }
            for start, end, closed, symbol, direction, count in rows
        ]
    )


def test_bar_forming_when_fetched_is_never_an_event():
    # Fetched at 16:07 UTC, read at 17:40: the 16:00 bar has ended by now, but
    # its values are from seven minutes in, so it must not count.
    table = _published(
        [
            ("2026-12-21 15:00:00+00:00", "2026-12-21T16:00:00+00:00", True, "DONE", 1, 1),
            ("2026-12-21 16:00:00+00:00", "2026-12-21T17:00:00+00:00", False, "PARTIAL", 1, 1),
        ]
    )
    events = alerts.find_events(table, CRYPTO, _hourly(CRYPTO), _utc("2026-12-21 17:40"))
    assert [e["symbol"] for e in events] == ["DONE"]
    assert events[0]["bar_end"] == "2026-12-21T16:00:00+00:00"


def test_published_bar_end_is_used_and_read_back_from_csv(tmp_path):
    # The session-cut end comes from the table; Closed survives a CSV round trip.
    table = _published(
        [("2026-12-21 20:30:00+00:00", "2026-12-21T21:00:00+00:00", True, "LATE", 1, 1)]
    )
    path = tmp_path / "recent.csv"
    table.to_csv(path, index=False)
    events = alerts.find_events(pd.read_csv(path), CRYPTO, _hourly(CRYPTO), _utc("2026-12-21 21:07"))
    assert [(e["symbol"], e["bar_end"]) for e in events] == [("LATE", "2026-12-21T21:00:00+00:00")]


def test_detect_reads_tables_from_the_public_checkout(tmp_path):
    public = tmp_path / "public-data"
    path = public / pipeline.recent_cloud_path(US, _hourly(US))
    path.parent.mkdir(parents=True)
    _published(
        [("2026-12-21 15:30:00+00:00", "2026-12-21T16:30:00+00:00", True, "AAPL", 1, 1)]
    ).to_csv(path, index=False)
    events = alerts.detect([US], now=_utc("2026-12-21 16:37"), tables_root=public)
    assert [e["symbol"] for e in events] == ["AAPL"]
    assert alerts.detect([US], now=_utc("2026-12-21 16:37"), tables_root=tmp_path) == []


# ------------------------------------------------------------- TK Cross, Chikou, longer bars


def _signals(rows):
    """rows: (bar start, bar end, closed, symbol, cloud, tkx, chikou), each signal
    a (direction, count) pair, as the public scans write every timeframe."""
    return pd.DataFrame(
        [
            {
                "Datetime": start,
                "Bar End": end,
                "Closed": closed,
                "Symbol": symbol,
                "Name": f"{symbol} Inc",
                "Close": 100.5,
                "Cloud Direction": cloud[0],
                "Cloud Count": cloud[1],
                "TKx Direction": tkx[0],
                "TKx Count": tkx[1],
                "Chikou Direction": chikou[0],
                "Chikou Count": chikou[1],
            }
            for start, end, closed, symbol, cloud, tkx, chikou in rows
        ]
    )


def _timeframe(spec, key):
    return next(t for t in spec.timeframes if t.key == key)


US_ALL = _spec("US", timezone="America/New_York", ends=["16:00"], timeframes=("1h", "d", "w", "m"))


def test_tk_crosses_and_chikou_crosses_are_events():
    table = _signals(
        [
            ("2026-12-18", "2026-12-18T21:00:00+00:00", True, "TKUP", (1, 9), (1, 1), (1, 4)),
            ("2026-12-18", "2026-12-18T21:00:00+00:00", True, "TKDOWN", (1, 9), (-1, 1), (1, 4)),
            ("2026-12-18", "2026-12-18T21:00:00+00:00", True, "CHUP", (0, 0), (1, 3), (1, 1)),
            # The scans sign the Chikou count: -1 is the first bar below.
            ("2026-12-18", "2026-12-18T21:00:00+00:00", True, "CHDOWN", (-1, 5), (-1, 2), (-1, -1)),
            ("2026-12-18", "2026-12-18T21:00:00+00:00", True, "QUIET", (1, 9), (1, 2), (1, 2)),
            ("2026-12-18", "2026-12-18T21:00:00+00:00", True, "STILLDOWN", (-1, 5), (-1, 2), (-1, -2)),
            ("2026-12-18", "2026-12-18T21:00:00+00:00", True, "HELDDOWN", (-1, 5), (-1, 2), (0, -1)),
        ]
    )
    events = alerts.find_events(table, US_ALL, _timeframe(US_ALL, "d"), _utc("2026-12-19 10:00"))
    assert sorted((e["symbol"], e["signal"]) for e in events) == [
        ("CHDOWN", "chikou_cross_below"),
        ("CHUP", "chikou_cross_above"),
        ("TKDOWN", "tk_cross_bearish"),
        ("TKUP", "tk_cross_bullish"),
    ]
    assert {e["timeframe"] for e in events} == {"1D"}
    assert events[0]["id"].startswith(events[0]["signal"] + ":1D:yahoo:")


def test_one_bar_can_start_several_states():
    table = _signals(
        [("2026-12-18", "2026-12-18T21:00:00+00:00", True, "ALL", (1, 1), (1, 1), (1, 1))]
    )
    events = alerts.find_events(table, US_ALL, _timeframe(US_ALL, "d"), _utc("2026-12-19 10:00"))
    assert [e["signal"] for e in events] == [
        "cloud_first_close_above", "tk_cross_bullish", "chikou_cross_above",
    ]
    assert len({e["id"] for e in events}) == 3


@pytest.mark.parametrize(
    ("key", "start", "end", "found_at", "missed_at"),
    [
        # Friday's daily bar is still announced on Monday's scan, not Wednesday's.
        ("d", "2026-12-18", "2026-12-18T21:00:00+00:00", "2026-12-21 21:15", "2026-12-23 21:15"),
        ("w", "2026-12-14", "2026-12-18T21:00:00+00:00", "2026-12-18 21:15", "2026-12-23 21:15"),
        ("m", "2026-11-01", "2026-11-30T21:00:00+00:00", "2026-11-30 21:15", "2026-12-05 21:15"),
    ],
)
def test_longer_bars_are_announced_for_four_days(key, start, end, found_at, missed_at):
    table = _signals([(start, end, True, "AAPL", (1, 1), (1, 5), (1, 5))])
    timeframe = _timeframe(US_ALL, key)
    found = alerts.find_events(table, US_ALL, timeframe, _utc(found_at))
    assert [(e["timeframe"], e["bar_end"]) for e in found] == [(timeframe.label, _utc(end).isoformat())]
    assert alerts.find_events(table, US_ALL, timeframe, _utc(missed_at)) == []


def test_daily_bar_not_closed_when_fetched_is_never_an_event():
    table = _signals([("2026-12-21", "2026-12-21T21:00:00+00:00", False, "AAPL", (1, 1), (1, 1), (1, 1))])
    assert alerts.find_events(table, US_ALL, _timeframe(US_ALL, "d"), _utc("2026-12-22 10:00")) == []


def test_daily_tables_without_bar_ends_are_skipped():
    table = _table([("2026-12-18", "AAPL", 1, 1)])
    assert alerts.find_events(table, US_ALL, _timeframe(US_ALL, "d"), _utc("2026-12-19 10:00")) == []


def test_tables_from_before_tk_and_chikou_give_cloud_events_only():
    table = _published(
        [("2026-12-21 15:30:00+00:00", "2026-12-21T16:30:00+00:00", True, "AAPL", 1, 1)]
    )
    events = alerts.find_events(table, US, _hourly(US), _utc("2026-12-21 16:37"))
    assert [e["signal"] for e in events] == ["cloud_first_close_above"]


def test_detect_reads_every_timeframe(tmp_path):
    public = tmp_path / "public-data"
    rows = {
        "1h": ("2026-12-21 15:30:00+00:00", "2026-12-21T16:30:00+00:00"),
        "d": ("2026-12-18", "2026-12-18T21:00:00+00:00"),
    }
    for key, (start, end) in rows.items():
        path = public / pipeline.recent_cloud_path(US_ALL, _timeframe(US_ALL, key))
        path.parent.mkdir(parents=True, exist_ok=True)
        _signals([(start, end, True, "AAPL", (1, 1), (1, 2), (1, 2))]).to_csv(path, index=False)

    now = _utc("2026-12-21 16:37")
    events = alerts.detect([US_ALL], now=now, tables_root=public)
    assert [e["timeframe"] for e in events] == ["1D", "1H"]  # oldest bar first
    hourly_only = alerts.detect([US_ALL], timeframe_keys=["1h"], now=now, tables_root=public)
    assert [e["timeframe"] for e in hourly_only] == ["1H"]


def test_retention_counts_from_the_bar_end():
    # A monthly bar starts a month before it ends: kept for 30 days from its end.
    monthly = {
        "id": "m", "symbol": "A", "markets": [],
        "bar_start": "2026-11-01T00:00:00+00:00", "bar_end": "2026-11-30T21:00:00+00:00",
    }
    kept = alerts.merge_events([monthly], [], _utc("2026-12-21 16:37"))
    assert [e["id"] for e in kept.events] == ["m"]
    gone = alerts.merge_events([monthly], [], _utc("2027-01-02 00:00"))
    assert gone.events == []


def test_label_names_the_signal():
    assert alerts.label({"signal": "tk_cross_bullish"}) == "bullish TK cross"
    assert alerts.label({"signal": "new_kind"}) == "new kind"


def test_require_events_never_starts_a_new_list(workdir):
    path = workdir / "events.json"
    arguments = ["--events", str(path), "--require-events", "--now", "2026-12-21T21:07:00Z"]
    assert detect_alerts.cli(arguments) == 1
    path.write_text("<html>error</html>", encoding="utf-8")
    assert detect_alerts.cli(arguments) == 1
    assert path.read_text(encoding="utf-8") == "<html>error</html>"
    alerts.save_events([], path)
    assert detect_alerts.cli(arguments) == 0
