// Starts the scan workflows on time. GitHub's own schedule starts them hours
// late or not at all, but a run requested through its API starts at once.
// See README.md in this folder.

const REPO = "harryguiacorn/Ichimoku-Cloud-Signal-Python";
const BRANCH = "master";
const TIMEOUT_MS = 20_000;

// Every start time below must be one at which a cron trigger in wrangler.jsonc
// fires. Daily and stock hourly scans run Monday to Friday.

// When the times below took effect, UTC. The admin's scan log (assets/scan-log.mjs)
// compares only later runs with them. Change it with every change to a time.
export const TIMETABLE_SINCE = "2026-12-29T17:00:00Z";

// Daily scans: workflow file -> start time on the market's own clock, so they move
// with summer time. A daily bar has its final price after the closing auction, and the
// scan takes it as closed only 10 minutes after the close: an earlier scan would leave
// the day's bar out. HK and UK prices reach Yahoo another 15 minutes later.
export const DAILY = {
    "daily_scan_hk.yml": { time: "16:26", zone: "Asia/Hong_Kong" },
    "daily_scan_uk.yml": { time: "16:51", zone: "Europe/London" },
    "daily_scan_us.yml": { time: "16:10", zone: "America/New_York" },
};

// Hourly scans: workflow file -> start times on the market's own clock, one after
// each hourly bar of its stocks. The day's last bar has none: the daily scan, which
// refreshes the hourly bars too, starts soon after it.
//
// A scan counts a bar as closed by the clock, so it must not start before Yahoo has
// all of the bar's prices. US stocks are real time: 1 minute after the close. HK
// and UK prices are 15 minutes late: 16 minutes after it. (Yahoo's help page says 20
// for the UK, but its data says 15, and so did a measurement in December 2026.)
export const HOURLY = {
    "hourly_scan_hk.yml": {
        times: ["10:46", "11:46", "12:16", "13:46", "14:46", "15:46"], zone: "Asia/Hong_Kong",
    },
    "hourly_scan_uk.yml": {
        times: ["09:16", "10:16", "11:16", "12:16", "13:16", "14:16", "15:16", "16:16"],
        zone: "Europe/London",
    },
    "hourly_scan_us.yml": {
        times: ["10:31", "11:31", "12:31", "13:31", "14:31", "15:31"], zone: "America/New_York",
    },
};

// Every hour, every day: workflow file -> minute past the hour (UTC). Oanda and
// Kraken give real-time prices, so an hourly bar is final when it closes on the
// hour; the scan starts a few minutes later. Kraken trades every day; Oanda from
// Sunday to Friday evening, New York time, and a run with no new bar commits
// nothing, so the scan simply runs every hour.
export const EVERY_HOUR = {
    "hourly_scan_fx.yml": "05",
};

// Saturday: workflow file -> start time, UTC. Every market but crypto is closed.
export const SATURDAY = {
    "full_refresh.yml": "05:00",
};

/** "16:50" on the clock of a time zone. */
const clockIn = (zone, date) => new Intl.DateTimeFormat("en-GB", {
    timeZone: zone, hour: "2-digit", minute: "2-digit", hourCycle: "h23",
}).format(date);

// Cloudflare fires the trigger up to a minute after its time, and nothing promises
// that it is never later. A late firing still starts its scans. This must stay below
// the 5 minutes between two firings, or the second would start them again.
export const LATE_MINUTES = 3;

/** Workflow files to start by a trigger that fires at this moment. */
export function dueScans(date) {
    for (let late = 0; late <= LATE_MINUTES; late++) {
        const scans = scansAt(new Date(date.getTime() - late * 60_000));
        if (scans.length) return scans;
    }
    return [];
}

/** Workflow files whose start time is this minute. */
export function scansAt(date) {
    const weekday = date.getUTCDay(); // 0 is Sunday
    const time = date.toISOString().slice(11, 16);
    const always = Object.keys(EVERY_HOUR).filter(name => EVERY_HOUR[name] === time.slice(3));
    if (weekday === 0) return always;
    if (weekday === 6) return [...Object.keys(SATURDAY).filter(name => SATURDAY[name] === time), ...always];
    return [
        ...Object.keys(DAILY).filter(name => clockIn(DAILY[name].zone, date) === DAILY[name].time),
        ...Object.keys(HOURLY).filter(name => HOURLY[name].times.includes(clockIn(HOURLY[name].zone, date))),
        ...always,
    ];
}

/** Ask GitHub to start one workflow. Throws when it does not accept. */
async function startScan(workflow, token) {
    const reply = await fetch(
        `https://api.github.com/repos/${REPO}/actions/workflows/${workflow}/dispatches`,
        {
            method: "POST",
            headers: {
                Authorization: `Bearer ${token}`,
                Accept: "application/vnd.github+json",
                "User-Agent": "scan-clock",
            },
            body: JSON.stringify({ ref: BRANCH }),
            signal: AbortSignal.timeout(TIMEOUT_MS),
        },
    );
    if (!reply.ok) throw new Error(`GitHub answered ${reply.status}`);
}

export default {
    async scheduled(event, env) {
        const date = new Date(event.scheduledTime);
        // Only the exact value "false" goes live, so a missing or mistyped
        // setting never starts a scan.
        const dryRun = env.DRY_RUN !== "false";
        const failures = [];
        for (const workflow of dueScans(date)) {
            if (dryRun) {
                console.log(`Dry run: ${workflow} is due at ${date.toISOString()}`);
                continue;
            }
            try {
                if (!env.GITHUB_TOKEN) throw new Error("the GITHUB_TOKEN secret is not set");
                await startScan(workflow, env.GITHUB_TOKEN);
                console.log(`Started ${workflow}`);
            } catch (error) {
                failures.push(`${workflow}: ${error.message}`);
            }
        }
        // Marks this run as failed in Cloudflare. There is no retry: the next
        // hourly scan also picks up the bars that this one would have.
        if (failures.length) throw new Error(`Not started: ${failures.join("; ")}`);
    },
};
