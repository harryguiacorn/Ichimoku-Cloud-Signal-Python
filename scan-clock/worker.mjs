// Starts the scan workflows on time. GitHub's own schedule starts them hours
// late or not at all, but a run requested through its API starts at once.
// See README.md in this folder.

const REPO = "harryguiacorn/Ichimoku-Cloud-Signal-Python";
const BRANCH = "master";
const TIMEOUT_MS = 20_000;

// Workflow file -> start times, UTC, Monday to Friday. Every time must be one
// at which the cron trigger in wrangler.jsonc fires (minute 20, 37 or 50).
//
// Yahoo's UK and HK prices are 15 minutes late and its futures 10, but a scan
// counts a bar as closed by the clock. So UK and HK scans start 20 minutes after
// the bar's close, and so does the last US one: a futures bar ends with it. The
// other US scans need 7: stock quotes are real time, and futures close on the hour.
export const SCHEDULE = {
    "hourly_scan_hk.yml": ["02:50", "03:50", "04:20", "06:20", "07:20", "08:20"],
    "daily_scan_hk.yml": ["08:37"],
    "hourly_scan_uk.yml": [
        "08:20", "09:20", "10:20", "11:20", "12:20", "13:20", "14:20", "15:20", "16:20", "16:50",
    ],
    "daily_scan_uk.yml": ["17:37"],
    "hourly_scan_us.yml": ["14:37", "15:37", "16:37", "17:37", "18:37", "19:37", "20:37", "21:20"],
    "daily_scan_us.yml": ["21:37"],
};

/** Workflow files to start at this moment. */
export function dueScans(date) {
    const weekday = date.getUTCDay(); // 0 is Sunday
    if (weekday === 0 || weekday === 6) return [];
    const time = date.toISOString().slice(11, 16);
    return Object.keys(SCHEDULE).filter(workflow => SCHEDULE[workflow].includes(time));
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
