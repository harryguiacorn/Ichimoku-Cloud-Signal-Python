// The admin's scan log on status.html: when the scan-clock Worker called GitHub
// Actions, how long each run took, and when its pages were live. status.html
// loads it only for an admin (Auth.isAdmin). It holds no secrets: all of it is
// read from GitHub's public API, without a token, and from status/runs.json.
import { DAILY, EVERY_HOUR, HOURLY, SATURDAY, TIMETABLE_SINCE, dueScans, scansAt } from "../scan-clock/worker.mjs";

const API = "https://api.github.com/repos/harryguiacorn/Ichimoku-Cloud-Signal-Python";
const MINUTE = 60_000;
const DAYS_SHOWN = 7; // status/runs.json keeps about ten
const MISSED_AFTER = 10 * MINUTE; // before that a call may still be on its way
// The scans push here, each time replacing the branch's only commit. GitHub's
// activity list still has every push. Older scans committed to master.
const SITE_REF = "refs/heads/site";
const PUSH_PAGES = 6; // of 100 pushes: about a week
const PUBLISHED_WITHIN = 30 * MINUTE;
const LIVE_KEY = "site.scanlog.live";
const LIVE_KEPT = 300;

const TIMED = [...Object.values(DAILY).map(d => d.time), ...Object.values(HOURLY).flatMap(h => h.times), ...Object.values(SATURDAY),
    ...Object.values(EVERY_HOUR).map(minute => `00:${minute}`)];
// Every zone used is a whole number of hours from UTC, so the minutes are the same there.
const MINUTES = [...new Set(TIMED.map(time => Number(time.slice(3))))].sort((a, b) => a - b);
const WORKFLOWS = new Set([...Object.keys(DAILY), ...Object.keys(HOURLY), ...Object.keys(SATURDAY), ...Object.keys(EVERY_HOUR)]);

/** "hourly_scan_uk.yml" -> "UK hourly" */
export const scanName = file => {
    const match = file.match(/^(hourly|daily)_scan_(\w+)\.yml$/);
    return match ? `${match[2].toUpperCase()} ${match[1]}` : "Full refresh";
};

/** Every start in the Worker's timetable from one time up to another: [{ workflow, due }]. */
export function timetable(from, to) {
    const slots = [];
    const hour = new Date(from);
    hour.setUTCMinutes(0, 0, 0);
    for (let start = hour.getTime(); start < to; start += 60 * MINUTE) {
        for (const minute of MINUTES) {
            const due = start + minute * MINUTE;
            if (due < from || due >= to) continue;
            for (const workflow of scansAt(new Date(due))) slots.push({ workflow, due });
        }
    }
    return slots;
}

/** What started a run. A request at a time in the timetable came from the Worker. */
export function startedBy(workflow, event, called, since = Date.parse(TIMETABLE_SINCE)) {
    if (event === "schedule") return "GitHub timer";
    if (called < since) return "Worker or by hand"; // an earlier timetable
    return dueScans(new Date(called)).includes(workflow) ? "Worker" : "By hand";
}

/**
 * One row per run, and one per start in the timetable that has no run, newest first.
 * runs, commits, pushes (to the site branch): from GitHub's API. history: the runs of status/runs.json.
 */
export function buildRows({ runs, commits, pushes = [], history, from, to, now, since = Date.parse(TIMETABLE_SINCE) }) {
    const recorded = new Map(history.map(run => [run.id, run]));
    const published = commits
        .filter(commit => commit.commit.author.name === "github-actions[bot]")
        .map(commit => ({ sha: commit.sha, at: Date.parse(commit.commit.committer.date) }))
        .sort((a, b) => a.at - b.at);
    const pushed = pushes
        .filter(push => push.actor?.login === "github-actions[bot]")
        .map(push => ({ sha: push.after, at: Date.parse(push.timestamp) }))
        .sort((a, b) => a.at - b.at);
    const publishedBy = scanned =>
        pushed.find(push => push.at >= scanned && push.at < scanned + PUBLISHED_WITHIN)?.sha
        ?? published.find(commit => commit.at >= scanned)?.sha ?? null;
    const rows = runs.map(run => {
        const workflow = run.path.split("/").at(-1);
        const called = Date.parse(run.created_at);
        const done = run.status === "completed";
        // A run is in the history only when it published something. Scans run one at
        // a time, so the first commit after its scan is its own.
        const entry = recorded.get(`${run.id}-${run.run_attempt}`);
        const scanned = entry ? Date.parse(entry.finished) : NaN;
        return {
            workflow,
            called,
            by: startedBy(workflow, run.event, called, since),
            url: `https://github.com/harryguiacorn/Ichimoku-Cloud-Signal-Python/actions/runs/${Number(run.id)}`,
            state: done ? run.conclusion : run.status,
            took: done ? (Date.parse(run.updated_at) - called) / 1000 : NaN,
            scan: entry ? entry.seconds : NaN,
            waited: entry ? (Date.parse(entry.started) - called) / 1000 : NaN,
            sha: entry ? publishedBy(scanned) : null,
        };
    });
    for (const { workflow, due } of timetable(Math.max(from, since), Math.min(to, now - MISSED_AFTER))) {
        const started = rows.some(row => row.by === "Worker" && row.workflow === workflow
            && row.called >= due && row.called < due + MISSED_AFTER);
        if (!started) rows.push({ workflow, called: due, by: "Worker", state: "missed", took: NaN, scan: NaN, waited: NaN, sha: null });
    }
    return rows.sort((a, b) => b.called - a.called);
}

async function getReply(url, options) {
    const reply = await fetch(url, options);
    if (reply.status === 403 || reply.status === 429) {
        const reset = Number(reply.headers.get("x-ratelimit-reset")) * 1000;
        const until = reset ? ` Try again after ${new Date(reset).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}.` : "";
        throw new Error(`GitHub allows 60 requests an hour, and they are used up.${until}`);
    }
    if (!reply.ok) throw new Error(`GitHub could not be read (${reply.status}).`);
    return reply;
}

const getJson = async (url, options) => (await getReply(url, options)).json();

/** The pushes to the site branch since a time, newest first, 100 to a request. */
async function loadPushes(from) {
    const pushes = [];
    let url = `${API}/activity?ref=${encodeURIComponent(SITE_REF)}&per_page=100`;
    for (let page = 0; url && page < PUSH_PAGES; page++) {
        const reply = await getReply(url);
        const found = await reply.json();
        pushes.push(...found);
        if (!found.length || Date.parse(found.at(-1).timestamp) < from) break;
        url = reply.headers.get("link")?.match(/<([^>]+)>;\s*rel="next"/)?.[1];
    }
    return pushes;
}

/** The rows of one day, without the times at which the pages were live. */
export async function loadRows(from, to, now = Date.now()) {
    const iso = time => new Date(time).toISOString().slice(0, 19) + "Z";
    const created = `${iso(from)}..${iso(to - 1000)}`;
    const runsOf = event => getJson(`${API}/actions/runs?event=${event}&per_page=100&created=${created}`)
        .then(data => data.workflow_runs);
    // A run called late in the day publishes after it.
    const [requested, timed, commits, pushes, history] = await Promise.all([
        runsOf("workflow_dispatch"),
        runsOf("schedule"),
        getJson(`${API}/commits?per_page=100&since=${iso(from)}&until=${iso(to + 180 * MINUTE)}`),
        loadPushes(from),
        fetch("status/runs.json", { cache: "no-cache" }).then(reply => (reply.ok ? reply.json() : { runs: [] })),
    ]);
    const runs = [...requested, ...timed].filter(run => WORKFLOWS.has(run.path.split("/").at(-1)));
    return buildRows({ runs, commits, pushes, history: history.runs || [], from, to, now });
}

const readLive = () => {
    try { return JSON.parse(localStorage.getItem(LIVE_KEY)) || {}; } catch { return {}; }
};

/**
 * When Cloudflare Pages had a commit's pages live: ms, or null when it did not publish
 * it (yet). Costs one of GitHub's 60 requests an hour, so the answer is remembered.
 */
export async function liveTime(sha) {
    const known = readLive()[sha];
    if (known) return known;
    const { check_runs: checks } = await getJson(`${API}/commits/${sha}/check-runs?check_name=Cloudflare%20Pages`);
    const check = checks.find(c => c.app?.slug === "cloudflare-workers-and-pages" && c.conclusion === "success");
    const at = check ? Date.parse(check.completed_at) : NaN;
    if (!Number.isFinite(at)) return null;
    try {
        const kept = Object.entries({ ...readLive(), [sha]: at }).slice(-LIVE_KEPT);
        localStorage.setItem(LIVE_KEY, JSON.stringify(Object.fromEntries(kept)));
    } catch { /* storage is off or full: ask again next time */ }
    return at;
}

const STATES = {
    success: ["good", "OK"],
    failure: ["critical", "Failed"],
    timed_out: ["critical", "Timed out"],
    startup_failure: ["critical", "Failed"],
    missed: ["critical", "Not started"],
    cancelled: ["warning", "Cancelled"],
    in_progress: ["", "Running"],
};

const el = (tag, props = {}, children = []) => {
    const node = Object.assign(document.createElement(tag), props);
    node.append(...children);
    return node;
};

/** Shows the log in the section and loads today. duration: seconds -> text. */
export function mount(section, { duration }) {
    const clock = new Intl.DateTimeFormat(undefined, { hour: "2-digit", minute: "2-digit", second: "2-digit" });
    const dayName = new Intl.DateTimeFormat(undefined, { weekday: "long", day: "numeric", month: "short" });
    const picker = section.querySelector("select");
    const refresh = section.querySelector("button");
    const summary = section.querySelector("[data-summary]");
    const target = section.querySelector("[data-table]");
    const dayStart = back => {
        const day = new Date();
        day.setHours(0, 0, 0, 0);
        day.setDate(day.getDate() - back);
        return day.getTime();
    };
    picker.replaceChildren(...Array.from({ length: DAYS_SHOWN }, (_, back) => el("option", {
        value: String(back),
        textContent: back === 0 ? "Today" : back === 1 ? "Yesterday" : dayName.format(dayStart(back)),
    })));

    let latest = 0; // the newest request; an older one that ends later is dropped
    const show = async () => {
        const request = ++latest;
        const current = () => request === latest;
        const back = Number(picker.value);
        const from = dayStart(back), to = dayStart(back - 1);
        summary.textContent = "Loading…";
        target.replaceChildren();
        let rows;
        try {
            rows = await loadRows(from, to);
        } catch (error) {
            if (current()) summary.textContent = error.message;
            return;
        }
        if (!current()) return;

        const byWorker = rows.filter(row => row.by === "Worker");
        const missed = byWorker.filter(row => row.state === "missed").length;
        const next = back === 0 ? timetable(Date.now(), Date.now() + 72 * 60 * MINUTE)[0] : null;
        summary.textContent = [
            `${rows.length - missed} scans, ${byWorker.length - missed} confirmed as called by the Worker`,
            `${missed} not started`,
            next && `next: ${scanName(next.workflow)}, ${new Date(next.due).toLocaleString([], { weekday: "short", hour: "2-digit", minute: "2-digit" })}`,
        ].filter(Boolean).join(" · ");
        if (!rows.length) {
            target.replaceChildren(el("p", { className: "empty", textContent: "No scans on this day." }));
            return;
        }

        const waiting = [];
        const body = rows.map(row => {
            const [state, label] = STATES[row.state] || ["", row.state === "queued" || row.state === "pending" ? "Waiting" : String(row.state)];
            const live = el("td", { className: "num", textContent: row.sha ? "…" : "–" });
            const total = el("td", { className: "num", textContent: row.sha ? "…" : "–" });
            if (!row.sha && row.state === "success") live.textContent = "No new data";
            if (row.sha) waiting.push({ row, live, total });
            const took = el("td", { className: "num", textContent: duration(row.took) });
            if (Number.isFinite(row.scan)) took.title = `Scan: ${duration(row.scan)}, begun ${duration(row.waited)} after the call (waiting and setup)`;
            const name = scanName(row.workflow);
            return el("tr", {}, [
                el("td", {}, [row.url ? el("a", { href: row.url, rel: "noopener", textContent: name }) : name]),
                el("td", { className: "num", textContent: row.state === "missed" ? `Due ${clock.format(row.called)}` : clock.format(row.called) }),
                el("td", { className: "sub", textContent: row.by }),
                took, live, total,
                el("td", {}, [el("span", { className: `badge ${state}`, textContent: label })]),
            ]);
        });
        const head = [["Scan"], ["Called", "num"], ["Started by"], ["GitHub run", "num"], ["Page updated", "num"], ["Call to page", "num"], ["Result"]];
        target.replaceChildren(el("div", { className: "card" }, [el("table", {}, [
            el("thead", {}, [el("tr", {}, head.map(([text, className = ""]) => el("th", { scope: "col", className, textContent: text })))]),
            el("tbody", {}, body),
        ])]));

        await Promise.all(waiting.map(async ({ row, live, total }) => {
            let at = null, problem = "Cloudflare has not reported these pages as live";
            try { at = await liveTime(row.sha); } catch (error) { problem = error.message; }
            live.textContent = at ? clock.format(at) : "Unknown";
            total.textContent = at ? duration((at - row.called) / 1000) : "–";
            if (!at) live.title = problem;
        }));
    };
    picker.addEventListener("change", show);
    refresh.addEventListener("click", show);
    section.hidden = false;
    return show();
}
