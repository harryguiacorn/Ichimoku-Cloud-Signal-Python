"""Refresh asset_list/Kraken.csv with the top cryptocurrencies Kraken trades.

1. Take the largest coins by market cap from CoinGecko, leaving out
   stablecoins, gold tokens, and wrapped or liquid-staking tokens (they move
   with another asset, so their Ichimoku signals say nothing new).
2. Keep the top ``TOP_COINS`` of those.
3. Remove every coin that Kraken does not trade against USD, or whose Kraken
   price is far from CoinGecko's (the same ticker is a different coin).
4. Add the ``KEPT_COINS`` that are not in the list yet, whatever their size.

The scans run this before the full daily Kraken scan. If a source fails, or
too few coins are left, the existing list is kept.
"""

from __future__ import annotations

import logging
import time
from pathlib import Path

import pandas as pd
import requests

logger = logging.getLogger(__name__)

ASSET_LIST = "asset_list/Kraken.csv"
TOP_COINS = 50
MIN_SYMBOLS = 15  # fewer than this means a source misbehaved: keep the old list
MAX_PRICE_GAP = 0.10  # Kraken and CoinGecko prices must agree within 10%

COINGECKO = "https://api.coingecko.com/api/v3/coins/markets"
KRAKEN_PAIRS = "https://api.kraken.com/0/public/AssetPairs"
KRAKEN_TICKER = "https://api.kraken.com/0/public/Ticker"
HEADERS = {"User-Agent": "CloudSignal/0.1", "Accept": "application/json"}

EXCLUDED_CATEGORIES = (
    "stablecoins",
    "tokenized-gold",
    "wrapped-tokens",
    "liquid-staking-tokens",
)
# Kraken's names for some bases, and our names for them in the asset list.
KRAKEN_BASE_NAMES = {"XBT": "BTC", "XDG": "DOGE"}
# Always listed, even outside the top coins: the backtester reads these pairs
# from the shared price files. Keep in step with its asset_list/Kraken.csv.
KEPT_COINS = {
    "BTC": "Bitcoin",
    "ETH": "Ethereum",
    "XRP": "XRP",
    "SOL": "Solana",
    "TRX": "TRON",
    "DOGE": "Dogecoin",
    "XMR": "Monero",
    "LINK": "Chainlink",
    "ADA": "Cardano",
    "XLM": "Stellar",
    "BCH": "Bitcoin Cash",
    "LTC": "Litecoin",
    "NEAR": "NEAR Protocol",
    "UNI": "Uniswap",
    "AVAX": "Avalanche",
    "TON": "Gram (prev. Toncoin)",
    "SHIB": "Shiba Inu",
    "PEPE": "Pepe",
    "DOT": "Polkadot",
    "DAI": "Dai",
    "ETC": "Ethereum Classic",
    "ICP": "Internet Computer",
    "POL": "POL (ex-MATIC)",
    "KAS": "Kaspa",
    "APT": "Aptos",
    "FET": "Artificial Superintelligence Alliance",
    "STX": "Stacks",
}
# CoinGecko id -> ticker, where CoinGecko's ticker differs from Kraken's.
COINGECKO_TICKERS = {"the-open-network": "TON"}


def _get_json(url: str, params: dict | None = None, attempts: int = 3):
    for attempt in range(1, attempts + 1):
        response = requests.get(url, params=params, headers=HEADERS, timeout=30)
        if response.status_code == 429 and attempt < attempts:
            # CoinGecko's free API allows a few calls a minute.
            time.sleep(20 * attempt)
            continue
        response.raise_for_status()
        return response.json()
    raise RuntimeError(f"{url} kept rate-limiting the request")


def coingecko_markets(category: str | None = None, per_page: int = 250) -> list[dict]:
    params = {
        "vs_currency": "usd",
        "order": "market_cap_desc",
        "per_page": per_page,
        "page": 1,
    }
    if category:
        params["category"] = category
    return _get_json(COINGECKO, params)


def top_coins(count: int = TOP_COINS) -> list[dict]:
    """The ``count`` largest coins, without stablecoins and tracker tokens."""
    excluded = set()
    for category in EXCLUDED_CATEGORIES:
        time.sleep(2)
        excluded.update(coin["id"] for coin in coingecko_markets(category))
    coins = []
    for coin in coingecko_markets():
        if coin["id"] in excluded or not coin.get("current_price"):
            continue
        coin = dict(coin)
        coin["ticker"] = COINGECKO_TICKERS.get(coin["id"], coin["symbol"]).upper()
        coins.append(coin)
        if len(coins) == count:
            break
    return coins


def kraken_usd_pairs() -> dict[str, str]:
    """{ticker: Kraken pair} for every online pair quoted in USD."""
    body = _get_json(KRAKEN_PAIRS)
    if body.get("error"):
        raise RuntimeError(f"Kraken AssetPairs failed: {body['error']}")
    pairs = {}
    for pair, info in body["result"].items():
        wsname = info.get("wsname", "")
        base, _, quote = wsname.partition("/")
        if quote != "USD" or info.get("status", "online") != "online":
            continue
        pairs[KRAKEN_BASE_NAMES.get(base, base)] = pair
    return pairs


def kraken_prices(pairs: list[str]) -> dict[str, float]:
    """Last traded price of each Kraken pair (keyed by Kraken's pair name)."""
    body = _get_json(KRAKEN_TICKER, {"pair": ",".join(pairs)})
    if body.get("error"):
        raise RuntimeError(f"Kraken Ticker failed: {body['error']}")
    return {pair: float(info["c"][0]) for pair, info in body["result"].items()}


def select_symbols(
    coins: list[dict], pairs: dict[str, str], prices: dict[str, float]
) -> tuple[pd.DataFrame, list[str]]:
    """Asset list rows for the coins Kraken trades, and notes on those removed."""
    rows, removed = [], []
    for coin in coins:
        ticker = coin["ticker"]
        pair = pairs.get(ticker)
        if pair is None:
            removed.append(f"{ticker} ({coin['name']}): not traded in USD on Kraken")
            continue
        price = prices.get(pair)
        expected = float(coin["current_price"])
        if not price or abs(price - expected) / expected > MAX_PRICE_GAP:
            removed.append(
                f"{ticker} ({coin['name']}): Kraken price {price} does not match "
                f"{expected}, so it is another coin"
            )
            continue
        rows.append({"symbol": f"{ticker}/USD", "name": coin["name"]})
    return pd.DataFrame(rows, columns=["symbol", "name"]), removed


def add_kept_coins(table: pd.DataFrame, pairs: dict[str, str]) -> pd.DataFrame:
    """``table`` followed by the ``KEPT_COINS`` it lacks and Kraken trades."""
    listed = set(table["symbol"])
    rows = []
    for ticker, name in KEPT_COINS.items():
        if f"{ticker}/USD" in listed:
            continue
        if ticker not in pairs:
            logger.warning(
                "Kraken symbols: %s (%s) should always be listed, but Kraken "
                "does not trade it in USD",
                ticker,
                name,
            )
            continue
        rows.append({"symbol": f"{ticker}/USD", "name": name})
    if not rows:
        return table
    return pd.concat([table, pd.DataFrame(rows)], ignore_index=True)


def refresh(asset_list: str = ASSET_LIST, count: int = TOP_COINS) -> pd.DataFrame:
    coins = top_coins(count)
    pairs = kraken_usd_pairs()
    listed = [pairs[coin["ticker"]] for coin in coins if coin["ticker"] in pairs]
    prices = kraken_prices(listed) if listed else {}
    table, removed = select_symbols(coins, pairs, prices)
    for note in removed:
        logger.info("Kraken symbols: left out %s", note)
    if len(table) < MIN_SYMBOLS:
        raise RuntimeError(
            f"Only {len(table)} of the top {count} coins trade on Kraken; "
            f"keeping {asset_list}"
        )
    found = len(table)
    table = add_kept_coins(table, pairs)
    Path(asset_list).parent.mkdir(parents=True, exist_ok=True)
    table.to_csv(asset_list, index=False)
    logger.info(
        "Kraken symbols: %d of the top %d coins and %d kept coins written to %s",
        found,
        count,
        len(table) - found,
        asset_list,
    )
    return table


def main(fetch_symbols_latest: bool = True):
    if fetch_symbols_latest is False:
        return None
    return refresh()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    print(main().to_string())
