"""Only a region's older data caches are deleted, and only after a good save."""

import os
import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[1]
SCRIPT = ROOT / ".github/scripts/delete_old_caches.sh"
WORKFLOWS = ROOT / ".github/workflows"
PREFIX = "cloud-signal-v2-Linux-us-"

# Stands in for GitHub: lists caches.txt, and records what is deleted.
FAKE_GH = """#!/usr/bin/env bash
echo "$*" >> calls.txt
case "$2" in
  list) [ -f caches.txt ] && cat caches.txt ;;
  delete) [ "$3" != "$FAILS" ] && echo "$3" >> deleted.txt ;;
esac
"""


def _run(tmp_path, caches, key=PREFIX + "3-1", prefix=PREFIX, fails=""):
    gh = tmp_path / "gh"
    gh.write_text(FAKE_GH)
    gh.chmod(0o755)
    if caches is not None:
        (tmp_path / "caches.txt").write_text("".join(f"{line}\n" for line in caches))
    result = subprocess.run(
        ["bash", str(SCRIPT)],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        env={
            "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}",
            "CACHE_PREFIX": prefix,
            "CACHE_KEY": key,
            "GITHUB_REF": "refs/heads/master",
            "FAILS": fails,
        },
    )
    assert result.returncode == 0, result.stderr
    deleted = tmp_path / "deleted.txt"
    return deleted.read_text().split() if deleted.is_file() else [], result.stdout


def test_older_caches_of_the_region_are_deleted(tmp_path):
    caches = [f"13 {PREFIX}3-1", f"12 {PREFIX}2-1", f"11 {PREFIX}1-1"]
    deleted, _ = _run(tmp_path, caches)
    assert deleted == ["12", "11"]
    listing = (tmp_path / "calls.txt").read_text().splitlines()[0]
    assert f"--key {PREFIX} --ref refs/heads/master" in listing


def test_the_only_cache_stays(tmp_path):
    assert _run(tmp_path, [f"13 {PREFIX}3-1"])[0] == []


@pytest.mark.parametrize(
    "caches",
    [
        [f"12 {PREFIX}2-1", f"11 {PREFIX}1-1"],  # this run's cache was not saved
        [f"14 {PREFIX}4-1", f"13 {PREFIX}3-1"],  # another run saved a newer one
        [],
        None,  # GitHub did not answer
    ],
)
def test_nothing_is_deleted_unless_this_runs_cache_is_the_newest(tmp_path, caches):
    deleted, output = _run(tmp_path, caches)
    assert deleted == []
    assert "::warning::Old caches kept" in output


@pytest.mark.parametrize("prefix", ["", "cloud-signal-v2-Linux-uk-"])
def test_a_wrong_prefix_deletes_nothing(tmp_path, prefix):
    deleted, output = _run(tmp_path, [f"13 {PREFIX}3-1", f"12 {PREFIX}2-1"], prefix=prefix)
    assert deleted == []
    assert "::warning::" in output
    assert not (tmp_path / "calls.txt").exists()


def test_one_failed_delete_does_not_stop_the_rest(tmp_path):
    caches = [f"13 {PREFIX}3-1", f"12 {PREFIX}2-1", f"11 {PREFIX}1-1"]
    deleted, output = _run(tmp_path, caches, fails="12")
    assert deleted == ["11"]
    assert "Could not delete" in output


def test_every_workflow_that_calls_the_scan_grants_what_it_needs():
    # GitHub refuses to start a caller that grants less than scan.yml asks for.
    callers = [
        path
        for path in WORKFLOWS.glob("*.yml")
        if path.name == "scan.yml" or "workflows/scan.yml" in path.read_text()
    ]
    assert len(callers) == 8
    for path in callers:
        block = re.search(r"^permissions:\n((?:  .+\n)+)", path.read_text(), re.M)
        assert block and "actions: write" in block[1], path.name
        assert "contents: write" in block[1], path.name
