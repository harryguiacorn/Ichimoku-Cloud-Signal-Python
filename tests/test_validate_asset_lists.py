from pathlib import Path

import pytest
import requests

from cloud_signal.runners.validate_asset_lists import validate_asset_list


def test_russell1000_reader_uses_cached_symbols_on_rate_limit(
    tmp_path: Path, monkeypatch
):
    from cloud_signal.mvc.controllers.GetSymbolRussell1000 import Model

    cache_path = tmp_path / "Russell1000.csv"
    cache_path.write_text("symbol,name\nABC.B,Alpha Inc.\n")
    response = requests.Response()
    response.status_code = 429
    error = requests.HTTPError("rate limited", response=response)

    def rate_limited_get(*args, **kwargs):
        raise error

    monkeypatch.setattr(
        "cloud_signal.mvc.controllers._wikipedia.requests.get",
        rate_limited_get,
    )
    model = Model("https://example.com", str(cache_path), "Company")

    model.readHtml()
    model.cleanData()

    assert model.df[["symbol", "name"]].to_dict("records") == [
        {"symbol": "ABC.B", "name": "Alpha Inc."}
    ]


def test_hsi_reader_uses_cached_symbols_on_rate_limit(
    tmp_path: Path, monkeypatch
):
    from cloud_signal.mvc.controllers.GetSymbolHSI import Model

    cache_path = tmp_path / "HSI.csv"
    cache_path.write_text("symbol,name\n0005.HK,HSBC Holdings plc\n")
    response = requests.Response()
    response.status_code = 429
    error = requests.HTTPError("rate limited", response=response)

    def rate_limited_get(url, headers, timeout):
        assert headers["User-Agent"].startswith("CloudSignal/")
        assert timeout == 10
        raise error

    monkeypatch.setattr(
        "cloud_signal.mvc.controllers._wikipedia.requests.get",
        rate_limited_get,
    )
    model = Model("https://example.com", str(cache_path), "Ticker")

    model.readHtml()
    model.cleanData()

    assert model.df[["symbol", "name"]].to_dict("records") == [
        {"symbol": "0005.HK", "name": "HSBC Holdings plc"}
    ]


def test_russell1000_reader_reports_rate_limit_without_cache(
    tmp_path: Path, monkeypatch
):
    from cloud_signal.mvc.controllers.GetSymbolRussell1000 import Model

    response = requests.Response()
    response.status_code = 429
    error = requests.HTTPError("rate limited", response=response)

    def rate_limited_get(*args, **kwargs):
        raise error

    monkeypatch.setattr(
        "cloud_signal.mvc.controllers._wikipedia.requests.get",
        rate_limited_get,
    )
    model = Model(
        "https://example.com", str(tmp_path / "missing.csv"), "Company"
    )

    with pytest.raises(RuntimeError, match="no cached symbol list"):
        model.readHtml()


def test_validate_asset_list_valid(tmp_path: Path):
    p = tmp_path / "asset_list.csv"
    p.write_text("symbol,name\nABC.L,Alpha\nDEF.L,Delta\n")
    invalids = validate_asset_list(p)
    assert invalids == []


def test_validate_asset_list_invalid_empty(tmp_path: Path):
    p = tmp_path / "asset_list.csv"
    p.write_text("symbol,name\n,NoSymbol\nGHI.L,Gamma\n")
    invalids = validate_asset_list(p)
    assert len(invalids) == 1


def test_validate_asset_list_invalid_nan(tmp_path: Path):
    p = tmp_path / "asset_list.csv"
    p.write_text("symbol,name\nnan.L,\n")
    invalids = validate_asset_list(p)
    assert len(invalids) == 1


def test_read_asset_list_normalizes_symbols_and_skips_invalid(tmp_path: Path):
    from cloud_signal.mvc.core._aggregator import read_asset_list

    asset_file = tmp_path / "asset_list.csv"
    asset_file.write_text(
        "symbol,name\n"
        "AAPL,Apple Inc.\n"
        " MSFT ,Microsoft Corp.\n"
        " /GOOG,Google LLC\n"
        ",Missing\n"
        "nan,Null\n"
        "nan.L,Bad Symbol\n"
    )

    symbols = read_asset_list(asset_file)["symbol"].tolist()

    assert symbols == ["AAPL", "MSFT", "GOOG"]


def test_wiki_symbol_reader_drops_blank_last_row():
    import pandas as pd

    from cloud_signal.mvc.controllers.GetSymbolFTSE250 import Model

    model = Model("https://example.com", "asset_list/FTSE250.csv", "Company")
    model.df_list = pd.DataFrame(
        {
            "Company": ["Alpha", "Beta", ""],
            "Ticker": ["AAPL", "MSFT", ""],
        }
    )

    model.cleanData()

    assert list(model.df["symbol"]) == ["AAPL.L", "MSFT.L"]
    assert list(model.df["name"]) == ["Alpha", "Beta"]


def test_dow_jones_reader_does_not_depend_on_wikipedia_table_caption(
    monkeypatch,
):
    import pandas as pd

    from cloud_signal.mvc.controllers.GetSymbolDowJones30 import Model

    class Response:
        text = "<html></html>"

        def raise_for_status(self):
            pass

    monkeypatch.setattr(
        "cloud_signal.mvc.controllers._wikipedia.requests.get",
        lambda url, headers, timeout: Response(),
    )
    monkeypatch.setattr(
        "cloud_signal.mvc.controllers._wikipedia.pd.read_html",
        lambda html: [
            pd.DataFrame({"Other": ["unrelated"], "Value": [1]}),
            pd.DataFrame({"Company": ["Alpha"], "Symbol": ["BRK.B"]}),
        ],
    )

    model = Model("https://example.com", "asset_list/DowJones30.csv")

    model.readHtml()
    model.cleanData()

    assert list(model.df["symbol"]) == ["BRK-B"]
    assert list(model.df["name"]) == ["Alpha"]


def test_repeated_symbols_are_read_once(tmp_path):
    from cloud_signal.mvc.core._aggregator import read_asset_list
    from cloud_signal.providers import read_symbols

    path = tmp_path / "assets.csv"
    path.write_text(
        "symbol,name\nLTC/USD,LTCUSD\nBTC/USD,BTCUSD\nLTC/USD,LTCUSD\n",
        encoding="utf-8",
    )

    assert read_symbols(str(path)) == ["LTC/USD", "BTC/USD"]
    assert read_asset_list(path)["symbol"].tolist() == ["LTCUSD", "BTCUSD"]
