"""Watchlist dashboard data built from the public score tables."""

import json
from datetime import UTC, datetime
from pathlib import Path

from cloud_signal.feeds import dashboard

SUM_HEADER = ("Symbol,Name,Close,1H Cloud Score,1D Cloud Score,1W Cloud Score,1M Cloud Score,Cloud Score Sum,"
              "1H TKx Score,1D TKx Score,1W TKx Score,1M TKx Score,TKx Score Sum,Total Score Sum")
CHIKOU_HEADER = ("Symbol,Name,Close,1H Chikou Direction,1H Chikou Count,1H Chikou State,"
                 "1D Chikou Direction,1D Chikou Count,1D Chikou State,Chikou Score Sum")


def public_checkout(root: Path, markets: list[dict], tables: dict[str, str], updated: dict | None = None) -> Path:
    (root / "scans").mkdir(parents=True)
    (root / "scans" / "markets.json").write_text(json.dumps({"groups": [{"title": "Markets", "items": markets}]}))
    for slug, stamps in (updated or {}).items():
        (root / "scans" / slug).mkdir()
        (root / "scans" / slug / "updated.json").write_text(json.dumps(stamps))
    (root / "output" / "sum").mkdir(parents=True)
    for name, text in tables.items():
        (root / "output" / "sum" / name).write_text(text)
    return root


def test_scores_per_timeframe_with_sums_and_markets(tmp_path):
    root = public_checkout(
        tmp_path,
        [{"slug": "sp500", "name": "S&P 500", "cloud": "SPX500", "chikou": "SPX500"}],
        {
            "SPX500-sum-cloud-tkx-merged.csv": f"{SUM_HEADER}\nAAPL,Apple,190.5,1,-3,12,40,50,-1,2,5,9,15,65\n",
            "SPX500-chikou-merged.csv": f"{CHIKOU_HEADER}\nAAPL,Apple,190.5,1,4,above chikou,-1,-2,below chikou,2\n",
        },
        updated={"sp500": {"cloud": "2026-12-25T02:34:50+00:00"}},
    )
    doc = dashboard.build(root, now=datetime(2026, 12, 25, 3, 0, tzinfo=UTC))

    assert doc["version"] == 1
    assert doc["generated_at"] == "2026-12-25T03:00:00+00:00"
    assert doc["timeframes"] == ["1H", "1D", "1W", "1M"]
    assert doc["markets"] == {"sp500": {"name": "S&P 500", "group": "Markets", "updated": "2026-12-25T02:34:50+00:00"}}
    assert doc["symbols"]["AAPL"] == {
        "name": "Apple",
        "close": 190.5,
        "markets": ["sp500"],
        "cloud": {"1H": 1, "1D": -3, "1W": 12, "1M": 40},
        "tk": {"1H": -1, "1D": 2, "1W": 5, "1M": 9},
        "chikou": {"1H": 4, "1D": -2},
        "sum": {"cloud": 50, "tk": 15, "chikou": 2},
    }


def test_symbol_in_several_markets_is_listed_once_and_first_market_wins(tmp_path):
    root = public_checkout(
        tmp_path,
        [
            {"slug": "sp500", "name": "S&P 500", "cloud": "SPX500", "chikou": "SPX500"},
            {"slug": "xlk", "name": "XLK", "cloud": "SPDR_ETF-XLK", "chikou": "SPDR_ETF-XLK"},
        ],
        {
            "SPX500-sum-cloud-tkx-merged.csv": f"{SUM_HEADER}\nAAPL,Apple,190.5,1,1,1,1,4,1,1,1,1,4,8\n",
            "SPDR_ETF-XLK-sum-cloud-tkx-merged.csv": f"{SUM_HEADER}\nAAPL,Apple,191,9,9,9,9,36,9,9,9,9,36,72\n"
                                                     "MSFT,Microsoft,400,2,2,2,2,8,2,2,2,2,8,16\n",
        },
    )
    doc = dashboard.build(root)

    assert doc["symbols"]["AAPL"]["markets"] == ["sp500", "xlk"]
    assert doc["symbols"]["AAPL"]["cloud"]["1H"] == 1
    assert doc["symbols"]["AAPL"]["close"] == 190.5
    assert doc["symbols"]["MSFT"]["markets"] == ["xlk"]
    # Missing chikou tables leave chikou empty rather than failing.
    assert doc["symbols"]["MSFT"]["chikou"] == {}
    assert list(doc["symbols"]) == ["AAPL", "MSFT"]


def test_extra_timeframes_are_ordered_and_bad_values_skipped(tmp_path):
    header = "Symbol,Name,Close,1H Cloud Score,4H Cloud Score,1D Cloud Score,Cloud Score Sum"
    root = public_checkout(
        tmp_path,
        [{"slug": "oanda", "name": "Oanda", "cloud": "Oanda", "chikou": "Oanda"}],
        {"Oanda-sum-cloud-tkx-merged.csv": f"{header}\nEUR_USD,EUR/USD,1.04,3,,nan,3\n<bad>,X,1,1,1,1,3\n,Blank,1,1,1,1,3\n"},
    )
    doc = dashboard.build(root)

    assert list(doc["symbols"]) == ["EUR_USD"]
    assert doc["symbols"]["EUR_USD"]["cloud"] == {"1H": 3}
    # 4H and 1D had no numbers for the one symbol, so only 1H is listed.
    assert doc["timeframes"] == ["1H"]


def test_kraken_15_day_bars_come_before_monthly_ones(tmp_path):
    root = public_checkout(
        tmp_path,
        [{"slug": "kraken", "name": "Kraken", "cloud": "Kraken", "chikou": "Kraken"},
         {"slug": "oanda", "name": "Oanda", "cloud": "Oanda", "chikou": "Oanda"}],
        {"Kraken-sum-cloud-tkx-merged.csv": "Symbol,Name,Close,1W Cloud Score,15D Cloud Score,Cloud Score Sum\nBTCUSD,Bitcoin,1,-7,-3,-10\n",
         "Oanda-sum-cloud-tkx-merged.csv": "Symbol,Name,Close,1W Cloud Score,1M Cloud Score,Cloud Score Sum\nEUR_USD,EUR/USD,1,2,3,5\n"},
    )
    assert dashboard.build(root)["timeframes"] == ["1W", "15D", "1M"]


def test_main_writes_compact_json_and_refuses_an_empty_dashboard(tmp_path):
    root = public_checkout(
        tmp_path / "public",
        [{"slug": "sp500", "name": "S&P 500", "cloud": "SPX500", "chikou": "SPX500"}],
        {"SPX500-sum-cloud-tkx-merged.csv": f"{SUM_HEADER}\nAAPL,Apple,190.5,1,1,1,1,4,1,1,1,1,4,8\n"},
    )
    out = tmp_path / "build" / "symbols.json"
    assert dashboard.main(["--tables", str(root), "--out", str(out)]) == 0
    assert json.loads(out.read_text())["symbols"]["AAPL"]["sum"]["cloud"] == 4
    assert " " not in out.read_text().split('"generated_at"')[0]

    empty = public_checkout(tmp_path / "empty", [{"slug": "sp500", "name": "S&P 500", "cloud": "SPX500"}], {})
    assert dashboard.main(["--tables", str(empty), "--out", str(tmp_path / "none.json")]) == 1
    assert not (tmp_path / "none.json").exists()


def test_alert_market_names_map_to_site_slugs(tmp_path):
    root = public_checkout(
        tmp_path / "public",
        [
            {"slug": "nasdaq100", "name": "Nasdaq 100", "cloud": "Nasdaq100", "chikou": "Nasdaq100"},
            {"slug": "sectors", "name": "All sectors", "cloud": "SPDR_ETFS", "chikou": "SPDR_ETFs"},
        ],
        {"Nasdaq100-sum-cloud-tkx-merged.csv": f"{SUM_HEADER}\nAAPL,Apple,190.5,1,1,1,1,4,1,1,1,1,4,8\n"},
    )
    config = tmp_path / "markets.toml"
    config.write_text(
        '[[market]]\nname = "Nas100"\nfile_prefix = "Nasdaq100"\n\n'
        '[[market]]\nname = "SPDR_ETFs"\nfile_prefix = "SPDR_ETFS"\n\n'
        '[[market]]\nname = "Unlisted"\nfile_prefix = "Nowhere"\n'
    )
    doc = dashboard.build(root, config=config)
    assert doc["alert_markets"] == {"Nas100": "nasdaq100", "SPDR_ETFs": "sectors"}

    assert dashboard.build(root, config=tmp_path / "missing.toml")["alert_markets"] == {}


def test_each_symbol_gets_its_newest_alert(tmp_path):
    root = public_checkout(
        tmp_path,
        [{"slug": "sp500", "name": "S&P 500", "cloud": "SPX500", "chikou": "SPX500"}],
        {"SPX500-sum-cloud-tkx-merged.csv": f"{SUM_HEADER}\nAAPL,Apple,1,1,1,1,1,4,1,1,1,1,4,8\n"
                                            "MSFT,Microsoft,1,1,1,1,1,4,1,1,1,1,4,8\n"},
    )
    events = [
        {"symbol": "AAPL", "signal": "tk_cross_bullish", "timeframe": "1D", "bar_end": "2026-12-24T21:00:00+00:00"},
        {"symbol": "AAPL", "signal": "cloud_first_close_above", "timeframe": "1H", "bar_end": "2026-12-28T15:30:00+00:00"},
        {"symbol": "GONE", "signal": "tk_cross_bullish", "timeframe": "1D", "bar_end": "2026-12-28T21:00:00+00:00"},
    ]
    doc = dashboard.build(root, events=events)
    assert doc["symbols"]["AAPL"]["last_alert"] == {
        "signal": "cloud_first_close_above", "timeframe": "1H", "bar_end": "2026-12-28T15:30:00+00:00",
    }
    assert "last_alert" not in doc["symbols"]["MSFT"]
    assert "GONE" not in doc["symbols"]
