import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from cloud_signal import run_status
from cloud_signal.run_status import RunStatus, append_run, read_runs
from cloud_signal.runners import _bootstrap
from cloud_signal.runners import main as main_runner

STARTED = datetime(2026, 12, 19, 15, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def plain_environment(monkeypatch):
    for name in (
        "GITHUB_WORKFLOW",
        "GITHUB_EVENT_NAME",
        "GITHUB_RUN_ID",
        "GITHUB_RUN_ATTEMPT",
        "GITHUB_REPOSITORY",
        "GITHUB_SERVER_URL",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("CLOUD_SIGNAL_RUN_STARTED_AT", "2026-12-19T00:00:00+00:00")


def _result(label, symbols, processed):
    return SimpleNamespace(
        timeframe=SimpleNamespace(label=label), symbols=symbols, processed=processed
    )


def test_entry_describes_markets_stages_and_github_run(monkeypatch):
    monkeypatch.setenv("GITHUB_WORKFLOW", "Hourly Ichimoku Scans - UK Markets")
    monkeypatch.setenv("GITHUB_EVENT_NAME", "schedule")
    monkeypatch.setenv("GITHUB_RUN_ID", "42")
    monkeypatch.setenv("GITHUB_REPOSITORY", "owner/repo")
    status = RunStatus(timeframes=["1h"], started=STARTED)
    status.add_market(
        "Oanda",
        title="Oanda",
        seconds=55.774,
        status="ok",
        stages={"Oanda 1H scan": 47.651, "Oanda multi-timeframe merge": 0.07},
        results=[_result("1H", 70, 70)],
    )

    entry = status.as_entry(finished=STARTED + timedelta(seconds=60))

    assert entry["id"] == "42-1"
    assert entry["url"] == "https://github.com/owner/repo/actions/runs/42"
    assert entry["workflow"] == "Hourly Ichimoku Scans - UK Markets"
    assert entry["seconds"] == 60
    assert entry["ok"] is True
    assert entry["timeframes"] == ["1h"]
    [market] = entry["markets"]
    assert market["seconds"] == 55.77
    assert market["stages"] == [["1H scan", 47.65], ["multi-timeframe merge", 0.07]]
    assert market["timeframes"] == [{"label": "1H", "symbols": 70, "processed": 70}]


def test_failed_market_marks_the_run_not_ok():
    status = RunStatus(started=STARTED)
    status.add_market("A", title="A", seconds=1, status="ok", stages={})
    status.add_market(
        "B", title="B", seconds=1, status="failed", stages={}, error="boom"
    )

    entry = status.as_entry(finished=STARTED)

    assert entry["ok"] is False
    assert entry["markets"][1]["error"] == "boom"


def test_history_puts_newest_first_keeps_a_limit_and_one_run_per_line(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(run_status, "KEEP_RUNS", 3)
    path = tmp_path / "status" / "runs.json"
    for minute in range(5):
        status = RunStatus(started=STARTED + timedelta(minutes=minute))
        append_run(status.as_entry(finished=status.started), path)

    runs = read_runs(path)

    assert [run["started"][14:16] for run in runs] == ["04", "03", "02"]
    assert json.loads(path.read_text())["updated"] == runs[0]["finished"]
    assert len(path.read_text().splitlines()) == 3 + 2
    latest = json.loads((path.parent / "latest.json").read_text())
    assert latest["finished"] == runs[0]["finished"]
    assert latest["markets"] == {}


def test_rerun_with_the_same_id_replaces_its_entry(tmp_path):
    path = tmp_path / "runs.json"
    append_run({"id": "7-1", "finished": "a", "ok": False}, path)
    append_run({"id": "7-1", "finished": "b", "ok": True}, path)

    assert read_runs(path) == [{"id": "7-1", "finished": "b", "ok": True}]


def test_unreadable_history_starts_over(tmp_path):
    path = tmp_path / "runs.json"
    path.write_text("not json")

    assert read_runs(path) == []


def test_main_records_each_market_with_its_own_stages(monkeypatch):
    monkeypatch.setattr(_bootstrap, "_stage_timings", {})
    markets = [
        {"name": "A", "enabled": True, "cloud_title": "Alpha Cloud Scan"},
        {"name": "B", "enabled": True},
    ]

    def fake_run(name):
        _bootstrap._record_stage_time(f"{name} 1D scan", 2.0)
        if name == "B":
            raise RuntimeError("provider down")
        return [_result("1D", 10, 9)]

    monkeypatch.setattr(main_runner, "get_market_configs", lambda: markets)
    monkeypatch.setattr(main_runner, "run_market", fake_run)
    status = RunStatus(started=STARTED)

    with pytest.raises(main_runner.IncompleteScanError):
        main_runner.main(["a", "b"], send_digest=False, status=status)

    first, second = status.markets
    assert first["title"] == "Alpha"
    assert first["status"] == "ok"
    assert first["stages"] == [["1D scan", 2.0]]
    assert first["timeframes"] == [{"label": "1D", "symbols": 10, "processed": 9}]
    assert second["status"] == "failed"
    assert second["error"] == "RuntimeError: provider down"
    assert second["stages"] == [["1D scan", 2.0]]


def test_cli_writes_status_only_when_asked(monkeypatch, tmp_path):
    written = []
    monkeypatch.setattr(main_runner, "ensure_repo_root", lambda: None)
    monkeypatch.setattr(main_runner, "setup_runner_logging", lambda name: None)
    monkeypatch.setattr(main_runner, "main", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        RunStatus, "write", lambda self: written.append(self) or tmp_path
    )

    main_runner.cli(["--markets", "A"])
    assert written == []

    main_runner.cli(["--markets", "A", "--timeframes", "1H", "--record-status"])
    assert [status.timeframes for status in written] == [["1h"]]
