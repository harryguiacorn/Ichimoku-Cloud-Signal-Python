/* "Find setups" on the screener page: symbol search and presets over the
   Cloud scores of every market.

   The scan CSVs load on the first search or preset, not with the page.
   Load it after site.js, watchlist.js and scan-data.js, then call
   Screener.start(groups) with the groups of scans/markets.json.
   The view is kept in the address: ?q=, preset= and market=. */
(() => {
    "use strict";

    const PAGE_SIZE = 25;
    const SCORE_COLUMN = /^(\w+) Cloud Score$/;

    /* ---------- data ---------- */
    /** Markets to search. The per-sector pages repeat S&P 500 companies. */
    const marketsToSearch = groups => groups.flatMap(group => group.items)
        .filter(market => !/^SPDR_ETF-/.test(market.cloud));

    /** One row per symbol; a symbol listed in several markets links to each. */
    const buildRows = sources => {
        const rows = new Map();
        sources.forEach(({ market, columns, records }) => {
            const timeframes = columns.map(name => name.match(SCORE_COLUMN)).filter(Boolean);
            records.forEach(record => {
                if (record.Symbol === null || record.Symbol === undefined) return;
                const symbol = String(record.Symbol);
                const known = rows.get(symbol);
                if (known) { known.markets.push(market); return; }
                rows.set(symbol, {
                    symbol,
                    name: String(record.Name ?? ""),
                    scores: Object.fromEntries(timeframes.map(([column, timeframe]) => [timeframe, record[column]])),
                    sum: record["Cloud Score Sum"],
                    markets: [market]
                });
            });
        });
        return [...rows.values()];
    };

    /** The longest timeframe: monthly, or 15 days for Kraken. */
    const longest = scores => ("1M" in scores ? "1M" : "15D" in scores ? "15D" : null);

    /* ---------- presets ---------- */
    const above = value => typeof value === "number" && value > 0;
    const below = value => typeof value === "number" && value < 0;
    const every = (scores, test) => Object.values(scores).length > 0 && Object.values(scores).every(test);

    const PRESETS = [
        {
            id: "breakouts", label: "Fresh breakouts",
            // The same rule as "Fresh breakouts" on the home page.
            hint: "Crossed above the daily cloud on the last session, with the weekly chart already above.",
            match: s => s["1D"] === 1 && above(s["1W"]),
            order: (a, b) => b.sum - a.sum
        },
        {
            id: "breakdowns", label: "Fresh breakdowns",
            hint: "Crossed below the daily cloud on the last session, with the weekly chart already below.",
            match: s => s["1D"] === -1 && below(s["1W"]),
            order: (a, b) => a.sum - b.sum
        },
        {
            id: "bullish", label: "All timeframes bullish",
            hint: "Above the cloud on every timeframe.",
            match: s => every(s, above),
            order: (a, b) => b.sum - a.sum
        },
        {
            id: "bearish", label: "All timeframes bearish",
            hint: "Below the cloud on every timeframe.",
            match: s => every(s, below),
            order: (a, b) => a.sum - b.sum
        },
        {
            id: "pullbacks", label: "Pullback in an uptrend",
            hint: "Below the hourly cloud, but above it on the daily, weekly and monthly charts.",
            match: s => below(s["1H"]) && above(s["1D"]) && above(s["1W"]) && above(s[longest(s)]),
            order: (a, b) => b.sum - a.sum
        }
    ];

    /* ---------- search ---------- */
    /** How well a row matches: 0 is best, null is no match. */
    const rank = (row, query) => {
        const q = query.trim().toLowerCase();
        const symbol = row.symbol.toLowerCase();
        const name = row.name.toLowerCase();
        // "BP" means BP.L, "GC" means GC=F.
        if (!q || symbol === q || symbol.split(/[.=]/)[0] === q) return 0;
        if (symbol.startsWith(q)) return 1;
        if (name.startsWith(q)) return 2;
        if (name.includes(` ${q}`)) return 3;
        if (symbol.includes(q) || name.includes(q)) return 4;
        return null;
    };

    const search = (rows, { q = "", preset = "", market = "" } = {}) => {
        const chosen = PRESETS.find(item => item.id === preset);
        const order = chosen ? chosen.order : (a, b) => b.sum - a.sum;
        return rows
            .filter(row => !market || row.markets.some(item => item.slug === market))
            .filter(row => !chosen || chosen.match(row.scores))
            .map(row => ({ row, rank: rank(row, q) }))
            .filter(item => item.rank !== null)
            .sort((a, b) => a.rank - b.rank || order(a.row, b.row) || a.row.symbol.localeCompare(b.row.symbol))
            .map(item => item.row);
    };

    /* ---------- page ---------- */
    const el = (tag, props = {}, children = []) => {
        const node = Object.assign(document.createElement(tag), props);
        node.append(...children);
        return node;
    };

    const start = groups => {
        const markets = marketsToSearch(groups);
        const form = document.getElementById("finder-form");
        const input = document.getElementById("finder-query");
        const marketSelect = document.getElementById("finder-market");
        const presetBox = document.getElementById("finder-presets");
        const note = document.getElementById("finder-note");
        const results = document.getElementById("finder-results");
        const params = new URLSearchParams(location.search);
        const state = {
            q: params.get("q") || "",
            preset: PRESETS.some(item => item.id === params.get("preset")) ? params.get("preset") : "",
            market: markets.some(item => item.slug === params.get("market")) ? params.get("market") : ""
        };
        let limit = PAGE_SIZE;

        const fetchOnce = Site.fetchCache();
        const load = async () => {
            const settled = await Promise.allSettled(markets.map(async market => ({
                market,
                ...(await fetchOnce(`output/sum/${market.cloud}-sum-cloud-tkx-merged.csv`,
                    response => response.text().then(ScanData.parseCsv), { cache: "no-cache" }))
            })));
            const loaded = settled.filter(item => item.status === "fulfilled").map(item => item.value);
            const failed = markets.filter((market, index) => settled[index].status === "rejected");
            return { rows: buildRows(loaded), failed };
        };

        const scoreCell = (value, tag = "") => {
            const tone = above(value) ? "highlight-positive" : below(value) ? "highlight-negative" : "highlight-neutral";
            return el("td", { className: `score ${tone}` }, [
                String(value ?? "–"), ...(tag ? [el("small", { textContent: ` ${tag}` })] : [])
            ]);
        };
        const rowNode = row => {
            const long = longest(row.scores);
            return el("tr", {}, [
                el("td", { className: "finder-symbol" }, [
                    ...(window.Watchlist ? [Watchlist.starButton(row.symbol)] : []),
                    el("span", {}, [el("strong", { textContent: row.symbol }), el("small", { textContent: row.name })])
                ]),
                scoreCell(row.sum),
                ...["1H", "1D", "1W"].map(timeframe => scoreCell(row.scores[timeframe])),
                scoreCell(row.scores[long], long === "15D" ? "15D" : ""),
                el("td", { className: "finder-markets" }, row.markets.map(market => el("a", {
                    href: `${Site.page(`scans/${market.slug}/cloud`)}?${new URLSearchParams({ "f.Symbol": `=${row.symbol}` })}`,
                    textContent: market.name
                })))
            ]);
        };

        const paintControls = () => {
            presetBox.querySelectorAll("button").forEach(button =>
                button.setAttribute("aria-pressed", String(button.dataset.preset === state.preset)));
        };
        const saveState = () => {
            const next = new URLSearchParams(location.search);
            Object.entries(state).forEach(([key, value]) => (value.trim() ? next.set(key, value.trim()) : next.delete(key)));
            const query = next.toString();
            try {
                history.replaceState(null, "", `${location.pathname}${query ? `?${query}` : ""}${location.hash}`);
            } catch (error) { /* pages opened from disk may not change their address */ }
        };

        let turn = 0;
        const render = async () => {
            const mine = ++turn;
            const preset = PRESETS.find(item => item.id === state.preset);
            if (!state.q.trim() && !preset && !state.market) {
                note.textContent = "Search by symbol or name, or start from a preset.";
                results.replaceChildren();
                return;
            }
            if (!results.childElementCount) note.textContent = "Loading scores…";
            const { rows, failed } = await load();
            if (mine !== turn) return;   // a newer search is on its way

            const found = search(rows, state);
            note.replaceChildren(
                el("strong", { textContent: `${found.length.toLocaleString()} symbol${found.length === 1 ? "" : "s"}` }),
                preset ? ` · ${preset.hint}` : "",
                failed.length ? ` Could not load: ${failed.map(market => market.name).join(", ")}.` : ""
            );
            if (!found.length) { results.replaceChildren(); return; }
            const table = el("table", {}, [
                el("thead", {}, [el("tr", {}, ["Symbol", "Cloud Sum", "1H", "1D", "1W", "1M", "Open scan"]
                    .map(title => el("th", { scope: "col", textContent: title })))]),
                el("tbody", {}, found.slice(0, limit).map(rowNode))
            ]);
            const scroller = el("div", { className: "finder-table", tabIndex: 0 }, [table]);
            scroller.setAttribute("role", "region");
            scroller.setAttribute("aria-label", "Matching symbols");
            results.replaceChildren(scroller);
            if (found.length > limit) {
                results.append(el("button", {
                    type: "button", className: "finder-more",
                    textContent: `Show ${Math.min(PAGE_SIZE, found.length - limit)} more`,
                    onclick: () => { limit += PAGE_SIZE; render(); }
                }));
            }
        };
        const update = change => {
            Object.assign(state, change);
            limit = PAGE_SIZE;
            paintControls();
            saveState();
            render();
        };

        presetBox.replaceChildren(...PRESETS.map(preset => {
            const button = el("button", { type: "button", textContent: preset.label, title: preset.hint });
            button.dataset.preset = preset.id;
            button.addEventListener("click", () => update({ preset: state.preset === preset.id ? "" : preset.id }));
            return button;
        }));
        marketSelect.append(...markets.map(market => el("option", { value: market.slug, textContent: market.name })));
        input.value = state.q;
        marketSelect.value = state.market;

        let timer = 0;
        input.addEventListener("input", () => {
            clearTimeout(timer);
            timer = setTimeout(() => update({ q: input.value }), 200);
        });
        marketSelect.addEventListener("change", () => update({ market: marketSelect.value }));
        form.addEventListener("submit", event => {
            event.preventDefault();
            clearTimeout(timer);
            update({ q: input.value });
        });
        form.hidden = false;
        paintControls();
        render();
    };

    window.Screener = Object.freeze({ PRESETS, marketsToSearch, buildRows, search, start });
})();
