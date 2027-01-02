// Tests for assets/scan-log.mjs and Auth.isAdmin, run with `node --test tests/js`.
// GitHub and Supabase are replaced by fakes.
import { afterEach, test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import vm from "node:vm";
import { buildRows, liveTime, loadRows, scanName, startedBy, timetable } from "../../assets/scan-log.mjs";
import { TIMETABLE_SINCE } from "../../scan-clock/worker.mjs";

const read = path => readFileSync(new URL(`../../${path}`, import.meta.url), "utf8");
const utc = text => Date.parse(`${text}Z`);
const FROM = utc("2027-01-04T00:00:00"), TO = utc("2027-01-05T00:00:00");

const run = (id, file, called, done, extra = {}) => ({
    id, run_attempt: 1, path: `.github/workflows/${file}`, event: "workflow_dispatch",
    created_at: `2027-01-04T${called}Z`, updated_at: `2027-01-04T${done}Z`,
    status: "completed", conclusion: "success", ...extra,
});
const commit = (sha, at, name = "github-actions[bot]") =>
    ({ sha, commit: { author: { name }, committer: { date: `2027-01-04T${at}Z` } } });
const entry = (id, started, finished, seconds) =>
    ({ id: `${id}-1`, started: `2027-01-04T${started}+00:00`, finished: `2027-01-04T${finished}+00:00`, seconds });

// The FX hourly scan starts every hour; most tests are about the other scans.
const FX = "hourly_scan_fx.yml";
const notFx = list => list.filter(item => item.workflow !== FX);

const realFetch = globalThis.fetch;
afterEach(() => {
    globalThis.fetch = realFetch;
    delete globalThis.localStorage;
});

test("the timetable lists a weekday's 23 starts, and Saturday's one", () => {
    const day = notFx(timetable(FROM, TO));
    assert.equal(day.length, 23);
    assert.deepEqual(day[0], { workflow: "hourly_scan_hk.yml", due: utc("2027-01-04T02:46:00") });
    assert.deepEqual(day.at(-1), { workflow: "daily_scan_us.yml", due: utc("2027-01-04T21:10:00") });
    assert.deepEqual(notFx(timetable(utc("2027-01-02T00:00:00"), utc("2027-01-03T00:00:00"))),
        [{ workflow: "full_refresh.yml", due: utc("2027-01-02T05:10:00") }]);
    assert.deepEqual(notFx(timetable(utc("2027-01-04T02:46:01"), utc("2027-01-04T03:46:00"))), []);
});

test("the FX hourly scan is in the timetable at one minute past every hour, every day", () => {
    for (const day of ["2027-01-04", "2027-01-02", "2027-01-03"]) {
        const fx = timetable(utc(`${day}T00:00:00`), utc(`${day}T00:00:00`) + 864e5).filter(slot => slot.workflow === FX);
        assert.equal(fx.length, 24);
        assert.equal(fx[0].due, utc(`${day}T00:01:00`));
        assert.equal(fx.at(-1).due, utc(`${day}T23:01:00`));
    }
    assert.equal(startedBy(FX, "workflow_dispatch", utc("2027-01-04T09:01:10")), "Worker");
    assert.equal(startedBy(FX, "workflow_dispatch", utc("2027-01-04T09:30:00")), "By hand");
    const rows = buildRows({
        from: FROM, to: TO, now: utc("2027-01-04T02:20:00"), commits: [], history: [],
        runs: [run(1, FX, "02:01:10", "02:07:00")],
    });
    assert.deepEqual(rows.map(row => [row.workflow, row.by, row.state]),
        [[FX, "Worker", "success"], [FX, "Worker", "missed"], [FX, "Worker", "missed"]]);
    assert.equal(scanName(FX), "FX hourly");
});

test("it tells the Worker's calls from GitHub's timer and calls by hand", () => {
    const by = (event, time, since) => startedBy("hourly_scan_uk.yml", event, utc(time), since);
    assert.equal(by("workflow_dispatch", "2027-01-04T09:16:15"), "Worker");
    assert.equal(by("workflow_dispatch", "2027-01-04T09:40:00"), "By hand");
    assert.equal(by("schedule", "2027-01-04T09:16:15"), "GitHub timer");
    // Under an earlier timetable the time says nothing.
    assert.equal(by("workflow_dispatch", "2026-12-29T09:20:15"), "Worker or by hand");
    assert.ok(Number.isFinite(Date.parse(TIMETABLE_SINCE)));
});

test("a row has the call, the run's time and the commit that published it", () => {
    const rows = buildRows({
        from: FROM, to: TO, now: utc("2027-01-04T03:55:00"),
        runs: [run(1, "hourly_scan_hk.yml", "02:46:15", "02:48:15"), run(2, "hourly_scan_hk.yml", "03:46:15", "03:48:15")],
        // Not in time order, and one of them a person's.
        commits: [commit("second", "03:48:05"), commit("mine", "02:47:50", "Someone"), commit("first", "02:48:05")],
        history: [entry(1, "02:47:00", "02:47:40", 40)],
    }).filter(row => row.workflow !== FX);
    assert.deepEqual(rows.map(row => row.called), [utc("2027-01-04T03:46:15"), utc("2027-01-04T02:46:15")]);
    const [quiet, first] = rows;
    assert.equal(first.sha, "first");
    assert.equal(first.took, 120);
    assert.equal(first.scan, 40);
    assert.equal(first.waited, 45);
    assert.equal(first.by, "Worker");
    assert.match(first.url, /\/actions\/runs\/1$/);
    // A run that found nothing new is not in the history: no commit is its own.
    assert.equal(quiet.sha, null);
});

test("a run that waited for another gets its own commit, not the earlier one", () => {
    const [waited] = buildRows({
        from: FROM, to: TO, now: utc("2027-01-04T02:55:00"),
        runs: [run(1, "hourly_scan_hk.yml", "02:46:15", "02:54:00")],
        commits: [commit("other", "02:50:00"), commit("own", "02:53:50")],
        history: [entry(1, "02:52:00", "02:53:30", 90)],
    });
    assert.equal(waited.sha, "own");
});

test("a scan published to the site branch has its push there, not a commit on master", () => {
    const push = (after, at, login = "github-actions[bot]") => ({ after, timestamp: `2027-01-04T${at}Z`, actor: { login } });
    const shas = pushes => notFx(buildRows({
        from: FROM, to: TO, now: utc("2027-01-04T02:55:00"),
        runs: [run(1, "hourly_scan_hk.yml", "02:46:15", "02:48:15")],
        commits: [commit("assets", "02:47:45")],
        pushes,
        history: [entry(1, "02:47:00", "02:47:40", 40)],
    })).map(row => row.sha);
    assert.deepEqual(shas([push("later", "02:50:00"), push("own", "02:47:50"), push("mine", "02:47:42", "Someone"), push("before", "02:40:00")]), ["own"]);
    // From before the site branch: only later pushes there.
    assert.deepEqual(shas([push("much later", "09:00:00")]), ["assets"]);
});

test("the site branch's pushes are read page by page, back to the day shown", async () => {
    const pages = [];
    globalThis.fetch = async url => {
        if (!url.includes("/activity?")) return reply(url.includes("/commits?") ? [] : { workflow_runs: [], runs: [] });
        pages.push(url);
        const timestamp = pages.length === 1 ? "2027-01-05T10:00:00Z" : "2027-01-03T10:00:00Z";
        return reply([{ after: "x", timestamp, actor: { login: "github-actions[bot]" } }], 200,
            { link: `<https://api.github.com/x/activity?page=${pages.length + 1}>; rel="next"` });
    };
    await loadRows(FROM, TO, utc("2027-01-05T11:00:00"));
    assert.equal(pages.length, 2);
    assert.match(pages[0], /ref=refs%2Fheads%2Fsite&/);
    assert.match(pages[1], /page=2$/);
});

test("a start without a run is shown as not started, once it is 10 minutes late", () => {
    const rows = now => notFx(buildRows({ from: FROM, to: TO, now: utc(now), runs: [], commits: [], history: [] }));
    assert.equal(rows("2027-01-04T02:55:00").length, 0);
    assert.deepEqual(rows("2027-01-04T02:57:00").map(row => [row.workflow, row.state]), [["hourly_scan_hk.yml", "missed"]]);
    // Before the current timetable nothing is known to be missing.
    const old = utc("2026-12-28T00:00:00");
    assert.deepEqual(buildRows({ from: old, to: old + 864e5, now: TO, runs: [], commits: [], history: [] }), []);
});

test("a run by hand does not hide a start that the Worker missed", () => {
    const rows = notFx(buildRows({
        from: FROM, to: TO, now: utc("2027-01-04T03:10:00"), commits: [], history: [],
        runs: [run(1, "hourly_scan_hk.yml", "02:52:00", "02:54:00")],
    }));
    assert.deepEqual(rows.map(row => [row.by, row.state]), [["By hand", "success"], ["Worker", "missed"]]);
});

test("a running scan has no times yet", () => {
    const [row] = buildRows({
        from: FROM, to: TO, now: utc("2027-01-04T02:47:00"), commits: [], history: [],
        runs: [run(1, "hourly_scan_hk.yml", "02:46:15", "02:46:40", { status: "in_progress", conclusion: null })],
    });
    assert.equal(row.state, "in_progress");
    assert.ok(Number.isNaN(row.took));
});

test("scans have short names", () => {
    assert.deepEqual(["hourly_scan_uk.yml", "daily_scan_hk.yml", "full_refresh.yml"].map(scanName),
        ["UK hourly", "HK daily", "Full refresh"]);
});

const reply = (body, status = 200, headers = {}) =>
    ({ ok: status < 400, status, headers: new Map(Object.entries(headers)), json: async () => body });

test("a day is read with five requests, without a token, and other workflows are left out", async () => {
    const calls = [];
    globalThis.fetch = async (url, options = {}) => {
        calls.push(url);
        assert.equal(options.headers, undefined);
        if (url.includes("event=workflow_dispatch")) return reply({ workflow_runs: [run(1, "hourly_scan_hk.yml", "02:46:15", "02:48:15")] });
        if (url.includes("event=schedule")) return reply({ workflow_runs: [run(2, "codeql.yml", "02:46:15", "02:48:15")] });
        return reply(url.includes("/commits?") || url.includes("/activity?") ? [] : { runs: [] });
    };
    const rows = await loadRows(FROM, TO, utc("2027-01-04T02:50:00"));
    assert.deepEqual(notFx(rows).map(row => row.workflow), ["hourly_scan_hk.yml"]);
    assert.equal(calls.length, 5);
    assert.ok(calls[0].includes("created=2027-01-04T00:00:00Z..2027-01-04T23:59:59Z"));
});

test("GitHub's hourly limit is explained", async () => {
    globalThis.fetch = async () => reply({}, 403, { "x-ratelimit-reset": "1799031600" });
    await assert.rejects(loadRows(FROM, TO), /60 requests an hour.*Try again after/);
});

test("the live time is Cloudflare's, and is asked for only once", async () => {
    const saved = new Map();
    globalThis.localStorage = { getItem: key => saved.get(key) ?? null, setItem: (key, value) => saved.set(key, value) };
    let calls = 0, conclusion = null;
    globalThis.fetch = async () => {
        calls++;
        return reply({ check_runs: [{ app: { slug: "cloudflare-workers-and-pages" }, conclusion, completed_at: "2027-01-04T02:48:23Z" }] });
    };
    assert.equal(await liveTime("abc"), null); // not live yet, so not remembered
    conclusion = "success";
    assert.equal(await liveTime("abc"), utc("2027-01-04T02:48:23"));
    assert.equal(await liveTime("abc"), utc("2027-01-04T02:48:23"));
    assert.equal(calls, 2);
});

test("only app_metadata.role, as Supabase itself reports it, makes an admin", async () => {
    const isAdmin = async getUser => {
        const window = {
            APEX_CONFIG: { supabaseUrl: "https://x.supabase.co", supabaseAnonKey: "k" },
            supabase: { createClient: () => ({ auth: { getUser } }) },
        };
        vm.runInNewContext(read("assets/auth.js"), { window, location: { href: "https://site.test/" }, URL });
        return window.Auth.isAdmin();
    };
    const user = fields => async () => ({ data: { user: fields }, error: null });
    assert.equal(await isAdmin(user({ app_metadata: { role: "admin" } })), true);
    assert.equal(await isAdmin(user({ app_metadata: {}, user_metadata: { role: "admin" }, role: "admin" })), false);
    assert.equal(await isAdmin(user(null)), false);
    assert.equal(await isAdmin(async () => { throw new Error("offline"); }), false);
});

test("the status page hides the log and loads it only for an admin", () => {
    const html = read("status.html");
    assert.match(html, /<section class="block" id="scan-log"[^>]* hidden>/);
    assert.match(html, /if \(window\.Site\?\.user\?\.\(\)\)[\s\S]*if \(!await window\.Auth\.isAdmin\(\)\) return;[\s\S]*import\("\.\/assets\/scan-log\.mjs"\)/);
});
