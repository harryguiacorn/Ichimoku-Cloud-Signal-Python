"""The site branch is always one commit: master's code plus the scans' files."""

import os
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parents[1] / ".github/scripts/site_branch.sh"
FILES = {
    "index.html": "code 1",
    ".github/workflows/scan.yml": "workflow",
    ".gitignore": "output/cloud/*\n!output/cloud/*-recent.csv\n",
    "asset_list/A.csv": "one",
    "scans/markets.json": "markets 1",
    "scans/sp500/cloud.html": "page 1",
    "output/sum/A.csv": "sum 1",
    "output/cloud/A-recent.csv": "recent 1",
    "lab/index.html": "lab page",
    "lab/data/history/sp500.json": "history 1",
    "lab/data/prices/sp500.csv": "prices 1",
    "status/runs.json": "runs 1",
}


def git(folder, *args):
    return subprocess.run(["git", *args], cwd=folder, check=True, capture_output=True, text=True).stdout.strip()


def write(folder, files):
    for name, text in files.items():
        path = folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)


@pytest.fixture
def repo(tmp_path, monkeypatch):
    for name in ("GIT_AUTHOR_NAME", "GIT_COMMITTER_NAME"):
        monkeypatch.setenv(name, "Test")
    for name in ("GIT_AUTHOR_EMAIL", "GIT_COMMITTER_EMAIL"):
        monkeypatch.setenv(name, "test@example.com")
    git(tmp_path, "init", "-q", "--bare", "-b", "master", "origin.git")
    work = tmp_path / "work"
    git(tmp_path, "clone", "-q", "origin.git", "work")
    git(work, "checkout", "-q", "-B", "master")
    write(work, FILES)
    git(work, "add", "-A")
    git(work, "commit", "-q", "-m", "first")
    git(work, "push", "-q", "origin", "master")
    return work


def run(folder, command, ok=True, **env):
    output = folder.parent / "github_output"
    output.write_text("")
    result = subprocess.run(
        ["bash", str(SCRIPT), command], cwd=folder, capture_output=True, text=True,
        env={**os.environ, "GITHUB_OUTPUT": str(output), "RETRY_SECONDS": "0", **env},
    )
    assert (result.returncode == 0) == ok, result.stdout + result.stderr
    return result.stdout, output.read_text()


def site(folder):
    """{file: text} on the site branch, which must be a single commit."""
    origin = folder.parent / "origin.git"
    assert git(origin, "rev-list", "--count", "site") == "1"
    names = git(origin, "ls-tree", "-r", "--name-only", "site").splitlines()
    return {name: git(origin, "show", f"site:{name}") for name in names}


def shallow_clone(repo):
    """What a workflow run has: master's last commit only."""
    git(repo.parent, "clone", "-q", "--depth", "1", f"file://{repo.parent}/origin.git", "run")
    return repo.parent / "run"


def remove_generated(repo):
    git(repo, "rm", "-r", "-q", "output", "lab/data", "status", "scans/sp500")
    git(repo, "commit", "-q", "-m", "generated files are on the site branch")
    git(repo, "push", "-q", "origin", "master")


def test_the_first_publish_copies_master_without_its_workflows(repo):
    run(repo, "publish-code")
    expected = {k: v.strip() for k, v in FILES.items() if not k.startswith(".github/")}
    assert site(repo) == expected


def test_a_scan_replaces_the_commit_and_leaves_master_alone(repo):
    run(repo, "publish-code")
    remove_generated(repo)
    master = git(repo, "rev-parse", "origin/master")
    folder = shallow_clone(repo)
    assert not (folder / "output").exists()

    run(folder, "restore")
    assert (folder / "lab/data/history/sp500.json").read_text() == "history 1"
    write(folder, {
        "output/sum/A.csv": "sum 2", "lab/data/history/sp500.json": "history 2",
        "output/cloud/A.csv": "not published", "output/logs/x.log": "not published",
        "scans/new/cloud.html": "a new market",
    })
    _, output = run(folder, "publish-scan", SCAN_OUTCOME="success")

    files = site(repo)
    assert files["output/sum/A.csv"] == "sum 2"
    assert files["lab/data/history/sp500.json"] == "history 2"
    assert files["scans/new/cloud.html"] == "a new market"
    assert files["index.html"] == "code 1"
    assert "output/cloud/A.csv" not in files and "output/logs/x.log" not in files
    origin = repo.parent / "origin.git"
    assert f"sha={git(origin, 'rev-parse', 'site')}" in output and "pushed=true" in output
    assert git(origin, "rev-parse", "master") == master


def test_a_code_change_keeps_the_scans_files(repo):
    run(repo, "publish-code")
    remove_generated(repo)
    write(repo, {"index.html": "code 2", "scans/markets.json": "markets 2"})
    git(repo, "commit", "-q", "-am", "code")
    git(repo, "push", "-q", "origin", "master")
    run(shallow_clone(repo), "publish-code")

    files = site(repo)
    assert files["index.html"] == "code 2"
    assert files["scans/markets.json"] == "markets 2"
    assert files["lab/data/history/sp500.json"] == "history 1"
    assert files["scans/sp500/cloud.html"] == "page 1"


def test_until_the_switch_the_branch_follows_master_with_its_scans(repo):
    run(repo, "seed")
    write(repo, {"lab/data/history/sp500.json": "history 2"})  # a scan that commits to master
    git(repo, "commit", "-q", "-am", "scan")
    git(repo, "push", "-q", "origin", "master")
    run(repo, "seed")
    assert site(repo)["lab/data/history/sp500.json"] == "history 2"
    # Afterwards master has no such files, and seeding cannot remove them.
    remove_generated(repo)
    run(repo, "seed", ok=False)
    assert site(repo)["lab/data/history/sp500.json"] == "history 2"


def test_a_quiet_run_publishes_nothing_but_a_failed_one_does(repo):
    run(repo, "publish-code")
    write(repo, {"status/runs.json": "runs 2"})
    _, output = run(repo, "publish-scan", SCAN_OUTCOME="success")
    assert output == "" and site(repo)["status/runs.json"] == "runs 1"
    run(repo, "publish-scan", SCAN_OUTCOME="failure")
    assert site(repo)["status/runs.json"] == "runs 2"


def test_a_tree_without_a_lab_history_file_is_never_published(repo):
    run(repo, "publish-code")
    (repo / "lab/data/history/sp500.json").unlink()
    write(repo, {"output/sum/A.csv": "sum 2", "lab/data/history/other.json": "x"})
    stdout, _ = run(repo, "publish-scan", ok=False, SCAN_OUTCOME="success")
    assert "Lab history files are missing: lab/data/history/sp500.json" in stdout
    assert site(repo)["output/sum/A.csv"] == "sum 1"


def test_a_publish_that_lost_the_race_starts_again_from_the_new_files(repo):
    run(repo, "publish-code")
    remove_generated(repo)
    code, scan = shallow_clone(repo), repo
    write(repo, {"index.html": "code 2"})
    git(repo, "commit", "-q", "-am", "code")
    git(repo, "push", "-q", "origin", "master")
    run(scan, "restore")
    write(scan, {"lab/data/history/sp500.json": "history 2"})
    # The scan publishes between the code publish's read and its push.
    hook = code / ".git/hooks/pre-push"
    hook.write_text(
        f'#!/bin/sh\n[ -e done ] && exit 0\ntouch done\nunset GIT_DIR\ncd "{scan}" && '
        f'SCAN_OUTCOME=success GITHUB_OUTPUT= bash "{SCRIPT}" publish-scan >&2\n')
    hook.chmod(0o755)
    stdout, _ = run(code, "publish-code")

    assert "Push failed (attempt 1)" in stdout
    files = site(repo)
    assert files["index.html"] == "code 2"
    assert files["lab/data/history/sp500.json"] == "history 2"


def test_only_changed_asset_lists_are_committed_to_master(repo):
    folder = shallow_clone(repo)
    stdout, _ = run(folder, "commit-assets")
    assert "No asset list changes" in stdout
    # Someone changes master while the scan runs.
    write(repo, {"index.html": "code 2"})
    git(repo, "commit", "-q", "-am", "code")
    git(repo, "push", "-q", "origin", "master")
    write(folder, {"asset_list/A.csv": "two", "output/sum/A.csv": "sum 2"})
    run(folder, "commit-assets", COMMIT_MESSAGE="US")

    origin = repo.parent / "origin.git"
    assert git(origin, "show", "master:asset_list/A.csv") == "two"
    assert git(origin, "show", "master:index.html") == "code 2"
    assert git(origin, "show", "master:output/sum/A.csv") == "sum 1"
    assert git(origin, "rev-list", "--count", "master") == "3"


def test_master_can_not_be_the_site_branch_and_restore_needs_one(repo):
    assert "must not be master" in run(repo, "publish-code", ok=False, SITE_BRANCH="master")[0]
    assert "There is no site branch" in run(repo, "restore", ok=False)[0]
