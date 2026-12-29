// Tests for scan-clock/worker.mjs, run with `node --test tests/js`.
// GitHub is replaced by a fake fetch, so no scan is ever started.
import { afterEach, test } from "node:test";
import assert from "node:assert/strict";
import { existsSync, readFileSync } from "node:fs";
import worker, { DAILY, EVERY_HOUR, HOURLY, LATE_MINUTES, SATURDAY, dueScans } from "../../scan-clock/worker.mjs";

const read = path => readFileSync(new URL(`../../${path}`, import.meta.url), "utf8");
const workflowPath = name => `.github/workflows/${name}`;
const config = JSON.parse(read("scan-clock/wrangler.jsonc").replace(/^\s*\/\/.*$/gm, ""));

/** "20,37 2-4 ..." -> ["02:20", "02:37", ...] (lists, ranges and * for hours). */
const cronTimes = cron => {
    const expand = field => (field === "*" ? "0-23" : field).split(",").flatMap(part => {
        const [from, to = from] = part.split("-").map(Number);
        return Array.from({ length: to - from + 1 }, (_, i) => from + i);
    });
    const [minutes, hours] = cron.split(" ").map((field, i) => (i < 2 ? expand(field) : field));
    const two = n => String(n).padStart(2, "0");
    return hours.flatMap(h => minutes.map(m => `${two(h)}:${two(m)}`));
};
// Also reads the times of a timer that is commented out.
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

// When Yahoo's hourly stock bars close, on the market's own clock.
const BAR_CLOSES = {
    "hourly_scan_hk.yml": ["10:30", "11:30", "12:00", "13:30", "14:30", "15:30", "16:00"],
    "hourly_scan_uk.yml": [
        "09:00", "10:00", "11:00", "12:00", "13:00", "14:00", "15:00", "16:00", "16:30",
    ],
    "hourly_scan_us.yml": ["10:30", "11:30", "12:30", "13:30", "14:30", "15:30", "16:00"],
};
const WAIT = { "hourly_scan_hk.yml": 16, "hourly_scan_uk.yml": 16, "hourly_scan_us.yml": 1 };
// Winter, summer, and the weeks when only London or only New York has changed its clocks.
const DAYS = [MONDAY, "2026-10-22", "2026-10-28", "2027-03-17"];
const localTime = (date, zone) => date.toLocaleTimeString("en-GB", {
    timeZone: zone, hour: "2-digit", minute: "2-digit",
});
/** Local times at which the cron trigger starts a workflow on a day. */
const startsOn = (day, name, zone) => cronTimes(config.triggers.crons[0]).sort()
    .map(time => at(time, day)).filter(date => dueScans(date).includes(name))
    .map(date => localTime(date, zone));

test("an hourly scan follows every bar but the last, all year on the market's clock", () => {
    for (const [name, closes] of Object.entries(BAR_CLOSES)) {
        for (const day of DAYS) {
            const starts = startsOn(day, name, HOURLY[name].zone);
            assert.deepEqual(starts, HOURLY[name].times, `${name} ${day}`);
            const waits = starts.map((time, i) => minutesOf(time) - minutesOf(closes[i]));
            assert.deepEqual(waits, Array(closes.length - 1).fill(WAIT[name]), `${name} ${day}`);
        }
    }
});

test("the daily scan waits for the closing auction and the price delay", () => {
    // Minutes after the close at which Yahoo has the auction's price: it ends by
    // 16:10 in Hong Kong and 16:35 in London, and shows 15 minutes later. In New York
    // the scan itself leaves the day's bar out until 16:10 (CLOSING_AUCTION).
    const ready = { "hourly_scan_hk.yml": 25, "hourly_scan_uk.yml": 20, "hourly_scan_us.yml": 10 };
    for (const [name, closes] of Object.entries(BAR_CLOSES)) {
        const daily = DAILY[name.replace("hourly", "daily")];
        assert.equal(daily.zone, HOURLY[name].zone);
        const wait = minutesOf(daily.time) - minutesOf(closes.at(-1));
        assert.ok(wait >= ready[name] && wait <= ready[name] + 1, `${name}: ${wait}`);
    }
});

test("GitHub's own timers are off for every scan that the Worker starts", () => {
    const timer = /^ {2}schedule:\n {4}- cron:/m;
    for (const name of [...Object.keys(DAILY), ...Object.keys(HOURLY), ...Object.keys(EVERY_HOUR), ...Object.keys(SATURDAY)]) {
        assert.doesNotMatch(read(workflowPath(name)), /^\s*(schedule:|- cron:)/m, name);
        // Uncommenting the lines turns the timer back on.
        assert.match(read(workflowPath(name)).replace(/^ {2}# (?=schedule:| {2}- cron:)/gm, "  "), timer, name);
    }
});

test("GitHub's paused hourly timers cover every bar in winter and summer", () => {
    for (const [name, closes] of Object.entries(BAR_CLOSES)) {
        for (const day of DAYS) {
            const starts = githubTimes(name).map(time => localTime(at(time, day), HOURLY[name].zone));
            for (const close of closes) {
                const waits = starts.map(time => minutesOf(time) - minutesOf(close));
                assert.ok(waits.some(wait => wait >= 7 && wait <= 37), `${name} ${day} ${close}`);
            }
        }
    }
});

test("daily scans start at the same local time in winter and summer", () => {
    const times = cronTimes(config.triggers.crons[0]);
    const starts = day => Object.keys(DAILY).map(name =>
        times.filter(time => dueScans(at(time, day)).includes(name)).join());
    assert.deepEqual(starts("2026-12-21"), ["08:26", "16:51", "21:10"]);
    assert.deepEqual(starts("2026-10-22"), ["08:26", "15:51", "20:10"]);
    // London has changed its clocks, New York not yet.
    assert.deepEqual(starts("2026-10-28"), ["08:26", "16:51", "20:10"]);
});

test("every scheduled workflow exists and can be started by request", () => {
    for (const name of [...Object.keys(DAILY), ...Object.keys(HOURLY), ...Object.keys(EVERY_HOUR), ...Object.keys(SATURDAY)]) {
        assert.ok(existsSync(new URL(`../../${workflowPath(name)}`, import.meta.url)), name);
        assert.match(read(workflowPath(name)), /^ {2}workflow_dispatch:/m, name);
    }
});

test("the cron trigger fires every hour of every day, and on Saturday morning", () => {
    const [cron, saturday, ...others] = config.triggers.crons;
    assert.equal(saturday, "0 5 * * SAT");
    assert.deepEqual(others, []);
    assert.ok(cron.endsWith(" * * * *"));
    assert.equal(cronTimes(cron).length, 24 * 7);
});

const FX = "hourly_scan_fx.yml";
const isStockHourly = name => name.startsWith("hourly") && name !== FX;

test("a weekday starts 20 stock hourly and 3 daily scans all year, a weekend day none", () => {
    const times = cronTimes(config.triggers.crons[0]);
    const count = day => times.flatMap(time => dueScans(at(time, day)));
    for (const day of DAYS) {
        const started = count(day);
        assert.equal(started.filter(isStockHourly).length, 20, day);
        assert.equal(started.filter(name => name.startsWith("daily")).length, 3, day);
    }
    for (const day of ["2027-01-02", "2027-01-03"]) {
        assert.deepEqual(count(day).filter(name => name !== FX && name !== "full_refresh.yml"), [], day);
    }
});

test("the FX and crypto scan starts 5 minutes after every hour, every day of the week", () => {
    assert.deepEqual(EVERY_HOUR, { [FX]: "05" });
    const times = config.triggers.crons.flatMap(cronTimes);
    for (const day of ["2027-01-03", MONDAY, "2027-01-05", "2027-01-06", "2027-01-07", "2027-01-08", "2027-01-02"]) {
        const starts = [...new Set(times)].sort().filter(time => dueScans(at(time, day)).includes(FX));
        assert.equal(starts.length, 24, day);
        assert.ok(starts.every(time => time.endsWith(":05")), day);
    }
});

test("Oanda and Kraken refresh hourly in the FX scan only, with their 4H bars", () => {
    const fx = read(workflowPath(FX));
    assert.match(fx, /^ {6}markets: Oanda Kraken$/m);
    assert.match(fx, /^ {6}timeframes: 1h 4h$/m);
    assert.match(fx, /^ {6}cache_scope: uk$/m);
    for (const name of Object.keys(HOURLY)) {
        assert.doesNotMatch(read(workflowPath(name)), /\b(Oanda|Kraken)\b/, name);
    }
});

test("Saturday starts the full refresh once, at its workflow's own time", () => {
    const times = config.triggers.crons.flatMap(cronTimes);
    const started = times.filter(time => dueScans(at(time, "2027-01-02")).includes("full_refresh.yml"));
    assert.deepEqual(started, githubTimes("full_refresh.yml"));
    assert.deepEqual(dueScans(at("05:00", "2027-01-02")), ["full_refresh.yml"]);
    assert.deepEqual(dueScans(at("05:00")), []);
    assert.deepEqual(dueScans(at("05:00", "2027-01-03")), []);
});

test("a trigger that fires late still starts its own scans, and only once", () => {
    // Every trigger time, Saturday's too, across midnight.
    const slots = [...new Set(config.triggers.crons.flatMap(cronTimes))].sort();
    const gaps = slots.map((time, i) => (minutesOf(slots[(i + 1) % slots.length]) - minutesOf(time) + 1440) % 1440);
    assert.ok(Math.min(...gaps) > LATE_MINUTES);

    for (const day of [...DAYS, "2027-01-02", "2027-01-03"]) {
        for (const time of slots) {
            const onTime = dueScans(at(time, day));
            for (const seconds of [1, 56, 60, 3 * 60, 3 * 60 + 59]) {
                const fired = new Date(at(time, day).getTime() + seconds * 1000);
                assert.deepEqual(dueScans(fired), onTime, `${day} ${time} + ${seconds} s`);
            }
        }
    }
    assert.deepEqual(dueScans(new Date("2027-01-04T02:47:03Z")), ["hourly_scan_hk.yml"]);
    assert.deepEqual(dueScans(at("02:50")), []);
    assert.deepEqual(dueScans(at("05:03", "2027-01-02")), ["full_refresh.yml"]);
});

test("it is deployed live, without a public address", () => {
    assert.equal(config.vars.DRY_RUN, "false");
    assert.equal(config.workers_dev, false);
    assert.equal(config.preview_urls, false);
});

test("a dry run logs the due scans and calls nothing", async () => {
    for (const DRY_RUN of ["true", undefined, "", "False", "no"]) {
        const calls = fakeGitHub();
        const lines = captureLog();
        await run("16:51", { DRY_RUN, GITHUB_TOKEN: "secret" });
        assert.equal(calls.length, 0);
        assert.equal(lines.length, 1);
        assert.match(lines[0], /Dry run: daily_scan_uk\.yml/);
    }
});

test("a live run asks GitHub to start each due scan on master", async () => {
    const calls = fakeGitHub();
    const lines = captureLog();
    await run("16:51", { DRY_RUN: "false", GITHUB_TOKEN: "secret" });
    assert.deepEqual(calls.map(c => c.workflow), ["daily_scan_uk.yml"]);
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
    await run("05:16", { DRY_RUN: "false", GITHUB_TOKEN: "secret" });
    assert.equal(calls.length, 0);
});

test("one refused scan does not stop the next, and the run fails", async t => {
    // No two scans share a start time today, so add one for this test.
    const { times } = HOURLY["hourly_scan_uk.yml"];
    times.push("16:51");
    t.after(() => times.pop());
    const calls = fakeGitHub(n => (n === 1 ? { ok: false, status: 401 } : { ok: true, status: 200 }));
    captureLog();
    await assert.rejects(run("16:51", { DRY_RUN: "false", GITHUB_TOKEN: "secret" }), error => {
        assert.match(error.message, /daily_scan_uk\.yml: GitHub answered 401/);
        assert.ok(!error.message.includes("hourly_scan_uk") && !error.message.includes("secret"));
        return true;
    });
    assert.equal(calls.length, 2);
});

test("a missing token fails without calling GitHub", async () => {
    const calls = fakeGitHub();
    await assert.rejects(run("21:10", { DRY_RUN: "false" }), /GITHUB_TOKEN secret is not set/);
    assert.equal(calls.length, 0);
});
