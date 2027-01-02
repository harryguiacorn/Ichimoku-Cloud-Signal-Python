import pytest

from cloud_signal.runners import main as main_runner


@pytest.fixture(autouse=True)
def restore_run_start(monkeypatch):
    # main() sets CLOUD_SIGNAL_RUN_STARTED_AT; setenv restores it afterwards.
    monkeypatch.setenv("CLOUD_SIGNAL_RUN_STARTED_AT", "2026-12-19T00:00:00+00:00")


def test_main_runs_only_selected_markets_without_digest(monkeypatch):
    markets = [
        {"name": "Nas100", "enabled": True},
        {"name": "SPX500", "enabled": True},
        {"name": "HSI", "enabled": True},
    ]
    calls = []
    monkeypatch.setattr(main_runner, "get_market_configs", lambda: markets)
    monkeypatch.setattr(main_runner, "run_market", calls.append)
    monkeypatch.setattr(
        main_runner,
        "create_email_digest_controller",
        lambda: pytest.fail("single-market runs should not send a digest"),
    )

    main_runner.main(["spx500", "nas100"])

    assert calls == ["Nas100", "SPX500"]


def test_main_rejects_unknown_market_before_running(monkeypatch):
    calls = []
    monkeypatch.setattr(
        main_runner,
        "get_market_configs",
        lambda: [{"name": "Nas100", "enabled": True}],
    )
    monkeypatch.setattr(main_runner, "run_market", calls.append)

    with pytest.raises(ValueError, match="Unknown market"):
        main_runner.main(["unknown"])

    assert calls == []


def test_one_failing_market_does_not_stop_the_rest(monkeypatch):
    markets = [{"name": "A", "enabled": True}, {"name": "B", "enabled": True}]
    calls = []

    def fake_run(name):
        calls.append(name)
        if name == "A":
            raise RuntimeError("provider down")

    monkeypatch.setattr(main_runner, "get_market_configs", lambda: markets)
    monkeypatch.setattr(main_runner, "run_market", fake_run)

    with pytest.raises(main_runner.IncompleteScanError, match="A"):
        main_runner.main(["a", "b"], send_digest=False)

    assert calls == ["A", "B"]


def test_disabled_markets_run_only_when_named(monkeypatch):
    markets = [{"name": "On", "enabled": True}, {"name": "Off", "enabled": False}]
    calls = []
    monkeypatch.setattr(main_runner, "get_market_configs", lambda: markets)
    monkeypatch.setattr(main_runner, "run_market", calls.append)
    monkeypatch.setattr(main_runner, "_send_digest", lambda: None)

    main_runner.main()
    main_runner.main(["off"])

    assert calls == ["On", "Off"]


def test_timeframe_run_merges_and_skips_markets_without_it(monkeypatch):
    markets = [
        {"name": "SPX500", "enabled": True, "timeframes": ["1h", "d"]},
        {"name": "DailyOnly", "enabled": True, "timeframes": ["d"]},
    ]
    calls = []
    monkeypatch.setattr(main_runner, "get_market_configs", lambda: markets)
    monkeypatch.setattr(
        main_runner,
        "run_market",
        lambda name, **options: calls.append((name, options)),
    )

    main_runner.main(
        ["spx500", "dailyonly"], timeframes=["1H"], update_symbols=False
    )

    assert calls == [
        ("SPX500", {"timeframes": ["1h"], "merge": True, "update_symbols": False})
    ]
