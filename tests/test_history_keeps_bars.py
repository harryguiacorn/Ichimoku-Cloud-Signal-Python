"""The history download keeps earlier bars that the provider left out."""

import os
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pandas as pd
import pytest

from cloud_signal import history, pipeline

SCRIPT = Path(__file__).parents[1] / ".github/scripts/download_history_files.sh"
HOUR = pd.Timedelta(hours=1)


def _table(hours, close=100.0, adjusted=None, symbol="X", closed=True):
    starts = pd.date_range("2026-07-01", periods=24, freq="h", tz="UTC")[list(hours)]
    return pd.DataFrame({
        "Symbol": symbol, "Datetime": starts, "Open": close, "High": close,
        "Low": close, "Close": close, "Adj Close": adjusted or close,
        "Volume": 10.0, "Bar End": starts + HOUR, "Closed": closed,
    })


def _keep(new, earlier, symbols=("X", "Y")):
    return history.keep_earlier(new, earlier, symbols)


def test_bars_left_out_this_time_stay_and_new_bars_win():
    new = _table([*range(5, 10), *range(15, 20)], close=100.0)
    earlier = _table(range(18), close=100.0)
    earlier.loc[7, "Close"] = 101.0
    kept = _keep(new, earlier)
    # Older, in the hole and newer bars; oldest first, without duplicates.
    assert kept["Datetime"].tolist() == _table(range(20))["Datetime"].tolist()
    assert (kept["Close"] == 100.0).all()


def test_nothing_changes_when_every_bar_arrived():
    pd.testing.assert_frame_equal(_keep(_table(range(10)), _table(range(8))), _table(range(10)))


def test_earlier_bars_follow_a_split_and_a_dividend():
    new = _table(range(5, 15), close=50.0, adjusted=45.0)
    kept = _keep(new, _table(range(12), close=100.0, adjusted=100.0))
    assert len(kept) == 15
    for column, value in {"Open": 50, "High": 50, "Low": 50, "Close": 50, "Adj Close": 45}.items():
        assert kept[column].tolist() == pytest.approx([value] * 15)
    assert kept["Volume"].tolist() == [20.0] * 5 + [10.0] * 10


@pytest.mark.parametrize(
    "new_hours, change",
    [(range(5, 15), 0.02), (range(9, 20), 0.0)],
    ids=["no steady ratio", "too few common bars"],
)
def test_prices_that_do_not_match_are_never_mixed(caplog, new_hours, change):
    new = _table(new_hours)
    new["Close"] *= [1 + change * i for i in range(len(new))]
    kept = _keep(new, _table(range(12)))
    pd.testing.assert_frame_equal(kept, new)
    assert "earlier bars not kept" in caplog.text


def test_a_symbol_that_sent_nothing_stays_and_a_removed_one_goes():
    earlier = pd.concat([_table(range(8), symbol=s) for s in ("X", "Y", "GONE")], ignore_index=True)
    kept = _keep(_table(range(10)), earlier)
    assert kept.groupby("Symbol").size().to_dict() == {"X": 10, "Y": 8}


def test_forming_and_overlapping_bars_are_not_kept():
    forming = _table([12], closed=False)
    shifted = _table([3])  # Yahoo sometimes moves a bar by half an hour
    shifted[["Datetime", "Bar End"]] += HOUR / 2
    earlier = pd.concat([_table(range(10)), shifted, forming], ignore_index=True)
    assert len(_keep(_table(range(10)), earlier)) == 10


@pytest.fixture
def market(tmp_path, monkeypatch):
    assets = tmp_path / "assets.csv"
    assets.write_text("symbol,name\nX,x\n")
    spec = pipeline._build_spec({
        "name": "T", "provider": "yahoo", "asset_list": str(assets),
        "data_dir": "data/x", "file_prefix": "T", "cloud_title": "t",
        "chikou_title": "t", "timeframes": ["1h", "d"],
    })
    monkeypatch.setattr(pipeline, "get_market", lambda name: spec)
    days = pd.date_range("2026-07-01", periods=20, freq="D", tz="UTC")
    bars = pd.DataFrame(
        {name: 100.0 for name in ("Open", "High", "Low", "Close", "Adj Close", "Volume")}, index=days
    )
    answer = {"X": bars}
    monkeypatch.setattr(history, "download_yahoo", lambda *a: dict(answer))
    return answer


def test_download_adds_the_earlier_file(market, tmp_path):
    first, second = tmp_path / "first", tmp_path / "second"
    # No earlier file yet: the same as without --previous.
    assert history.download(["T"], ["d"], first, tmp_path / "none") == []
    market["X"] = market["X"].iloc[8:]
    assert history.download(["T"], ["d"], second, first) == []
    before, after = (pd.read_parquet(folder / "1d/T.parquet") for folder in (first, second))
    pd.testing.assert_frame_equal(before, after)


def test_an_unreadable_earlier_file_stops_the_download(market, tmp_path):
    (tmp_path / "old/1d").mkdir(parents=True)
    (tmp_path / "old/1d/T.parquet").write_bytes(b"broken")
    with pytest.raises(Exception, match="(?i)parquet"):
        history.download(["T"], ["d"], tmp_path / "out", tmp_path / "old")


def test_list_files_names_what_is_written(market, capsys):
    assert history.cli(["--markets", "T", "--timeframes", "1h", "d", "--list-files"]) == 0
    assert capsys.readouterr().out.split() == ["1h/T.parquet", "1d/T.parquet"]


@pytest.mark.parametrize("status, fails", [(200, False), (404, False), (403, True)])
def test_only_a_missing_earlier_file_is_fine(tmp_path, status, fails):
    class Bucket(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(status)
            self.send_header("Content-Length", "4")
            self.end_headers()
            self.wfile.write(b"bars")

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Bucket)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        done = subprocess.run(
            ["bash", str(SCRIPT), "1h/T.parquet"], capture_output=True, text=True, timeout=60,
            env={**os.environ, "R2_ENDPOINT": f"http://127.0.0.1:{server.server_port}",
                 "R2_ACCOUNT_ID": "a", "R2_ACCESS_KEY_ID": "k", "R2_SECRET_ACCESS_KEY": "s",
                 "R2_BUCKET": "b", "R2_PREFIX": "history/", "PREVIOUS": str(tmp_path)},
        )
    finally:
        server.shutdown()
        server.server_close()
    assert (done.returncode != 0) == fails, done.stderr
    assert [p.name for p in tmp_path.rglob("*.parquet")] == (["T.parquet"] if status == 200 else [])
