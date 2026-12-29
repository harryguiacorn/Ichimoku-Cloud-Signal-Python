// Starts the scan workflows on time. GitHub's own schedule starts them hours
// late or not at all, but a run requested through its API starts at once.
// See README.md in this folder.

const REPO = "harryguiacorn/Ichimoku-Cloud-Signal-Python";
const BRANCH = "master";
const TIMEOUT_MS = 20_000;

// Every start time below must be one at which a cron trigger in wrangler.jsonc
// fires. Daily and hourly scans run Monday to Friday.

// Daily scans: workflow file -> start time on the market's own clock, so they move
// with summer time. The same times as the cron-job.org jobs that they replace.
export const DAILY = {
    "daily_scan_hk.yml": { time: "16:30", zone: "Asia/Hong_Kong" },
    "daily_scan_uk.yml": { time: "16:50", zone: "Europe/London" },
    "daily_scan_us.yml": { time: "16:15", zone: "America/New_York" },
};

// Hourly scans: workflow file -> start times on the market's own clock, one after
// each hourly bar of its stocks. The day's last bar has none: the daily scan, which
// refreshes the hourly bars too, starts soon after it.
//
// Yahoo's UK and HK prices are 15 minutes late, but a scan counts a bar as closed by
// the clock. So those scans start 20 minutes after the bar's close. US stock quotes
// are real time, so 7 minutes are enough there.
export const HOURLY = {
    "hourly_scan_hk.yml": {
        times: ["10:50", "11:50", "12:20", "13:50", "14:50", "15:50"], zone: "Asia/Hong_Kong",
    },
    "hourly_scan_uk.yml": {
        times: ["09:20", "10:20", "11:20", "12:20", "13:20", "14:20", "15:20", "16:20"],
        zone: "Europe/London",
    },
    "hourly_scan_us.yml": {
        times: ["10:37", "11:37", "12:37", "13:37", "14:37", "15:37"], zone: "America/New_York",
    },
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
export const LATE_MINUTES = 4;

/** Workflow files to start by a trigger that fires at this moment. */
export function dueScans(date) {
    for (let late = 0; late <= LATE_MINUTES; late++) {
        const scans = scansAt(new Date(date.getTime() - late * 60_000));
        if (scans.length) return scans;
    }
    return [];
}

/** Workflow files whose start time is this minute. */
function scansAt(date) {
    const weekday = date.getUTCDay(); // 0 is Sunday
    const time = date.toISOString().slice(11, 16);
    if (weekday === 0) return [];
    if (weekday === 6) return Object.keys(SATURDAY).filter(name => SATURDAY[name] === time);
    return [
        ...Object.keys(DAILY).filter(name => clockIn(DAILY[name].zone, date) === DAILY[name].time),
        ...Object.keys(HOURLY).filter(name => HOURLY[name].times.includes(clockIn(HOURLY[name].zone, date))),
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
