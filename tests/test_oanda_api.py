import pytest
import requests

from cloud_signal.mvc.core.oanda.DataOandaAPI import (
    DEFAULT_API_URL,
    REQUEST_TIMEOUT_SECONDS,
    DataOandaAPI,
)


@pytest.fixture(autouse=True)
def isolate_shared_cache(tmp_path, monkeypatch):
    monkeypatch.setenv(
        "CLOUD_SIGNAL_CACHE_DIR", str(tmp_path / "shared-cache")
    )


class FakeResponse:
    def __init__(self, data=None, error=None):
        self.data = data
        self.error = error

    def raise_for_status(self):
        if self.error:
            raise self.error

    def json(self):
        return self.data


def test_oanda_candles_request_uses_named_parameters_and_credentials(
    monkeypatch,
):
    calls = []
    assert DEFAULT_API_URL == "https://api-fxtrade.oanda.com/v3"
    monkeypatch.setenv("OANDA_ACCESS_TOKEN", "test-token")
    monkeypatch.delenv("OANDA_API_URL", raising=False)

    def fake_get(url, **kwargs):
        calls.append((url, kwargs))
        return FakeResponse({"candles": []})

    monkeypatch.setattr(
        "cloud_signal.mvc.core.oanda.DataOandaAPI.requests.get", fake_get
    )

    result = DataOandaAPI().get_oanda_data(
        "EUR_USD", count=300, granularity="H1", pricingComponent="M"
    )

    assert result == {"candles": []}
    assert calls == [
        (
            f"{DEFAULT_API_URL}/instruments/EUR_USD/candles",
            {
                "headers": {"Authorization": "Bearer test-token"},
                "params": {
                    "count": 300,
                    "price": "M",
                    "granularity": "H1",
                },
                "timeout": REQUEST_TIMEOUT_SECONDS,
            },
        )
    ]


def test_oanda_account_instruments_uses_configured_account_id(monkeypatch):
    calls = []
    monkeypatch.setenv("OANDA_ACCESS_TOKEN", "test-token")
    monkeypatch.setenv("OANDA_ACCOUNT_ID", "test-account")

    def fake_get(url, **kwargs):
        calls.append((url, kwargs))
        return FakeResponse({"instruments": []})

    monkeypatch.setattr(
        "cloud_signal.mvc.core.oanda.DataOandaAPI.requests.get", fake_get
    )

    assert DataOandaAPI().get_instruments() == {"instruments": []}
    assert calls[0][0] == (
        f"{DEFAULT_API_URL}/accounts/test-account/instruments"
    )
    assert calls[0][1]["headers"] == {
        "Authorization": "Bearer test-token"
    }


def test_oanda_requires_credentials(monkeypatch):
    monkeypatch.delenv("OANDA_ACCESS_TOKEN", raising=False)
    monkeypatch.setattr(
        "cloud_signal.mvc.core.oanda.DataOandaAPI.load_dotenv",
        lambda: False,
    )

    with pytest.raises(RuntimeError, match="OANDA_ACCESS_TOKEN"):
        DataOandaAPI().get_oanda_data()


def test_oanda_http_errors_are_not_silently_discarded(monkeypatch):
    monkeypatch.setenv("OANDA_ACCESS_TOKEN", "test-token")
    monkeypatch.setattr(
        "cloud_signal.mvc.core.oanda.DataOandaAPI.requests.get",
        lambda *args, **kwargs: FakeResponse(
            error=requests.HTTPError("OANDA request failed")
        ),
    )

    with pytest.raises(requests.HTTPError, match="OANDA request failed"):
        DataOandaAPI().get_oanda_data()


def test_prices_keep_their_names_after_the_cache(monkeypatch):
    monkeypatch.setenv("OANDA_ACCESS_TOKEN", "test-token")
    monkeypatch.setattr(
        "cloud_signal.mvc.core.oanda.DataOandaAPI.RAW_CACHE_TTL_SECONDS", 0
    )
    prices = {"o": "1.1", "h": "1.4", "l": "1.0", "c": "1.3"}
    times = iter(["2026-12-24T00:00:00Z", "2026-12-24T01:00:00Z"])

    monkeypatch.setattr(
        "cloud_signal.mvc.core.oanda.DataOandaAPI.requests.get",
        lambda url, **kwargs: FakeResponse(
            {"candles": [{"mid": dict(prices), "time": next(times)}]}
        ),
    )

    # The second run merges the cached candle with the new one.
    for bars in (1, 2):
        api = DataOandaAPI()
        frame = api.candles_to_frame(api.get_oanda_data("EUR_USD", 300, "H1"))
        assert frame[["Open", "High", "Low", "Close"]].to_numpy().tolist() == [
            ["1.1", "1.4", "1.0", "1.3"]
        ] * bars
