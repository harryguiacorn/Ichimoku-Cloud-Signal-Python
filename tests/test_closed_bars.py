"""Signals are read from closed bars only: the bar still forming is set aside."""

import pandas as pd
import pytest

from cloud_signal import pipeline, shared_bars


def _spec(name="US", provider="yahoo", timezone="America/New_York", ends=("16:00",),
          timeframes=("1h", "d", "w", "m")):
    raw = {
        "name": name, "provider": provider, "asset_list": "assets.csv",
        "data_dir": "data/x", "file_prefix": name, "cloud_title": "t",
        "chikou_title": "t", "timeframes": list(timeframes),
    }
    if timezone:
        raw.update(session_timezone=timezone, session_ends=list(ends))
    return pipeline._build_spec(raw)


US = _spec()
FX = _spec("FX", provider="oanda", timezone=None, timeframes=("1h", "4h", "d", "w", "m"))
CRYPTO = _spec("Crypto", provider="kraken", timezone=None)


def _timeframe(spec, key):
    return next(t for t in spec.timeframes if t.key == key)


def _utc(text):
    stamp = pd.Timestamp(text)
    return stamp.tz_localize("UTC") if stamp.tzinfo is None else stamp.tz_convert("UTC")


def _indexed(times):
    """Bars indexed by their start, as Yahoo and Oanda return them."""
    index = pd.DatetimeIndex(pd.to_datetime(times), name="Date")
    return pd.DataFrame({"Close": range(len(times))}, index=index, dtype=float)


def _kept(spec, key, frame, now):
    return pipeline.drop_forming_bar(frame, _timeframe(spec, key), spec, _utc(now))


@pytest.mark.parametrize(
    ("spec", "key", "times", "forming_until"),
    [
        # US 1H: the 15:30 New York bar ends at the 16:00 close.
        (US, "1h", ["2026-12-21 19:30+00:00", "2026-12-21 20:30+00:00"], "2026-12-21 21:00"),
        # Yahoo dates daily bars by the trading day, without a time zone; the
        # close waits ten minutes for the closing auction.
        (US, "d", ["2026-12-18", "2026-12-21"], "2026-12-21 21:10"),
        # A week starting Monday ends on Friday's close.
        (US, "w", ["2026-12-14", "2026-12-21"], "2026-12-25 21:10"),
        # Oanda's day starts at 17:00 New York the evening before.
        (FX, "d", ["2026-12-21 22:00+00:00", "2026-12-22 22:00+00:00"], "2026-12-23 22:10"),
        (FX, "4h", ["2026-12-22 18:00+00:00", "2026-12-22 22:00+00:00"], "2026-12-23 02:00"),
        # Kraken: UTC days and hours.
        (CRYPTO, "d", ["2026-12-22", "2026-12-23"], "2026-12-24 00:10"),
        # Its longest bar is 15 days, not a month: neither held back until the
        # month ends nor closed early because one did.
        (CRYPTO, "m", ["2026-11-18", "2026-12-03"], "2026-12-18 00:10"),
        (CRYPTO, "m", ["2026-12-03", "2026-12-18"], "2027-01-02 00:10"),
        (CRYPTO, "1h", ["2026-12-24 09:00", "2026-12-24 10:00"], "2026-12-24 11:00"),
    ],
)
def test_the_last_bar_is_set_aside_until_it_closes(spec, key, times, forming_until):
    frame = _indexed(times)
    before = _utc(forming_until) - pd.Timedelta(seconds=1)

    assert list(_kept(spec, key, frame, before).index) == list(frame.index[:-1])
    assert _kept(spec, key, frame, forming_until).equals(frame)


def test_bars_in_a_date_column_lose_only_the_forming_row():
    # Kraken's intraday frames carry naive UTC times in a column.
    frame = pd.DataFrame({
        "Datetime": pd.to_datetime(["2026-12-24 08:00", "2026-12-24 09:00", "2026-12-24 10:00"]),
        "Close": [1.0, 2.0, 3.0],
    })

    kept = _kept(CRYPTO, "1h", frame, "2026-12-24 10:30")

    assert kept["Close"].tolist() == [1.0, 2.0]


def test_a_frame_with_only_a_forming_bar_has_no_closed_bars():
    frame = _indexed(["2026-12-24 10:00"])

    assert _kept(CRYPTO, "1h", frame, "2026-12-24 10:30").empty


def test_frames_without_times_are_left_alone():
    frame = pd.DataFrame({"Close": [1.0, 2.0]})

    assert _kept(CRYPTO, "1h", frame, "2026-12-24 10:30").equals(frame)


def test_the_scan_reads_closed_bars_but_publishes_every_bar(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv(shared_bars.DIRECTORY_VARIABLE, str(tmp_path / "shared"))
    spec = CRYPTO
    now = pd.Timestamp.now(tz="UTC").floor("h")
    starts = pd.date_range(end=now.tz_localize(None), periods=3, freq="h", name="Datetime")
    frames = {
        "AAA": pd.DataFrame({"Close": [1.0, 2.0, 3.0]}, index=starts),
        "NEW": pd.DataFrame({"Close": [1.0]}, index=starts[-1:]),  # nothing closed yet
    }
    read, published = {}, {}
    monkeypatch.setattr(pipeline, "read_symbols", lambda path: list(frames))
    monkeypatch.setitem(pipeline.FETCHERS, "kraken", lambda *args: frames)
    monkeypatch.setattr(pipeline, "split_stale", lambda frames, tf: (frames, [], []))

    def ichimoku(spec, tf, symbol, data):
        read[symbol] = data["Close"].tolist()
        return data

    def publish(spec, tf, symbols, frames, *args):
        published.update({s: f["Close"].tolist() for s, f in frames.items()})

    monkeypatch.setattr(pipeline, "_provider_ichimoku", ichimoku)
    monkeypatch.setattr(pipeline, "_publish_bars", publish)
    monkeypatch.setattr(pipeline, "prepare_signal_frame", lambda frame: (frame, "fp"))
    monkeypatch.setattr(pipeline, "SIGNAL_PROCESSORS", ())
    monkeypatch.setattr(pipeline, "_aggregate", lambda *args: None)
    monkeypatch.setattr(pipeline, "store_tables", lambda *args: None)
    monkeypatch.setattr(pipeline, "flush_latest_signal_store", lambda: None)
    monkeypatch.setattr(pipeline, "write_recent_cloud", lambda *args: None)
    timeframe = _timeframe(CRYPTO, "1h")

    result = pipeline.run_timeframe(spec, timeframe)

    assert read == {"AAA": [1.0, 2.0]}
    assert published == {"AAA": [1.0, 2.0, 3.0], "NEW": [1.0]}
    assert result.processed == 1
    assert result.missing == ["NEW"]


def test_kraken_15_day_bars_are_not_labelled_monthly():
    assert _timeframe(CRYPTO, "m").label == "15D"
    assert _timeframe(CRYPTO, "m").suffix == "M"  # file names stay the same
    assert _timeframe(FX, "m").label == _timeframe(US, "m").label == "1M"


def test_tables_stored_under_an_old_label_are_scanned_again(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("CLOUD_SIGNAL_CACHE_DIR", str(tmp_path / "cache"))
    monthly = _timeframe(CRYPTO, "m")

    def store(label):
        for path in pipeline.table_paths(CRYPTO, monthly):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(f"Symbol,{label} Direction,{label} Count\nAAA,1,2\n")

    store("1M Cloud")
    assert not pipeline.restore_tables(CRYPTO, monthly)
    store("15D Cloud")
    assert pipeline.restore_tables(CRYPTO, monthly)
