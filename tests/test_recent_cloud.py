"""Recent intraday Cloud tables: bar ends, closed bars and session config."""

import numpy as np
import pandas as pd
import pytest

from cloud_signal import pipeline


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
    assert pipeline.bar_end(_utc(start), HOUR, spec) == _utc(end)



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


def test_scan_writes_recent_signal_tables_for_every_timeframe(tmp_path, monkeypatch):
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
    assert list(hourly.columns) == pipeline.RECENT_COLUMNS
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
    # Bars from 2026 ended long before this scan fetched them.
    assert hourly["Closed"].all()
    assert (
        pd.to_datetime(hourly["Bar End"]) - pd.to_datetime(hourly["Datetime"], utc=True)
        == pd.Timedelta(hours=1)
    ).all()
    # TK Cross and Chikou ride along, matching their latest-row tables.
    assert set(up["TKx Direction"]) == {1}
    assert set(hourly[hourly["Symbol"] == "DOWNUSD"]["Chikou Direction"]) == {-1}
    tkx = pd.read_csv(tmp_path / "output/tkx/TestMarket-tkx-1H.csv").set_index("Symbol")
    assert up.iloc[-1]["TKx Count"] == tkx.loc["UPUSD", "1H TKx Count"]

    # Daily bars too, each ending a day after it starts (Kraken: UTC days).
    daily = pd.read_csv(tmp_path / "output/cloud/TestMarket-cloud-D-recent.csv")
    assert list(daily.columns) == pipeline.RECENT_COLUMNS
    assert len(daily) == 2 * pipeline.RECENT_BARS
    assert daily["Closed"].all()
    assert (
        pd.to_datetime(daily["Bar End"]) - pd.to_datetime(daily["Datetime"], utc=True)
        == pd.Timedelta(days=1)
    ).all()


def test_forming_bar_is_not_closed(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "assets.csv").write_text("symbol,name\nAAPL,Apple\n", encoding="utf-8")
    spec = _spec("US", timezone="America/New_York", ends=["16:00"])
    signals = pd.DataFrame(
        {
            "Datetime": pd.to_datetime(["2026-12-21 19:30", "2026-12-21 20:30"], utc=True),
            "Close": [1.0, 2.0],
            "Cloud Signal": [1, 1],
            "Cloud Signal Count": [1, 2],
        }
    )
    # Fetched at 20:45 UTC: the 19:30 bar ended at 20:30, the 20:30 bar runs to
    # the 16:00 New York close (21:00 UTC).
    path = pipeline.write_recent_cloud(
        spec, _hourly(spec), {"AAPL": signals}, pd.Timestamp("2026-12-21 20:45", tz="UTC")
    )
    table = pd.read_csv(path)
    assert table["Closed"].tolist() == [True, False]
    assert table["Bar End"].tolist() == ["2026-12-21T20:30:00+00:00", "2026-12-21T21:00:00+00:00"]
    assert table["Name"].tolist() == ["Apple", "Apple"]


def test_daily_rows_end_at_the_session_close(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "assets.csv").write_text("symbol,name\nAAPL,Apple\n", encoding="utf-8")
    spec = _spec("US", timezone="America/New_York", ends=["16:00"], timeframes=("1h", "d"))
    daily = next(t for t in spec.timeframes if t.key == "d")
    signals = pd.DataFrame(
        {
            "Date": pd.to_datetime(["2026-12-18", "2026-12-21"]),
            "Close": [1.0, 2.0],
            "Cloud Signal": [-1, 1],
            "Cloud Signal Count": [3, 1],
        }
    )
    # Fetched at 21:05 UTC: the 21 December bar ended at the 16:00 New York
    # close (21:00 UTC) but its closing auction is not final until 21:10.
    path = pipeline.write_recent_cloud(
        spec, daily, {"AAPL": signals}, pd.Timestamp("2026-12-21 21:05", tz="UTC")
    )
    table = pd.read_csv(path)
    assert path.name == "US-cloud-D-recent.csv"
    assert table["Bar End"].tolist() == ["2026-12-18T21:00:00+00:00", "2026-12-21T21:00:00+00:00"]
    assert table["Closed"].tolist() == [True, False]
    # Signals the frame lacks are left blank.
    assert table[["TKx Direction", "Chikou Count"]].isna().all().all()
