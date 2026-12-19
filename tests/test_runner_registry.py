import pytest

from cloud_signal.pipeline import (
    TIMEFRAME_NAMES,
    _build_spec,
    get_market,
    load_markets,
)
from cloud_signal.runners.market_registry import (
    get_market_config,
    list_market_names,
)
from cloud_signal.sector_pages import EXTRAS


def test_market_registry_contains_all_expected_markets():
    names = set(list_market_names())
    required = {
        "DJ30",
        "FTSE100",
        "FTSE250",
        "Futures",
        "HSI",
        "Nas100",
        "Oanda",
        "SPX500",
        "SPDR_ETFs",
        "Kraken",
        "CurrencyFutures",
        "Russell1000",
        "MajorETFs",
    }
    assert required.issubset(names)


def test_every_configured_market_is_valid():
    specs = load_markets()
    assert len({spec.name for spec in specs}) == len(specs)
    for spec in specs:
        assert spec.timeframes, spec.name
        assert set(spec.extras) <= EXTRAS.keys()
        for timeframe in spec.timeframes:
            assert timeframe.key in TIMEFRAME_NAMES
            assert spec.data_path(timeframe).endswith(f"/{timeframe.key}/")


def test_russell_runs_before_the_markets_that_reuse_its_bars():
    # main() runs markets in config order; Russell 1000 bars fetched in the
    # same run are reused by these markets instead of downloaded again.
    names = list_market_names()
    for market in ("DJ30", "SPX500", "Nas100"):
        assert names.index("Russell1000") < names.index(market)


def test_spdr_sector_pages_run_after_spx500():
    names = list_market_names()
    assert names.index("SPX500") < names.index("SPDR_ETFs")


def test_get_market_config_returns_named_market_data():
    config = get_market_config("ftse250")
    assert config["name"] == "FTSE250"
    assert config["asset_list"] == "asset_list/FTSE250.csv"
    assert config["timeframes"] == ["1h", "d", "w", "m"]
    assert config["data_dir"]


def test_legacy_output_names_are_kept():
    spdr = get_market("SPDR_ETFs")
    assert spdr.file_prefix == "SPDR_ETFS"
    assert spdr.chikou_name == "SPDR_ETFs"
    dj30 = get_market("DJ30")
    assert dj30.chikou_name == dj30.file_prefix == "DowJones30"


def test_daily_yahoo_lookback_is_ten_years():
    spec = get_market("SPX500")
    lookbacks = {t.key: (t.interval, t.lookback) for t in spec.timeframes}
    assert lookbacks["d"] == ("1d", "10y")
    assert lookbacks["1h"] == ("1h", "1y")


def test_selected_timeframes_keep_config_order():
    spec = get_market("SPX500")
    selected = spec.select(["d", "1H"])
    assert [t.key for t in selected] == ["1h", "d"]


def test_selected_timeframe_rejects_unknown_values():
    with pytest.raises(ValueError, match="quarterly"):
        get_market("SPX500").select(["quarterly"])


def test_spec_rejects_timeframes_the_provider_lacks():
    raw = dict(get_market("SPX500").raw, timeframes=["4h"])
    with pytest.raises(ValueError, match="not offered by yahoo"):
        _build_spec(raw)


def test_spec_rejects_unknown_extras():
    raw = dict(get_market("SPX500").raw, extras=["nope"])
    with pytest.raises(ValueError, match="unknown extras"):
        _build_spec(raw)


def test_lookback_override():
    raw = dict(get_market("SPX500").raw, lookback={"d": "max"})
    spec = _build_spec(raw)
    assert {t.key: t.lookback for t in spec.timeframes}["d"] == "max"
