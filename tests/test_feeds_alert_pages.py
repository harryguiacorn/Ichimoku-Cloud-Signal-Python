"""Alert events split into day files and an index for the pro site."""

import json
from datetime import UTC, datetime

from cloud_signal.feeds import alert_pages


def _event(symbol, bar_end, signal="tk_cross_bullish", timeframe="1D", markets=("SPX500",)):
    return {"id": f"{signal}:{timeframe}:{symbol}:{bar_end}", "symbol": symbol, "signal": signal,
            "timeframe": timeframe, "markets": list(markets), "bar_end": bar_end}


EVENTS = [
    _event("MSFT", "2026-12-28T15:30:00+00:00", "cloud_first_close_above", "1H", ("SPX500", "Nas100")),
    _event("AAPL", "2026-12-28T21:00:00+00:00"),
    _event("XOM", "2026-12-28T21:00:00+00:00", "chikou_cross_below"),
    _event("BTCUSD", "2026-12-27T00:00:00+00:00", markets=("Kraken",)),
    {"id": "bad", "symbol": "BAD", "markets": []},  # no bar times: left out
]


def test_days_newest_first_with_events_newest_bar_first():
    pages = alert_pages.build(EVENTS, now=datetime(2026, 12, 28, 22, 0, tzinfo=UTC))
    index = pages["index"]
    assert index["generated_at"] == "2026-12-28T22:00:00+00:00"
    assert index["total"] == 4
    assert index["retention_days"] == 30
    assert index["days"] == [{"date": "2026-12-28", "count": 3}, {"date": "2026-12-27", "count": 1}]
    assert [e["symbol"] for e in pages["days"]["2026-12-28"]] == ["AAPL", "XOM", "MSFT"]


def test_counts_for_the_filters():
    counts = alert_pages.build(EVENTS)["index"]["counts"]
    assert counts["markets"] == {"SPX500": 3, "Nas100": 1, "Kraken": 1}
    assert counts["signals"] == {"tk_cross_bullish": 2, "cloud_first_close_above": 1, "chikou_cross_below": 1}
    assert counts["timeframes"] == {"1D": 3, "1H": 1}


def test_write_replaces_old_day_files(tmp_path):
    out = tmp_path / "alerts"
    (out / "days").mkdir(parents=True)
    (out / "days" / "2026-11-01.json").write_text("{}")
    alert_pages.write(alert_pages.build(EVENTS), out)
    assert sorted(p.name for p in (out / "days").iterdir()) == ["2026-12-27.json", "2026-12-28.json"]
    day = json.loads((out / "days" / "2026-12-27.json").read_text())
    assert day["date"] == "2026-12-27" and [e["symbol"] for e in day["events"]] == ["BTCUSD"]
    assert json.loads((out / "index.json").read_text())["total"] == 4


def test_main_reads_the_events_file(tmp_path):
    events = tmp_path / "events.json"
    events.write_text(json.dumps({"version": 1, "events": EVENTS[:2]}))
    assert alert_pages.main(["--events", str(events), "--out", str(tmp_path / "out")]) == 0
    assert json.loads((tmp_path / "out" / "index.json").read_text())["total"] == 2
