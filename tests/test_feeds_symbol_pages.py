"""Symbol detail data: recent bars per timeframe and alert history, by shard."""

import json

from cloud_signal import pipeline
from cloud_signal.feeds import symbol_pages

HEADER = ("Datetime,Bar End,Closed,Symbol,Name,Close,Cloud Direction,Cloud Count,"
          "TKx Direction,TKx Count,Chikou Direction,Chikou Count")
OLD_HEADER = "Datetime,Bar End,Closed,Symbol,Name,Close,Cloud Direction,Cloud Count"


def _spec(name, prefix, timeframes=("1h", "d")):
    return pipeline._build_spec({
        "name": name, "provider": "yahoo", "asset_list": "a.csv", "data_dir": "d",
        "file_prefix": prefix, "cloud_title": "t", "chikou_title": "t", "timeframes": list(timeframes),
    })


def _write(root, spec, key, text):
    timeframe = next(t for t in spec.timeframes if t.key == key)
    path = root / pipeline.recent_cloud_path(spec, timeframe)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def test_bars_newest_first_per_timeframe_with_every_signal(tmp_path):
    sp = _spec("SP", "SPX")
    _write(tmp_path, sp, "1h", f"""{HEADER}
2026-12-28 14:30:00+00:00,2026-12-28T15:30:00+00:00,True,AAPL,Apple,250.5,1,3,-1,1,1,7
2026-12-28 15:30:00+00:00,2026-12-28T16:30:00+00:00,True,AAPL,Apple,251,1,4,-1,2,-1,-8
2026-12-28 16:30:00+00:00,2026-12-28T17:30:00+00:00,False,AAPL,Apple,252,1,5,-1,3,1,9
""")
    _write(tmp_path, sp, "d", f"""{OLD_HEADER}
2026-12-24,2026-12-24T21:00:00+00:00,True,AAPL,Apple,249,1,12
""")
    shards = symbol_pages.build(tmp_path, [sp], [], )
    aapl = shards["a"]["symbols"]["AAPL"]
    assert [bar["end"] for bar in aapl["bars"]["1H"]] == ["2026-12-28T16:30:00+00:00", "2026-12-28T15:30:00+00:00"]
    assert aapl["bars"]["1H"][0] == {
        "start": "2026-12-28 15:30:00+00:00", "end": "2026-12-28T16:30:00+00:00", "close": 251.0,
        "cloud": [1, 4], "tk": [-1, 2], "chikou": [-1, 8],
    }
    # The scans sign the Chikou count; the file keeps [direction, bars].
    # Older tables without TK and Chikou: those are null.
    assert aapl["bars"]["1D"][0]["tk"] is None and aapl["bars"]["1D"][0]["cloud"] == [1, 12]


def test_first_market_wins_and_alerts_are_attached(tmp_path):
    sp, nasdaq = _spec("SP", "SPX"), _spec("Nas", "NDX")
    _write(tmp_path, sp, "1h", f"{HEADER}\n2026-12-28 15:30:00+00:00,2026-12-28T16:30:00+00:00,True,MSFT,Microsoft,400,1,1,1,1,1,1\n")
    _write(tmp_path, nasdaq, "1h", f"{HEADER}\n2026-12-28 15:30:00+00:00,2026-12-28T16:30:00+00:00,True,MSFT,Microsoft,999,1,1,1,1,1,1\n")
    events = [
        {"symbol": "MSFT", "signal": "tk_cross_bullish", "timeframe": "1D", "bar_end": "2026-12-20T21:00:00+00:00", "close": 390, "id": "x"},
        {"symbol": "MSFT", "signal": "cloud_first_close_above", "timeframe": "1H", "bar_end": "2026-12-28T16:30:00+00:00", "close": 400, "id": "y"},
        {"symbol": "ZZZ", "signal": "tk_cross_bullish", "timeframe": "1D", "bar_end": "2026-12-20T21:00:00+00:00", "close": 1, "id": "z"},
    ]
    shards = symbol_pages.build(tmp_path, [sp, nasdaq], events)
    msft = shards["m"]["symbols"]["MSFT"]
    assert msft["bars"]["1H"][0]["close"] == 400.0
    assert [a["signal"] for a in msft["alerts"]] == ["cloud_first_close_above", "tk_cross_bullish"]
    assert msft["alerts"][0] == {"signal": "cloud_first_close_above", "timeframe": "1H",
                                 "bar_end": "2026-12-28T16:30:00+00:00", "close": 400}
    # A symbol with alerts but no bars still has a page.
    assert shards["z"]["symbols"]["ZZZ"]["bars"] == {}


def test_shards():
    assert symbol_pages.shard("AAPL") == "a"
    assert symbol_pages.shard("^GSPC") == "g"
    assert symbol_pages.shard("6E=F") == "6"
    assert symbol_pages.shard("SPX500_USD") == "s"
    assert symbol_pages.shard("___") == "0"


def test_main_writes_one_file_per_shard_and_refuses_nothing(tmp_path):
    config = tmp_path / "markets.toml"
    config.write_text('[[market]]\nname = "SP"\nprovider = "yahoo"\nasset_list = "a.csv"\ndata_dir = "d"\n'
                      'file_prefix = "SPX"\ncloud_title = "t"\nchikou_title = "t"\ntimeframes = ["1h"]\n')
    public = tmp_path / "public"
    assert symbol_pages.main(["--tables", str(public), "--out", str(tmp_path / "out"),
                              "--events", str(tmp_path / "none.json"), "--config", str(config)]) == 1
    _write(public, _spec("SP", "SPX", ("1h",)), "1h",
           f"{HEADER}\n2026-12-28 15:30:00+00:00,2026-12-28T16:30:00+00:00,True,AAPL,Apple,1,1,1,1,1,1,1\n")
    (tmp_path / "out").mkdir()
    (tmp_path / "out" / "old.json").write_text("{}")
    assert symbol_pages.main(["--tables", str(public), "--out", str(tmp_path / "out"),
                              "--events", str(tmp_path / "none.json"), "--config", str(config)]) == 0
    assert sorted(p.name for p in (tmp_path / "out").iterdir()) == ["a.json"]
    assert "AAPL" in json.loads((tmp_path / "out" / "a.json").read_text())["symbols"]
