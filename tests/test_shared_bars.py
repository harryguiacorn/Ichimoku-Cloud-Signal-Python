"""Bars published for the other repositories, and the unadjusted Yahoo cache."""

import http.server
import json
import os
import shutil
import subprocess
import threading
from pathlib import Path

import pandas as pd
import pytest

from cloud_signal import pipeline, shared_bars
from cloud_signal.cache import get_latest_dataframe, save_latest_dataframe
from cloud_signal.mvc.core import DataPandasMVC
from cloud_signal.mvc.core.DataPandasMVC import RAW_CACHE_VERSION, Model, adjust_for_dividends

SCRIPT = Path(__file__).parents[1] / ".github/scripts/upload_shared_bars.sh"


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
HK = _spec("HK", timezone="Asia/Hong_Kong", ends=("12:00", "16:00"))
FX = _spec("FX", provider="oanda", timezone=None)
CRYPTO = _spec("Crypto", provider="kraken", timezone=None)


def _timeframe(spec, key):
    return next(t for t in spec.timeframes if t.key == key)


def _utc(text):
    return pd.Timestamp(text, tz="UTC")


def _bars(times, close=100.0, adj=None):
    frame = pd.DataFrame(
        {"Open": close, "High": close + 2, "Low": close - 2, "Close": close, "Volume": 10},
        index=pd.DatetimeIndex(pd.to_datetime(times), name="Date"),
    )
    if adj is not None:
        frame["Adj Close"] = adj
    return frame


# --------------------------------------------------------------- closed bars


@pytest.mark.parametrize(
    ("spec", "key", "start", "end", "closed_from"),
    [
        (US, "1h", "2026-12-21 20:30", "2026-12-21 21:00", "2026-12-21 21:00"),
        # Daily: the close plus ten minutes for the auction, winter and summer.
        (US, "d", "2026-12-21", "2026-12-21 21:00", "2026-12-21 21:10"),
        (US, "d", "2026-07-14", "2026-07-14 20:00", "2026-07-14 20:10"),
        # Hong Kong's day ends at 16:00, not at the lunch break.
        (HK, "d", "2026-12-21", "2026-12-21 08:00", "2026-12-21 08:10"),
        # A week starting Monday ends on Friday; a month on its last weekday.
        (US, "w", "2026-12-14", "2026-12-18 21:00", "2026-12-18 21:10"),
        (US, "m", "2026-10-01", "2026-10-30 20:00", "2026-10-30 20:10"),
        # No session. Oanda's December starts on 30 November, 22:00 UTC.
        (FX, "d", "2026-12-21 22:00", "2026-12-22 22:00", "2026-12-22 22:10"),
        (FX, "m", "2026-11-30 22:00", "2027-01-01 00:00", "2027-01-01 00:10"),
    ],
)
def test_bar_end_and_closed(spec, key, start, end, closed_from):
    timeframe = _timeframe(spec, key)

    def row(fetched_at):
        return shared_bars.shared_frame("X", _bars([start]), spec, timeframe, fetched_at).iloc[0]

    assert row(_utc(closed_from))["Bar End"] == _utc(end)
    assert row(_utc(closed_from))["Closed"]
    assert not row(_utc(closed_from) - pd.Timedelta(seconds=1))["Closed"]


# --------------------------------------------------------------------- files


def _write(spec, key, frames, tmp_path, monkeypatch, coverage=1.0, **names):
    monkeypatch.setenv(shared_bars.DIRECTORY_VARIABLE, str(tmp_path / "shared"))
    return shared_bars.write_shared_bars(
        spec, _timeframe(spec, key), frames,
        dict.fromkeys(frames, _utc("2026-12-22 21:30")), names=names, coverage=coverage,
    )


def test_file_layout_columns_and_symbols(tmp_path, monkeypatch):
    kraken = pd.DataFrame({  # Kraken's prices are text
        "Datetime": pd.to_datetime(["2026-12-22 20:00", "2026-12-22 21:00"]),
        "Open": ["1", "2"], "High": ["1", "2"], "Low": ["1", "2"], "Close": ["1.5", "2.5"],
        "vwap": ["1", "2"], "Volume": ["7", "8"], "count": [1, 2],
    }).set_index("Datetime")
    path = _write(CRYPTO, "1h", {"BTCUSD": kraken}, tmp_path, monkeypatch, BTCUSD="BTC/USD")
    assert path == tmp_path / "shared/1h/Crypto.parquet"
    table = pd.read_parquet(path)
    assert list(table.columns) == shared_bars.COLUMNS
    assert table["Symbol"].tolist() == ["BTC/USD"] * 2
    assert table["Close"].tolist() == table["Adj Close"].tolist() == [1.5, 2.5]
    assert table["Closed"].tolist() == [True, False]
    assert str(table["Datetime"].dt.tz) == "UTC"


def test_nothing_is_written_when_off_incomplete_or_kraken_monthly(tmp_path, monkeypatch):
    frames = {"X": _bars(["2026-12-21"])}
    assert _write(US, "d", frames, tmp_path, monkeypatch, coverage=0.5) is None
    assert _write(CRYPTO, "m", frames, tmp_path, monkeypatch) is None
    monkeypatch.delenv(shared_bars.DIRECTORY_VARIABLE)
    assert shared_bars.write_shared_bars(
        US, _timeframe(US, "d"), frames, {}, names={}, coverage=1.0
    ) is None
    assert not (tmp_path / "shared").exists()


def test_manifest_lists_this_runs_files(tmp_path, monkeypatch):
    root = tmp_path / "shared"
    assert shared_bars.build_manifest(root, "us") is None
    _write(US, "d", {"X": _bars(["2026-12-21", "2026-12-22", "2026-12-23"])}, tmp_path, monkeypatch)
    manifest = json.loads(shared_bars.build_manifest(root, "us").read_text())
    entry = manifest["files"]["1d/US.parquet"]
    assert (entry["rows"], entry["symbols"]) == (3, 1)
    assert entry["last_closed_bar"].startswith("2026-12-22")


def test_an_hourly_run_leaves_the_daily_files_listed(tmp_path, monkeypatch):
    root, frames = tmp_path / "shared", {"X": _bars(["2026-12-21", "2026-12-22"])}
    folder = root / "manifest"
    for key in ("1h", "d"):
        _write(US, key, frames, tmp_path, monkeypatch)
    assert shared_bars.cli(["manifest", "--scope", "us"]) == 0
    run, daily = (json.loads((folder / f"{name}.json").read_text()) for name in ("us", "us_daily"))
    assert set(run["files"]) == {"1h/US.parquet", "1d/US.parquet"}
    assert daily["files"] == {"1d/US.parquet": run["files"]["1d/US.parquet"]}
    assert (daily["scope"], daily["published_at"]) == ("us_daily", run["published_at"])

    # On the next runner only the hourly file exists: no daily list is uploaded.
    (root / "1d/US.parquet").unlink()
    (folder / "us_daily.json").unlink()
    assert shared_bars.cli(["manifest", "--scope", "us"]) == 0
    assert [path.name for path in folder.iterdir()] == ["us.json"]


def _futures(symbol, drop=(), half_past=()):
    """Ten weeks of hourly bars, Sunday 18:00 to Friday 17:00 in New York."""
    # The weeks span the end of summer time (1 November).
    hours = pd.date_range("2026-10-04", "2026-12-12", freq="h", tz="America/New_York")
    day, hour = hours.day_of_week, hours.hour
    trades = (hour != 17) & (day != 5) & ~((day == 6) & (hour < 18)) & ~((day == 4) & (hour > 17))
    hours = hours[trades].tz_convert("UTC")
    for start, end in drop:
        hours = hours[(hours < _utc(start)) | (hours >= _utc(end))]
    for text in half_past:
        hours = hours.where(hours != _utc(text), _utc(text) + pd.Timedelta(minutes=30))
    return pd.DataFrame({
        "Symbol": symbol, "Datetime": hours, "Bar End": hours + pd.Timedelta(hours=1),
    })


def test_futures_gaps_lists_missing_hours_not_the_usual_breaks():
    holiday = ("2026-11-26 05:00", "2026-11-27 14:00")
    table = pd.concat([
        # Neither the daily break, weekends, summer time nor two lost hours are gaps.
        _futures("OK=F", drop=[("2026-11-10 08:00", "2026-11-10 10:00")]),
        _futures("ES=F", drop=[holiday], half_past=["2026-11-27 14:00"]),
        _futures("GC=F", drop=[holiday], half_past=["2026-11-27 14:00"]),
        _futures("AAPL", drop=[holiday]),
    ])
    assert shared_bars.futures_gaps(table) == [{
        "from": "2026-11-26T05:00:00+00:00",
        "to": "2026-11-27T14:30:00+00:00",
        "missing_bars": 32,  # 33 hours less the daily break
        "symbols": ["ES=F", "GC=F"],
    }]


def test_manifest_has_gaps_for_hourly_futures_only(tmp_path, monkeypatch):
    root = tmp_path / "shared"
    times = ["2026-12-21 15:00", "2026-12-21 16:00"]
    futures = _spec("Futures", timezone=None)
    _write(futures, "1h", {"ES=F": _bars(times)}, tmp_path, monkeypatch)
    _write(futures, "d", {"ES=F": _bars(["2026-12-21"])}, tmp_path, monkeypatch)
    _write(US, "1h", {"X": _bars(times)}, tmp_path, monkeypatch)
    files = json.loads(shared_bars.build_manifest(root, "us").read_text())["files"]
    assert {name: entry.get("gaps") for name, entry in files.items()} == {
        "1h/Futures.parquet": [], "1d/Futures.parquet": None, "1h/US.parquet": None,
    }


# -------------------------------------------------------------------- upload


def _run_upload(root, status):
    received = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_PUT(self):
            body = self.rfile.read(int(self.headers["Content-Length"]))
            received.append((self.path, body, self.headers["Authorization"]))
            self.send_response(status)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    output = root.parent / "github_output"
    try:
        result = subprocess.run(
            ["bash", str(SCRIPT)], capture_output=True, text=True, timeout=60,
            env={
                "PATH": os.environ["PATH"], "GITHUB_OUTPUT": str(output),
                shared_bars.DIRECTORY_VARIABLE: str(root),
                "R2_ENDPOINT": f"http://127.0.0.1:{server.server_port}",
                "R2_BUCKET": "market-data", "R2_ACCESS_KEY_ID": "id",
                "R2_SECRET_ACCESS_KEY": "s3cret",
            },
        )
    finally:
        server.shutdown()
        server.server_close()
    return result, received, output


needs_curl = pytest.mark.skipif(
    not (shutil.which("curl") and shutil.which("bash")), reason="needs bash and curl"
)


@needs_curl
def test_upload_sends_the_manifest_last(tmp_path):
    root = tmp_path / "shared"
    for name in ("1h/A.parquet", "1d/A.parquet", "manifest/us.json"):
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(name)
    result, received, output = _run_upload(root, 200)
    assert result.returncode == 0, result.stderr
    assert [path for path, _, _ in received] == [
        "/market-data/1d/A.parquet", "/market-data/1h/A.parquet", "/market-data/manifest/us.json",
    ]
    assert received[0][1] == b"1d/A.parquet"
    assert all(auth.startswith("AWS4-HMAC-SHA256") for _, _, auth in received)
    assert output.read_text() == "uploaded=true\n"


@needs_curl
def test_upload_without_files_does_nothing(tmp_path):
    (tmp_path / "shared").mkdir()
    result, received, output = _run_upload(tmp_path / "shared", 200)
    assert (result.returncode, received, output.exists()) == (0, [], False)


# -------------------------------------------------------------- Yahoo cache


def test_adjusted_prices_follow_the_adjusted_close():
    adjusted = adjust_for_dividends(_bars(["2026-12-21"], close=100.0, adj=50.0))
    assert list(adjusted.columns) == ["Open", "High", "Low", "Close", "Volume"]
    assert adjusted.iloc[0].tolist() == [50.0, 51.0, 49.0, 50.0, 10]


@pytest.mark.parametrize(("interval", "auto_adjust"), [("1d", False), ("1wk", False), ("1h", True)])
def test_yahoo_keeps_unadjusted_bars_and_scans_adjusted_ones(
    tmp_path, monkeypatch, interval, auto_adjust
):
    monkeypatch.setenv("CLOUD_SIGNAL_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.delenv("CLOUD_SIGNAL_RUN_STARTED_AT", raising=False)
    requests = []
    recent = pd.Timestamp.now().normalize() - pd.Timedelta(days=3)

    def fake_download(**kwargs):
        requests.append(kwargs)
        return _bars([recent], close=100.0, adj=None if auto_adjust else 90.0)

    monkeypatch.setattr(DataPandasMVC, "_download_yahoo", fake_download)
    model = Model(str(tmp_path), "", interval, "1y", True)
    for _ in range(2):  # the second run extends the cached bars
        frames = model.getLatestDataFromYahooByYFinance(["X"], "1y", interval)
        assert frames["X"]["Close"].tolist() == [100.0 if auto_adjust else 90.0]
        assert "Adj Close" not in frames["X"]
        assert model.source_bars["X"]["Close"].tolist() == [100.0]
        assert model.fetched_at["X"] is not None
    assert [r["auto_adjust"] for r in requests] == [auto_adjust] * 2
    assert ("period" in requests[0], "start" in requests[1]) == (True, True)


def test_failed_refresh_keeps_the_old_download_time(tmp_path, monkeypatch):
    # A bar that was forming then must not be published as closed now.
    monkeypatch.setenv("CLOUD_SIGNAL_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.delenv("CLOUD_SIGNAL_RUN_STARTED_AT", raising=False)
    recent = pd.Timestamp.now().normalize() - pd.Timedelta(days=3)
    monkeypatch.setattr(DataPandasMVC, "_download_yahoo", lambda **k: _bars([recent], adj=90.0))
    model = Model(str(tmp_path), "", "1d", "1y", True)
    model.getLatestDataFromYahooByYFinance(["X"], "1y", "1d")
    first = model.fetched_at["X"]
    monkeypatch.setattr(DataPandasMVC, "_download_yahoo", lambda **k: pd.DataFrame())
    assert "X" in model.getLatestDataFromYahooByYFinance(["X"], "1y", "1d")
    assert model.fetched_at["X"] == first


def test_first_unadjusted_download_that_fails_uses_the_old_bars(tmp_path, monkeypatch):
    monkeypatch.setenv("CLOUD_SIGNAL_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.delenv("CLOUD_SIGNAL_RUN_STARTED_AT", raising=False)
    recent = pd.Timestamp.now(tz="UTC").normalize() - pd.Timedelta(days=3)
    old_key = Model._adjusted_identity("X", "1d", "1y")
    save_latest_dataframe("raw", old_key, _bars([recent], close=90.0), RAW_CACHE_VERSION)
    model = Model(str(tmp_path), "", "1d", "1y", True)

    monkeypatch.setattr(DataPandasMVC, "_download_yahoo", lambda **k: pd.DataFrame())
    frames = model.getLatestDataFromYahooByYFinance(["X"], "1y", "1d")
    assert frames["X"]["Close"].tolist() == [90.0]
    assert model.source_bars == {}  # adjusted prices are never published

    # Once the unadjusted bars arrive, the old ones are dropped.
    monkeypatch.setattr(
        DataPandasMVC, "_download_yahoo", lambda **k: _bars([recent], close=100.0, adj=91.0)
    )
    assert model.getLatestDataFromYahooByYFinance(["X"], "1y", "1d")["X"]["Close"].tolist() == [91.0]
    assert get_latest_dataframe("raw", old_key, RAW_CACHE_VERSION) is None
