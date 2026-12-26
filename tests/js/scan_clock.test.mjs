// Tests for scan-clock/worker.mjs, run with `node --test tests/js`.
// GitHub is replaced by a fake fetch, so no scan is ever started.
import { afterEach, test } from "node:test";
import assert from "node:assert/strict";
import { existsSync, readFileSync } from "node:fs";
import worker, { SCHEDULE, dueScans } from "../../scan-clock/worker.mjs";

const read = path => readFileSync(new URL(`../../${path}`, import.meta.url), "utf8");
const workflowPath = name => `.github/workflows/${name}`;
const config = JSON.parse(read("scan-clock/wrangler.jsonc").replace(/^\s*\/\/.*$/gm, ""));

/** "20,37 2-4 ..." -> ["02:20", "02:37", ...] (lists and ranges only). */
const cronTimes = cron => {
    const expand = field => field.split(",").flatMap(part => {
        const [from, to = from] = part.split("-").map(Number);
        return Array.from({ length: to - from + 1 }, (_, i) => from + i);
    });
    const [minutes, hours] = cron.split(" ").map((field, i) => (i < 2 ? expand(field) : field));
    const two = n => String(n).padStart(2, "0");
    return hours.flatMap(h => minutes.map(m => `${two(h)}:${two(m)}`));
};
const githubTimes = name =>
    [...read(workflowPath(name)).matchAll(/- cron: '([^']+)'/g)].flatMap(m => cronTimes(m[1])).sort();
const minutesOf = time => Number(time.slice(0, 2)) * 60 + Number(time.slice(3));

const MONDAY = "2027-01-04";
const at = (time, day = MONDAY) => new Date(`${day}T${time}:00Z`);
const run = (time, env) => worker.scheduled({ scheduledTime: at(time).getTime() }, env);

const realFetch = globalThis.fetch;
const realLog = console.log;
afterEach(() => {
    globalThis.fetch = realFetch;
    console.log = realLog;
});
const fakeGitHub = (answer = () => ({ ok: true, status: 200 })) => {
    const calls = [];
    globalThis.fetch = async (url, options) => {
        calls.push({ url, options, workflow: url.split("/").at(-2) });
        return answer(calls.length);
    };
    return calls;
};
const captureLog = () => {
    const lines = [];
    console.log = line => lines.push(line);
    return lines;
};

test("hourly scans wait for Yahoo's delayed prices after each bar's close", () => {
    // The workflows' own times are 7 minutes after each close.
    const closes = name => githubTimes(name).map(time => minutesOf(time) - 7);
    const waits = name => {
        const starts = SCHEDULE[name].map(minutesOf).sort((a, b) => a - b);
        assert.equal(starts.length, closes(name).length, name);
        return closes(name).map((close, i) => starts[i] - close);
    };
    assert.deepEqual(waits("hourly_scan_hk.yml"), Array(6).fill(20));
    assert.deepEqual(waits("hourly_scan_uk.yml"), Array(10).fill(20));
    // Only the last US bar closes on the hour, together with a futures bar.
    assert.deepEqual(waits("hourly_scan_us.yml"), [...Array(7).fill(7), 20]);
});

test("daily scans start within half an hour after their workflow's time", () => {
    for (const region of ["hk", "uk", "us"]) {
        const name = `daily_scan_${region}.yml`;
        assert.equal(SCHEDULE[name].length, 1);
        const [planned] = githubTimes(name);
        const delay = minutesOf(SCHEDULE[name][0]) - minutesOf(planned);
        assert.ok(delay >= 0 && delay < 30, `${name}: ${delay} minutes`);
    }
});

test("every scheduled workflow exists and can be started by request", () => {
    for (const name of Object.keys(SCHEDULE)) {
        assert.ok(existsSync(new URL(`../../${workflowPath(name)}`, import.meta.url)), name);
        assert.match(read(workflowPath(name)), /^ {2}workflow_dispatch:/m, name);
    }
});

test("the cron trigger fires at every scheduled time, on weekdays", () => {
    const [cron, ...others] = config.triggers.crons;
    assert.deepEqual(others, []);
    assert.ok(cron.endsWith(" * * MON-FRI"));
    const fires = new Set(cronTimes(cron));
    for (const time of Object.values(SCHEDULE).flat()) assert.ok(fires.has(time), time);
});

test("a weekday starts 24 hourly and 3 daily scans, a weekend none", () => {
    const times = cronTimes(config.triggers.crons[0]);
    const count = day => times.flatMap(time => dueScans(at(time, day)));
    const started = count(MONDAY);
    assert.equal(started.filter(name => name.startsWith("hourly")).length, 24);
    assert.equal(started.filter(name => name.startsWith("daily")).length, 3);
    assert.deepEqual(count("2027-01-02"), []);
    assert.deepEqual(count("2027-01-03"), []);
});

test("it is deployed as a dry run without a public address", () => {
    assert.equal(config.vars.DRY_RUN, "true");
    assert.equal(config.workers_dev, false);
    assert.equal(config.preview_urls, false);
});

test("a dry run logs the due scans and calls nothing", async () => {
    for (const DRY_RUN of ["true", undefined, "", "False", "no"]) {
        const calls = fakeGitHub();
        const lines = captureLog();
        await run("17:37", { DRY_RUN, GITHUB_TOKEN: "secret" });
        assert.equal(calls.length, 0);
        assert.equal(lines.length, 2);
        assert.match(lines[0], /Dry run: daily_scan_uk\.yml/);
    }
});

test("a live run asks GitHub to start each due scan on master", async () => {
    const calls = fakeGitHub();
    const lines = captureLog();
    await run("17:37", { DRY_RUN: "false", GITHUB_TOKEN: "secret" });
    assert.deepEqual(calls.map(c => c.workflow), ["daily_scan_uk.yml", "hourly_scan_us.yml"]);
    const { url, options } = calls[0];
    assert.equal(
        url,
        "https://api.github.com/repos/harryguiacorn/Ichimoku-Cloud-Signal-Python/actions/workflows/daily_scan_uk.yml/dispatches",
    );
    assert.equal(options.method, "POST");
    assert.equal(options.headers.Authorization, "Bearer secret");
    assert.deepEqual(JSON.parse(options.body), { ref: "master" });
    assert.ok(!lines.join().includes("secret"));
});

test("nothing is sent when no scan is due", async () => {
    const calls = fakeGitHub();
    await run("05:20", { DRY_RUN: "false", GITHUB_TOKEN: "secret" });
    assert.equal(calls.length, 0);
});

test("one refused scan does not stop the next, and the run fails", async () => {
    const calls = fakeGitHub(n => (n === 1 ? { ok: false, status: 401 } : { ok: true, status: 200 }));
    captureLog();
    await assert.rejects(run("17:37", { DRY_RUN: "false", GITHUB_TOKEN: "secret" }), error => {
        assert.match(error.message, /daily_scan_uk\.yml: GitHub answered 401/);
        assert.ok(!error.message.includes("hourly_scan_us") && !error.message.includes("secret"));
        return true;
    });
    assert.equal(calls.length, 2);
});

test("a missing token fails without calling GitHub", async () => {
    const calls = fakeGitHub();
    await assert.rejects(run("21:37", { DRY_RUN: "false" }), /GITHUB_TOKEN secret is not set/);
    assert.equal(calls.length, 0);
});
