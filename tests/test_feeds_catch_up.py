"""Catching up on alerts missed while the feeds were not running."""

import json
import subprocess

import pandas as pd
import pytest

from cloud_signal.feeds import alerts, catch_up

NOW = pd.Timestamp("2026-12-31T12:30:00Z")


def _at(text):
    return pd.Timestamp(text, tz="UTC")


def test_choose_takes_the_last_push_of_every_two_hours_oldest_first():
    site = [(_at("2026-12-31 11:04"), "e"), (_at("2026-12-31 10:04"), "d"), (_at("2026-12-31 02:04"), "c")]
    master = [(_at("2026-12-31 05:00"), "code"), (_at("2026-12-31 01:04"), "b"), (_at("2026-12-29 01:04"), "a")]
    # "code" is a push to master after the switch: its tables are old.
    assert catch_up.choose(site, master, NOW, 24) == ["b", "c", "e"]
    assert catch_up.choose(site, master, NOW, 72) == ["a", "b", "c", "e"]
    assert catch_up.choose([(_at("2026-12-31 00:19"), "seed")], [], NOW, 24) == []


def test_list_pushes_leaves_out_a_deleted_branch(monkeypatch):
    out = f"2026-12-31T02:04:45Z {'a' * 40}\n2026-12-31T01:00:00Z {'0' * 40}\n"
    monkeypatch.setattr(catch_up.subprocess, "run",
                        lambda *a, **k: subprocess.CompletedProcess(a, 0, stdout=out))
    assert catch_up.list_pushes("site") == [(_at("2026-12-31 02:04:45"), "a" * 40)]


def test_extract_tables_reads_replaced_commits(tmp_path, monkeypatch):
    def git(*args, cwd):
        return subprocess.run(
            ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
            cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()

    remote, clone = tmp_path / "remote", tmp_path / "clone"
    (remote / "output" / "cloud").mkdir(parents=True)
    git("init", "-q", "-b", "site", cwd=remote)
    git("config", "uploadpack.allowAnySHA1InWant", "true", cwd=remote)
    (remote / "output" / "cloud" / "a.csv").write_text("old")
    git("add", ".", cwd=remote)
    git("commit", "-qm", "old", cwd=remote)
    old = git("rev-parse", "HEAD", cwd=remote)
    git("rm", "-rq", "output", cwd=remote)
    (remote / "code.py").write_text("")
    git("add", ".", cwd=remote)
    git("commit", "-q", "--amend", "-m", "new", cwd=remote)
    new = git("rev-parse", "HEAD", cwd=remote)
    git("clone", "-q", "--depth", "1", remote.as_uri(), str(clone), cwd=tmp_path)
    monkeypatch.chdir(clone)
    assert catch_up.extract_tables(old, tmp_path / "out")
    assert (tmp_path / "out" / "output" / "cloud" / "a.csv").read_text() == "old"
    assert not catch_up.extract_tables(new, tmp_path / "out")  # no tables in it
    assert not catch_up.extract_tables("1" * 40, tmp_path / "out")  # no longer there


def _run(tmp_path, monkeypatch, commits, found, hours=30):
    events = tmp_path / "events.json"
    alerts.save_events([], events)
    calls = []
    monkeypatch.setattr(catch_up, "list_pushes", lambda branch: [])
    monkeypatch.setattr(catch_up, "choose", lambda *a: commits)
    monkeypatch.setattr(catch_up, "extract_tables", lambda commit, folder: commit != "gone")
    monkeypatch.setattr(catch_up, "load_markets", lambda: [])
    monkeypatch.setattr(alerts, "run", lambda specs, timeframes, **k: calls.append(
        (tuple(timeframes), k["max_age"])) or found)
    return catch_up.cli(["--hours", str(hours), "--events", str(events)]), calls


def test_cli_skips_missing_commits_and_logs_counts_only(tmp_path, monkeypatch, caplog):
    caplog.set_level("INFO")
    code, calls = _run(tmp_path, monkeypatch, ["one", "gone"], [{"symbol": "AAPL"}])
    assert code == 0
    assert calls == [(("1h", "4h"), pd.Timedelta(hours=30))]
    assert "1 missed alert(s) added from 1 publish(es), 1 skipped" in caplog.text
    assert "AAPL" not in caplog.text


def test_cli_adds_longer_bars_only_past_the_usual_limit(tmp_path, monkeypatch):
    _, calls = _run(tmp_path, monkeypatch, ["one"], [], hours=120)
    assert calls == [(alerts.TIMEFRAMES, pd.Timedelta(hours=120))]


def test_cli_fails_when_no_table_is_left_or_the_list_is_unreadable(tmp_path, monkeypatch):
    assert _run(tmp_path, monkeypatch, ["gone"], [])[0] == 1
    assert _run(tmp_path, monkeypatch, [], [])[0] == 0
    path = tmp_path / "bad.json"
    path.write_text(json.dumps([]))
    assert catch_up.cli(["--hours", "30", "--events", str(path)]) == 1
    with pytest.raises(SystemExit):
        catch_up.cli(["--hours", "0", "--events", str(path)])
