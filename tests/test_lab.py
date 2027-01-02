import json
import os
import subprocess
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from cloud_signal import lab
from cloud_signal.site_pages import markets, record_page_update

REPO = Path(__file__).resolve().parent.parent


def cloud_frame(rows):
    return pd.DataFrame(rows, columns=["Symbol", "Close", "1D Cloud Score", "1W Cloud Score",
                                       "Cloud Score Sum", "1D TKx Score", "TKx Score Sum"])


def chikou_frame(rows):
    return pd.DataFrame(rows, columns=["Symbol", "1D Chikou Count", "Chikou Score Sum"])


def test_session_date_rolls_early_utc_hours_back_to_previous_session():
    assert lab.session_date(datetime(2026, 12, 18, 21, 30, tzinfo=UTC)) == "2026-12-18"
    # A US scan that finishes after midnight UTC still belongs to the day before.
    assert lab.session_date(datetime(2026, 12, 19, 0, 40, tzinfo=UTC)) == "2026-12-18"
    # Hong Kong's 16:30 local scan is 08:30 UTC, the same day.
    hk = timezone(timedelta(hours=8))
    assert lab.session_date(datetime(2026, 12, 18, 16, 30, tzinfo=hk)) == "2026-12-18"


def test_hong_kong_morning_hourly_scans_stay_on_their_own_session():
    hk = "Asia/Hong_Kong"
    # 02:37 UTC is 10:37 in Hong Kong: Tuesday's session, not Monday's.
    assert lab.session_date(datetime(2026, 12, 22, 2, 37, tzinfo=UTC), hk) == "2026-12-22"
    assert lab.session_date(datetime(2026, 12, 22, 8, 30, tzinfo=UTC), hk) == "2026-12-22"
    # Under New York time the same 02:37 UTC would be the evening before.
    assert lab.session_date(datetime(2026, 12, 22, 2, 37, tzinfo=UTC)) == "2026-12-21"


def test_markets_file_names_time_zones_for_non_us_markets():
    zones = {market["slug"]: lab.market_timezone(market) for market in markets()}
    assert zones["hang-seng"] == "Asia/Hong_Kong"
    assert zones["ftse100"] == zones["ftse250"] == "Europe/London"
    assert zones["sp500"] == zones["oanda"] == zones["kraken"] == "America/New_York"


def test_hk_morning_hourly_scan_does_not_overwrite_previous_session(tmp_path):
    cloud = tmp_path / "output" / "sum" / "HSI-sum-cloud-tkx-merged.csv"
    cloud.parent.mkdir(parents=True)

    def scan(close, when):
        cloud_frame([["0005.HK", close, 1, 1, 2, 1, 2], ["0700.HK", close, 1, 1, 2, 1, 2]]).to_csv(cloud, index=False)
        lab.update_market("hang-seng", tmp_path, when)

    scan(10.0, datetime(2026, 12, 21, 8, 30, tzinfo=UTC))   # Monday's daily scan, 16:30 HKT
    scan(11.0, datetime(2026, 12, 22, 2, 37, tzinfo=UTC))   # Tuesday's first hourly scan

    history = lab.read_history("hang-seng", tmp_path)
    assert history["dates"] == ["2026-12-21", "2026-12-22"]
    assert history["series"]["index"] == [100.0, 110.0]


def test_score_metrics_counts_breadth_crosses_and_agreement():
    cloud = cloud_frame([
        ["AAA", 10, 1, 5, 6, 3, 8],
        ["BBB", 20, -1, -4, -5, -2, -6],
        ["CCC", 30, 0, 7, 7, 4, 11],
        ["DDD", 40, 12, None, 12, 1, 13],
    ])
    chikou = chikou_frame([["AAA", 2, 2], ["BBB", -3, -3], ["CCC", 1, 1], ["DDD", -1, -1]])

    out = lab.score_metrics(cloud, chikou, tracked=["AAA", "ZZZ"])

    assert out["n"] == 4
    assert out["cloud.1D.bull"] == 50.0      # AAA, DDD
    assert out["cloud.1D.bear"] == 25.0      # BBB; CCC (0) is neither
    assert out["cloud.1W.bull"] == 66.7      # blank DDD is left out, not counted as 0
    assert out["cross.cloud.1D.up"] == 1
    assert out["cross.cloud.1D.down"] == 1
    assert out["agree.bull"] == 25.0         # only AAA is up on all three
    assert out["agree.bear"] == 25.0         # only BBB is down on all three
    assert out["track.AAA.1D"] == 1.0
    assert "track.ZZZ.1D" not in out


def test_put_entry_inserts_in_date_order_and_replaces_same_day():
    history = lab.empty_history("demo")
    lab.put_entry(history, "2026-12-17", {"a": 1})
    lab.put_entry(history, "2026-12-15", {"a": 0, "b": 5})
    lab.put_entry(history, "2026-12-17", {"a": 2})

    assert history["dates"] == ["2026-12-15", "2026-12-17"]
    assert history["series"] == {"a": [0, 2], "b": [5, None]}


def test_history_round_trips_through_one_line_per_session_file(tmp_path):
    history = lab.empty_history("demo")
    history["updated"] = "2026-12-18T21:30:00+00:00"
    lab.put_entry(history, "2026-12-17", {"x": 1.5, "y": None})
    lab.put_entry(history, "2026-12-18", {"x": 2.5, "y": 3})

    path = lab.write_history(history, tmp_path)
    text = path.read_text()
    assert text.count("\n") == 4  # header, two session rows, closing line
    json.loads(text)

    again = lab.read_history("demo", tmp_path)
    assert again["dates"] == history["dates"]
    assert again["series"] == history["series"]
    assert again["updated"] == history["updated"]


def test_risk_metrics_reports_volatility_drawdown_and_correlation():
    rng = np.random.default_rng(0)
    dates = pd.date_range("2025-01-01", periods=200, freq="B").strftime("%Y-%m-%d")
    common = rng.normal(0, 0.01, len(dates))
    prices = pd.DataFrame({
        f"S{i}": 100 * np.cumprod(1 + common + rng.normal(0, 0.002, len(dates)))
        for i in range(5)
    }, index=dates)

    out = lab.risk_metrics(prices)
    assert 5 < out["risk.vol"] < 60
    assert out["risk.corr"] > 0.8  # the symbols share one driver

    dropped = prices.copy()
    dropped.iloc[-1, 0] = dropped.iloc[:, 0].max() * 0.7  # one symbol 30% below its high
    assert lab.risk_metrics(dropped)["risk.offHigh"] == 20.0


def write_market_csvs(root, closes, cloud_scores):
    sum_dir = root / "output" / "sum"
    sum_dir.mkdir(parents=True, exist_ok=True)
    rows = [[s, c, d, d, d, d, d] for s, c, d in zip(["AAA", "BBB", "CCC"], closes, cloud_scores)]
    cloud_frame(rows).to_csv(sum_dir / "HSI-sum-cloud-tkx-merged.csv", index=False)
    chikou_frame([[s, d, d] for s, d in zip(["AAA", "BBB", "CCC"], cloud_scores)]).to_csv(
        sum_dir / "HSI-chikou-merged.csv", index=False)


def test_update_market_chains_index_and_is_idempotent_per_session(tmp_path):
    day1 = datetime(2026, 12, 17, 8, 30, tzinfo=UTC)
    day2 = datetime(2026, 12, 18, 8, 30, tzinfo=UTC)

    write_market_csvs(tmp_path, [10, 20, 40], [3, -2, 1])
    lab.update_market("hang-seng", tmp_path, day1)
    write_market_csvs(tmp_path, [11, 22, 44], [4, -3, -1])
    lab.update_market("hang-seng", tmp_path, day2)
    lab.update_market("hang-seng", tmp_path, day2 + timedelta(hours=1))  # a rerun the same day

    history = lab.read_history("hang-seng", tmp_path)
    assert history["dates"] == ["2026-12-17", "2026-12-18"]
    assert history["series"]["index"] == [100.0, 110.0]
    assert history["series"]["cloud.1D.bull"] == [66.7, 33.3]
    assert list(lab.read_prices("hang-seng", tmp_path).index) == ["2026-12-17", "2026-12-18"]


def test_scan_page_update_also_records_lab_history(tmp_path):
    write_market_csvs(tmp_path, [10, 20, 40], [3, -2, 1])
    record_page_update(tmp_path / "output" / "sum" / "HSI-sum-cloud-tkx-merged.csv",
                       datetime(2026, 12, 18, 8, 30, tzinfo=UTC))
    assert lab.read_history("hang-seng", tmp_path)["dates"] == ["2026-12-18"]


def test_a_lab_failure_never_breaks_the_scan_page_update(tmp_path, monkeypatch):
    def boom(*args, **kwargs):
        raise RuntimeError("lab broke")

    monkeypatch.setattr(lab, "update_market", boom)
    stamp = record_page_update(tmp_path / "output" / "sum" / "HSI-chikou-merged.csv",
                               datetime(2026, 12, 18, 9, 0, tzinfo=UTC))
    assert stamp is not None
    assert (tmp_path / "scans" / "hang-seng" / "updated.json").exists()


def test_every_market_has_a_lab_history_file():
    for market in markets():
        history = lab.read_history(market["slug"], REPO)
        assert history["dates"], f"no Lab history for {market['slug']}"


def test_gauge_components_point_at_symbols_the_scans_produce():
    config = lab.load_config(REPO)
    by_slug = {m["slug"]: m for m in markets()}
    for component in config["gauge"]["components"]:
        assert component["side"] in ("on", "off")
        market = by_slug[component["market"]]
        cloud = pd.read_csv(lab.csv_paths(market, REPO)["cloud"])
        assert component["symbol"] in set(cloud["Symbol"].astype(str).str.strip()), component


def _hourly(*starts):
    index = pd.DatetimeIndex(starts, tz="UTC", name="Datetime")
    return pd.DataFrame({"Close": 1.0}, index=index)


def test_a_holiday_scan_is_filed_under_the_last_session(tmp_path, monkeypatch):
    monkeypatch.setattr(lab, "_LAST_BARS", {})
    christmas = datetime(2026, 12, 25, 8, 30, tzinfo=UTC)
    write_market_csvs(tmp_path, [10, 20, 40], [1, -2, 1])
    lab.remember_last_bars({s: _hourly("2026-12-24 02:30") for s in ("AAA", "BBB", "CCC")})
    lab.update_market("hang-seng", tmp_path, datetime(2026, 12, 24, 8, 30, tzinfo=UTC))
    lab.update_market("hang-seng", tmp_path, christmas)

    assert lab.read_history("hang-seng", tmp_path)["dates"] == ["2026-12-24"]

    # A normal session has bars of its own day.
    lab.remember_last_bars({s: _hourly("2026-12-28 01:30") for s in ("AAA", "BBB", "CCC")})
    lab.update_market("hang-seng", tmp_path, datetime(2026, 12, 28, 8, 30, tzinfo=UTC))
    assert lab.read_history("hang-seng", tmp_path)["dates"] == ["2026-12-24", "2026-12-28"]


def test_one_odd_timestamp_does_not_decide_the_session(monkeypatch):
    monkeypatch.setattr(lab, "_LAST_BARS", {})
    frames = {f"S{i}": _hourly("2026-12-24 15:30") for i in range(9)}
    lab.remember_last_bars({**frames, "ODD": _hourly("2026-12-25 15:30")})

    assert lab.last_session([*frames, "ODD"]) == "2026-12-24"
    assert lab.last_session(["UNKNOWN"]) is None


def test_recorded_holidays_are_removed_but_days_outside_the_prices_stay():
    history = lab.empty_history("x")
    for i, date in enumerate(["2025-01-01", "2026-11-25", "2026-11-26", "2026-11-27", "2026-11-30"]):
        lab.put_entry(history, date, {"n": i})
    prices = pd.DataFrame({"A": [1.0, 2.0]}, index=["2026-11-25", "2026-11-27"])

    assert lab.drop_closed_days(history, prices) == 1

    assert history["dates"] == ["2025-01-01", "2026-11-25", "2026-11-27", "2026-11-30"]
    assert history["series"]["n"] == [0, 1, 3, 4]


def test_kraken_history_moves_from_1m_to_15d(tmp_path):
    for slug in ("kraken", "oanda"):
        history = lab.empty_history(slug)
        lab.put_entry(history, "2026-12-18", {"cloud.1M.bull": 40.0, "cloud.1D.bull": 50.0})
        lab.write_history(history, tmp_path)

    assert set(lab.read_history("kraken", tmp_path)["series"]) == {"cloud.15D.bull", "cloud.1D.bull"}
    assert set(lab.read_history("oanda", tmp_path)["series"]) == {"cloud.1M.bull", "cloud.1D.bull"}


# ---------------------------------------------------------------- keeping the data safe

DAYS = [f"2026-12-{day:02d}" for day in range(1, 11)]


def _stored(root, dates, keys=("n", "index")):
    history = lab.empty_history("sp500")
    for i, date in enumerate(dates):
        lab.put_entry(history, date, dict.fromkeys(keys, i))
    lab.write_history(history, root)
    lab.write_prices("sp500", pd.DataFrame({"A": range(1, len(dates) + 1)}, index=dates), root)


def test_a_history_that_lost_sessions_or_measures_is_put_back(tmp_path):
    before, now = tmp_path / "before", tmp_path / "now"
    _stored(before, DAYS)

    _stored(now, [*DAYS[1:], "2026-12-11"])  # one holiday dropped, one day added
    assert lab.protect_history(before, now) == {}
    assert lab.read_history("sp500", now)["dates"][-1] == "2026-12-11"

    _stored(now, ["2026-12-11"])  # what a run writes when it cannot read the file
    assert "10 of 10 sessions are gone" in lab.protect_history(before, now)["sp500"]
    assert lab.read_history("sp500", now)["dates"] == DAYS
    assert list(lab.read_prices("sp500", now).index) == DAYS

    _stored(now, DAYS, keys=("n",))
    assert "measures are gone: index" in lab.protect_history(before, now)["sp500"]
    (now / lab.HISTORY_DIR / "sp500.json").write_text("{broken")
    assert "sp500" in lab.protect_history(before, now)
    assert lab.read_history("sp500", now)["dates"] == DAYS


def _commit(root, when):
    env = {**os.environ, "GIT_AUTHOR_DATE": when, "GIT_COMMITTER_DATE": when}
    for args in (["add", "-A"], ["-c", "user.name=T", "-c", "user.email=t@example.com", "commit", "-q", "-m", "x"]):
        subprocess.run(["git", *args], cwd=root, check=True, env=env)


def test_backfill_joins_git_history_the_archive_and_stored_sessions(tmp_path, monkeypatch):
    root, archive = tmp_path / "repo", tmp_path / "archive"
    root.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    market = next(m for m in markets() if m["slug"] == "hang-seng")
    config = {"gauge": {"components": []}}
    # Two sessions on master, then the files move to the site branch.
    write_market_csvs(root, [10, 20, 40], [3, -2, 1])
    _commit(root, "2026-12-16T08:30:00+00:00")
    write_market_csvs(root, [11, 22, 44], [3, 2, 1])
    _commit(root, "2026-12-17T08:30:00+00:00")
    for path in lab.csv_paths(market, root).values():
        path.unlink()
    _commit(root, "2026-12-18T01:00:00+00:00")
    # One session that only the stored history has, two scanned with the archive on.
    history = lab.empty_history("hang-seng")
    lab.put_entry(history, "2026-12-15", {"n": 7, "index": 90.0})
    lab.write_history(history, root)
    monkeypatch.setenv(lab.ARCHIVE_DIR_VARIABLE, str(archive))
    for day, close in ((18, 12), (21, 13)):
        write_market_csvs(root, [close, 2 * close, 4 * close], [-3, -2, 1])
        lab.update_market("hang-seng", root, datetime(2026, 12, day, 2, 37, tzinfo=UTC))
        lab.update_market("hang-seng", root, datetime(2026, 12, day, 8, 30, tzinfo=UTC))
    monkeypatch.delenv(lab.ARCHIVE_DIR_VARIABLE)
    scanned = lab.read_history("hang-seng", root)

    # A stored value the tables would not give: kept, unless told to replace it.
    changed = lab.read_history("hang-seng", root)
    changed["series"]["cloud.1D.bull"][1] = 12.3
    lab.write_history(changed, root)

    lab.backfill_market(market, root, config, archive)

    rebuilt = lab.read_history("hang-seng", root)
    assert rebuilt["dates"] == ["2026-12-15", "2026-12-16", "2026-12-17", "2026-12-18", "2026-12-21"]
    assert rebuilt["series"]["n"] == [7, 3, 3, 3, 3]
    assert rebuilt["series"]["cloud.1D.bull"][1:3] == [66.7, 100.0]
    assert rebuilt["series"]["cloud.1D.bull"][-2] == 12.3
    # The filled sessions continue the stored index: +10% and 12/11 as traded.
    index = rebuilt["series"]["index"]
    assert index[0] == 90.0 and index[-2:] == scanned["series"]["index"][-2:]
    assert np.allclose([index[2] / index[1], index[3] / index[2]], [1.1, 12 / 11], atol=1e-3)

    lab.backfill_market(market, root, config, archive, replace=True)
    rebuilt = lab.read_history("hang-seng", root)
    assert rebuilt["dates"][0] == "2026-12-15"
    assert rebuilt["series"]["cloud.1D.bull"][-2:] == scanned["series"]["cloud.1D.bull"][-2:]


def test_rebuilt_sessions_match_the_measures_of_each_session_alone():
    rng = np.random.default_rng(3)
    dates = [d.strftime("%Y-%m-%d") for d in pd.bdate_range("2025-01-01", periods=300)]
    prices = pd.DataFrame(
        50 * np.exp(np.cumsum(rng.normal(0, 0.02, (300, 6)), axis=0)),
        index=dates, columns=list("ABCDEF"),
    )
    prices.iloc[:200, 0] = np.nan  # listed later
    prices.iloc[250:255, 1] = np.nan  # a gap
    prices.iloc[270, 2] *= 10  # a data error
    sessions = [*dates[150:], "2030-01-01"]  # the last one has no prices of its own
    history = {"dates": sessions, "series": {"risk.vol": [9.9] * len(sessions)}}

    assert lab.rebuild_from_prices(history, prices) == len(sessions)

    level = 100.0
    for i, date in enumerate(sessions):
        known = prices.loc[prices.index <= date]
        if 0 < i < len(sessions) - 1:
            level *= 1 + lab.equal_weight_return(known.iloc[-2], known.iloc[-1])
        assert history["series"]["index"][i] == pytest.approx(level, abs=0.002)
        for key, value in lab.risk_metrics(known.tail(lab.HIGH_WINDOW + 1)).items():
            assert history["series"][key][i] == value
