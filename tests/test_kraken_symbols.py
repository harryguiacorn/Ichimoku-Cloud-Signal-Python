import logging

import pandas as pd
import pytest

from cloud_signal import providers
from cloud_signal.mvc.controllers import GetSymbolKraken as kraken_symbols
from cloud_signal.mvc.core.kraken.DataKrakenAPI import (
    KrakenAPIError,
    candles_from_response,
)


def coin(id_, symbol, price, name=None):
    return {"id": id_, "symbol": symbol, "name": name or symbol.upper(), "current_price": price}


# ------------------------------------------------------------ error logging


def test_kraken_error_names_the_pair_and_kraken_reason():
    with pytest.raises(KrakenAPIError, match="BCHN/USD: EQuery:Unknown asset pair"):
        candles_from_response({"error": ["EQuery:Unknown asset pair"]}, "BCHN/USD")


def test_candles_are_found_under_kraken_own_pair_name():
    rows = [[1, "1", "1", "1", "1", "1", "1", 1]]
    body = {"error": [], "result": {"XXBTZUSD": rows, "last": 1}}

    assert candles_from_response(body, "BTC/USD") == rows


def test_provider_logs_kraken_reason_without_traceback(monkeypatch, caplog, tmp_path):
    class FailingController:
        def __init__(self, model, view):
            pass

        def run(self):
            raise KrakenAPIError("Kraken rejected LEO/USD: EQuery:Unknown asset pair")

    monkeypatch.setattr(providers, "KrakenController", FailingController)

    with caplog.at_level(logging.ERROR):
        frames = providers.fetch_kraken(["LEO/USD"], "1440", 720, str(tmp_path))

    assert frames == {}
    [record] = caplog.records
    assert "Unknown asset pair" in record.getMessage()
    assert record.exc_info is None


# ---------------------------------------------------------- symbol refresh


def test_top_coins_skip_stablecoins_and_tracker_tokens(monkeypatch):
    markets = {
        None: [
            coin("bitcoin", "btc", 100.0),
            coin("tether", "usdt", 1.0),
            coin("wrapped-bitcoin", "wbtc", 100.0),
            coin("the-open-network", "gram", 2.0),
            coin("ethereum", "eth", 10.0),
        ],
        "stablecoins": [coin("tether", "usdt", 1.0)],
        "wrapped-tokens": [coin("wrapped-bitcoin", "wbtc", 100.0)],
    }
    monkeypatch.setattr(kraken_symbols.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(
        kraken_symbols, "coingecko_markets", lambda category=None: markets.get(category, [])
    )

    coins = kraken_symbols.top_coins(2)

    assert [c["ticker"] for c in coins] == ["BTC", "TON"]


def test_kraken_pairs_use_our_names_for_xbt_and_xdg(monkeypatch):
    body = {
        "error": [],
        "result": {
            "XXBTZUSD": {"wsname": "XBT/USD"},
            "XDGUSD": {"wsname": "XDG/USD"},
            "XETHZEUR": {"wsname": "ETH/EUR"},
            "OLDUSD": {"wsname": "OLD/USD", "status": "delisted"},
        },
    }
    monkeypatch.setattr(kraken_symbols, "_get_json", lambda url, params=None: body)

    assert kraken_symbols.kraken_usd_pairs() == {"BTC": "XXBTZUSD", "DOGE": "XDGUSD"}


def test_coins_not_on_kraken_or_at_another_price_are_removed():
    coins = [
        dict(coin("bitcoin", "btc", 100.0, "Bitcoin"), ticker="BTC"),
        dict(coin("leo-token", "leo", 9.0, "LEO Token"), ticker="LEO"),
        dict(coin("memecore", "m", 2.0, "MemeCore"), ticker="M"),
    ]
    pairs = {"BTC": "XXBTZUSD", "M": "MUSD"}
    prices = {"XXBTZUSD": 101.0, "MUSD": 0.01}

    table, removed = kraken_symbols.select_symbols(coins, pairs, prices)

    assert table.to_dict("records") == [{"symbol": "BTC/USD", "name": "Bitcoin"}]
    assert [note.split(" ")[0] for note in removed] == ["LEO", "M"]


def test_refresh_keeps_the_old_list_when_too_few_coins_are_left(monkeypatch, tmp_path):
    asset_list = tmp_path / "Kraken.csv"
    asset_list.write_text("symbol,name\nBTC/USD,Bitcoin\n")
    monkeypatch.setattr(
        kraken_symbols,
        "top_coins",
        lambda count: [dict(coin("bitcoin", "btc", 100.0), ticker="BTC")],
    )
    monkeypatch.setattr(kraken_symbols, "kraken_usd_pairs", lambda: {})

    with pytest.raises(RuntimeError, match="keeping"):
        kraken_symbols.refresh(str(asset_list))

    assert asset_list.read_text() == "symbol,name\nBTC/USD,Bitcoin\n"


def test_refresh_writes_symbols_in_market_cap_order(monkeypatch, tmp_path):
    asset_list = tmp_path / "Kraken.csv"
    coins = [
        dict(coin(f"c{i}", f"c{i}", 1.0 + i, f"Coin {i}"), ticker=f"C{i}")
        for i in range(kraken_symbols.MIN_SYMBOLS)
    ]
    monkeypatch.setattr(kraken_symbols, "top_coins", lambda count: coins)
    monkeypatch.setattr(
        kraken_symbols, "kraken_usd_pairs", lambda: {c["ticker"]: c["ticker"] + "USD" for c in coins}
    )
    monkeypatch.setattr(
        kraken_symbols,
        "kraken_prices",
        lambda pairs: {c["ticker"] + "USD": c["current_price"] for c in coins},
    )

    kraken_symbols.refresh(str(asset_list))

    written = pd.read_csv(asset_list)
    assert list(written["symbol"]) == [f"C{i}/USD" for i in range(len(coins))]


def test_kept_coins_are_added_once_and_only_when_kraken_trades_them(monkeypatch, caplog):
    monkeypatch.setattr(
        kraken_symbols, "KEPT_COINS", {"BTC": "Bitcoin", "POL": "Polygon", "MATIC": "Old"}
    )
    table = pd.DataFrame([{"symbol": "BTC/USD", "name": "Bitcoin"}])

    with caplog.at_level(logging.WARNING):
        kept = kraken_symbols.add_kept_coins(table, {"BTC": "XXBTZUSD", "POL": "POLUSD"})

    assert list(kept["symbol"]) == ["BTC/USD", "POL/USD"]
    [record] = caplog.records
    assert "MATIC" in record.getMessage()


def test_refresh_writes_kept_coins_after_the_top_coins(monkeypatch, tmp_path):
    asset_list = tmp_path / "Kraken.csv"
    tickers = [f"C{i}" for i in range(kraken_symbols.MIN_SYMBOLS)]
    coins = [dict(coin(t.lower(), t, 1.0), ticker=t) for t in tickers]
    pairs = {t: t + "USD" for t in [*tickers, "POL"]}
    monkeypatch.setattr(kraken_symbols, "KEPT_COINS", {"C0": "Coin", "POL": "Polygon"})
    monkeypatch.setattr(kraken_symbols, "top_coins", lambda count: coins)
    monkeypatch.setattr(kraken_symbols, "kraken_usd_pairs", lambda: pairs)
    monkeypatch.setattr(kraken_symbols, "kraken_prices", lambda names: dict.fromkeys(names, 1.0))

    kraken_symbols.refresh(str(asset_list))

    written = list(pd.read_csv(asset_list)["symbol"])
    assert written == [f"{t}/USD" for t in [*tickers, "POL"]]


def test_kept_coins_do_not_replace_the_too_few_coins_check(monkeypatch, tmp_path):
    monkeypatch.setattr(kraken_symbols, "top_coins", lambda count: [])
    monkeypatch.setattr(
        kraken_symbols, "kraken_usd_pairs", lambda: {t: t for t in kraken_symbols.KEPT_COINS}
    )

    with pytest.raises(RuntimeError, match="keeping"):
        kraken_symbols.refresh(str(tmp_path / "Kraken.csv"))


def test_kraken_market_refreshes_its_symbols():
    from cloud_signal.pipeline import get_market

    assert get_market("Kraken").symbols == "GetSymbolKraken"
