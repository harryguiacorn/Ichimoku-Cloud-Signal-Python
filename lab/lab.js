/* Shared helpers for the Lab pages: data loading, tooltip, and small SVG charts.
   Data comes from lab/data/history/<market>.json (one row per session, written by
   cloud_signal/lab.py during the daily scans) and the scan CSVs in output/sum. */

const Lab = (() => {
    // The live site serves clean URLs; opened from disk or a local server, pages need .html.
    const IS_LOCAL = location.protocol === "file:" || ["localhost", "127.0.0.1"].includes(location.hostname);
    const PAGE_EXT = IS_LOCAL ? ".html" : "";
    const ROOT = "../";
    const SVG_NS = "http://www.w3.org/2000/svg";

    const el = (tag, props = {}, children = []) => {
        const node = Object.assign(document.createElement(tag), props);
        node.append(...children.filter(child => child !== null && child !== undefined));
        return node;
    };
    const svgEl = (tag, attrs = {}, children = []) => {
        const node = document.createElementNS(SVG_NS, tag);
        Object.entries(attrs).forEach(([key, value]) => node.setAttribute(key, value));
        node.append(...children);
        return node;
    };
    const scanHref = (market, scan) => `${ROOT}scans/${market.slug}/${scan}${PAGE_EXT}`;
    const pageHref = name => (name === "index" ? `./${IS_LOCAL ? "index.html" : ""}` : `${name}${PAGE_EXT}`);

    /* ---------- data ---------- */
    const fetchOnce = Site.fetchCache();
    const loadJSON = url => fetchOnce(url, response => response.json());
    const loadText = url => fetchOnce(url, response => response.text());

    const loadMarkets = () => loadJSON(`${ROOT}scans/markets.json`);
    const loadConfig = () => loadJSON("config.json");

    // History: {market, updated, dates, get(key) -> array (null where missing), keys}
    const loadHistory = slug => loadJSON(`data/history/${encodeURIComponent(slug)}.json`).then(stored => {
        const keys = stored.keys || ["date"];
        const rows = stored.rows || [];
        const columns = new Map(keys.map((key, i) => [key, rows.map(row => row[i])]));
        const dates = columns.get("date") || [];
        return {
            market: stored.market,
            updated: stored.updated,
            dates,
            keys: keys.slice(1),
            get: key => columns.get(key) || dates.map(() => null),
            has: key => columns.has(key) && columns.get(key).some(v => v !== null)
        };
    });

    // RFC 4180 CSV -> array of row objects (names in some CSVs are quoted and contain commas).
    const parseCsv = text => {
        const rows = [];
        let row = [], field = "", quoted = false;
        for (let i = 0; i < text.length; i++) {
            const ch = text[i];
            if (quoted) {
                if (ch === '"' && text[i + 1] === '"') { field += '"'; i++; }
                else if (ch === '"') quoted = false;
                else field += ch;
            } else if (ch === '"') quoted = true;
            else if (ch === ",") { row.push(field); field = ""; }
            else if (ch === "\n" || ch === "\r") {
                if (ch === "\r" && text[i + 1] === "\n") i++;
                row.push(field); field = "";
                if (row.some(cell => cell !== "")) rows.push(row);
                row = [];
            } else field += ch;
        }
        row.push(field);
        if (row.some(cell => cell !== "")) rows.push(row);
        const [header = [], ...body] = rows;
        return body.map(cells => Object.fromEntries(header.map((name, i) => [name.trim(), cells[i]])));
    };
    const loadCsv = url => loadText(url).then(parseCsv);
    const num = value => (value === undefined || value === null || String(value).trim() === "" ? null : (Number.isFinite(+value) ? +value : null));

    /* ---------- formatting ---------- */
    const DATE_FMT = new Intl.DateTimeFormat("en-GB", { day: "numeric", month: "short", year: "numeric", timeZone: "UTC" });
    const SHORT_FMT = new Intl.DateTimeFormat("en-GB", { month: "short", year: "2-digit", timeZone: "UTC" });
    const formatDate = iso => DATE_FMT.format(new Date(`${iso}T00:00:00Z`));
    const formatMonth = iso => SHORT_FMT.format(new Date(`${iso}T00:00:00Z`));
    const UK_TIME = new Intl.DateTimeFormat("en-GB", { timeZone: "Europe/London", day: "numeric", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit" });
    const formatUpdated = iso => (iso ? `${UK_TIME.format(new Date(iso))} UK` : "");
    const signed = (value, digits = 0) => {
        if (value === null || value === undefined || !Number.isFinite(value)) return "–";
        const text = Math.abs(value).toFixed(digits);
        if (Number(text) === 0) return text;
        return value > 0 ? `+${text}` : `−${text}`;
    };
    const pct = (value, digits = 0) => (value === null || value === undefined || !Number.isFinite(value) ? "–" : `${value.toFixed(digits)}%`);
    const fixed = (value, digits = 1) => (value === null || value === undefined || !Number.isFinite(value) ? "–" : value.toFixed(digits));

    /* ---------- colour ---------- */
    const hexToRgb = hex => [1, 3, 5].map(i => parseInt(hex.slice(i, i + 2), 16));
    const mix = (a, b, t) => {
        const [ra, ga, ba] = hexToRgb(a), [rb, gb, bb] = hexToRgb(b);
        const c = (x, y) => Math.round(x + (y - x) * t).toString(16).padStart(2, "0");
        return `#${c(ra, rb)}${c(ga, gb)}${c(ba, bb)}`;
    };
    const BULL = "#2370cd", BEAR = "#d6453d";
    // The neutral midpoint follows the site theme (site.js sets data-theme).
    const mid = () => (document.documentElement.dataset.theme === "dark" ? "#2a3339" : "#efefef");
    // Diverging blue <-> gray <-> red for a % bullish value (50 = neutral).
    const divergingFill = value => {
        if (value === null || !Number.isFinite(value)) return null;
        const t = Math.max(-1, Math.min(1, (value - 50) / 50));
        return t >= 0 ? mix(mid(), BULL, t) : mix(mid(), BEAR, -t);
    };
    const luminance = hex => {
        const [r, g, b] = hexToRgb(hex).map(v => v / 255).map(v => (v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4));
        return 0.2126 * r + 0.7152 * g + 0.0722 * b;
    };
    // Black or white text, whichever contrasts more with the cell (WCAG ratio).
    // Black, not the site's #111a22: with it, mid-tone cells reach only about
    // 4.2:1 either way; with black every heat colour gets at least 4.5:1.
    const DARK_INK = "#000000";
    const inkOn = fill => {
        const l = luminance(fill);
        const onDark = (l + 0.05) / (luminance(DARK_INK) + 0.05);
        const onWhite = 1.05 / (l + 0.05);
        return onDark >= onWhite ? DARK_INK : "#ffffff";
    };
    const SERIES = ["#257de0", "#f47230", "#00b894"];

    // Colour a heatmap cell from its value, and keep it in step with the theme.
    const paintHeat = (node, value) => {
        const fill = divergingFill(value);
        node.dataset.heat = String(value);
        node.style.background = fill;
        node.style.color = inkOn(fill);
        return node;
    };
    const paintRamp = node => {
        node.dataset.heatRamp = "";
        node.style.background = `linear-gradient(90deg, ${[0, 25, 50, 75, 100].map(divergingFill).join(", ")})`;
        return node;
    };
    document.addEventListener("site:themechange", () => {
        document.querySelectorAll("[data-heat]").forEach(node => paintHeat(node, Number(node.dataset.heat)));
        document.querySelectorAll("[data-heat-ramp]").forEach(paintRamp);
    });

    /* ---------- tooltip ---------- */
    let tip;
    const tipEl = () => {
        if (!tip) {
            tip = el("div", { className: "tip", role: "tooltip", hidden: true });
            document.body.append(tip);
        }
        return tip;
    };
    // content: string or {head, rows: [{label, value, color}]}
    const showTip = (content, x, y) => {
        const node = tipEl();
        if (typeof content === "string") node.replaceChildren(content);
        else {
            node.replaceChildren(
                ...(content.head ? [el("div", { className: "tip-head", textContent: content.head })] : []),
                ...content.rows.map(row => {
                    const line = el("div", { className: "tip-row" }, [el("strong", { textContent: row.value }), ` ${row.label}`]);
                    if (row.color) line.style.setProperty("--swatch", row.color);
                    else line.classList.remove("tip-row");
                    return line;
                })
            );
        }
        node.hidden = false;
        const box = node.getBoundingClientRect();
        const left = Math.min(Math.max(8, x - box.width / 2), window.innerWidth - box.width - 8);
        const top = y - box.height - 14 < 8 ? y + 18 : y - box.height - 14;
        node.style.left = `${left}px`;
        node.style.top = `${top}px`;
    };
    const hideTip = () => { if (tip) tip.hidden = true; };
    const centerOf = node => {
        const box = node.getBoundingClientRect();
        return [box.left + box.width / 2, box.top];
    };
    // Hover + keyboard focus tooltip for one mark.
    const withTip = (node, content) => {
        node.setAttribute("tabindex", "0");
        // A label needs a role on SVG shapes; an image is what the point is.
        if (!node.hasAttribute("role")) node.setAttribute("role", "img");
        node.setAttribute("aria-label", typeof content === "string" ? content
            : [content.head, ...content.rows.map(r => `${r.label} ${r.value}`)].filter(Boolean).join(", "));
        node.addEventListener("pointermove", event => showTip(content, event.clientX, event.clientY));
        node.addEventListener("pointerleave", hideTip);
        node.addEventListener("focus", () => showTip(content, ...centerOf(node)));
        node.addEventListener("blur", hideTip);
        return node;
    };

    /** The keyboard overlay of a time chart as a slider over its bars, so a
        screen reader reads each bar's values as the arrow keys move. */
    const asSlider = (overlay, label, count) => {
        overlay.setAttribute("tabindex", "0");
        overlay.setAttribute("role", "slider");
        overlay.setAttribute("aria-label", `${label || "Chart"}. Use left and right arrow keys to read values.`);
        overlay.setAttribute("aria-valuemin", "0");
        overlay.setAttribute("aria-valuemax", String(Math.max(0, count - 1)));
        overlay.setAttribute("aria-valuenow", String(Math.max(0, count - 1)));
    };
    const sliderAt = (overlay, index, content) => {
        overlay.setAttribute("aria-valuenow", String(index));
        overlay.setAttribute("aria-valuetext", [content.head, ...content.rows.map(r => `${r.label} ${r.value}`.trim())].filter(Boolean).join(", "));
    };

    /* ---------- scales ---------- */
    const niceTicks = (min, max, count = 4) => {
        if (min === max) { min -= 1; max += 1; }
        const raw = (max - min) / count;
        const step = 10 ** Math.floor(Math.log10(raw));
        const nice = [1, 2, 2.5, 5, 10].map(m => m * step).find(m => m >= raw);
        const start = Math.floor(min / nice) * nice, end = Math.ceil(max / nice) * nice;
        const ticks = [];
        for (let v = start; v <= end + nice / 2; v += nice) ticks.push(+v.toFixed(10));
        return ticks;
    };
    const extent = values => {
        const finite = values.filter(v => v !== null && Number.isFinite(v));
        return finite.length ? [Math.min(...finite), Math.max(...finite)] : [0, 1];
    };

    // Month labels along a date axis, thinned to fit.
    const dateTicks = (dates, maxTicks) => {
        const firsts = [];
        dates.forEach((d, i) => { if (i === 0 || d.slice(0, 7) !== dates[i - 1].slice(0, 7)) firsts.push(i); });
        const step = Math.max(1, Math.ceil(firsts.length / maxTicks));
        return firsts.filter((_, k) => k % step === 0 && firsts[k] !== 0);
    };

    // Charts are drawn at the width they will occupy (so 11px text stays 11px), assuming a
    // full-width card unless opts.width says otherwise. The viewBox still scales on resize.
    const fitWidth = opts => Math.round(opts.width || Math.max(320, (document.querySelector("main")?.clientWidth || 800) - 40));

    /* ---------- line chart with crosshair ---------- */
    // opts: {dates, series:[{name, values, color, dash, width}], height, yFormat, yDomain:[min,max],
    //        refs:[{y, label}], bands:[{from, to, fill}], markers:[{index, color, label}], label}
    const lineChart = opts => {
        const W = fitWidth(opts), H = opts.height || 220, M = { top: 12, right: 14, bottom: 24, left: 46 };
        const { dates, series } = opts;
        const n = dates.length;
        const all = series.flatMap(s => s.values).concat((opts.refs || []).map(r => r.y));
        let [lo, hi] = opts.yDomain || extent(all);
        if (!opts.yDomain) { const pad = (hi - lo) * 0.06 || 1; lo -= pad; hi += pad; }
        const ticks = opts.yDomain && opts.yTicks ? opts.yTicks : niceTicks(lo, hi);
        if (!opts.yDomain) { lo = Math.min(lo, ticks[0]); hi = Math.max(hi, ticks[ticks.length - 1]); }
        const x = i => M.left + (n <= 1 ? 0 : i / (n - 1)) * (W - M.left - M.right);
        const y = v => M.top + (1 - (v - lo) / (hi - lo)) * (H - M.top - M.bottom);
        const fmt = opts.yFormat || (v => fixed(v, 0));

        const children = [];
        (opts.bands || []).forEach(band => {
            const y1 = y(Math.min(hi, band.to)), y2 = y(Math.max(lo, band.from));
            children.push(svgEl("rect", { x: M.left, y: y1, width: W - M.left - M.right, height: Math.max(0, y2 - y1), fill: band.fill }));
        });
        ticks.filter(t => t >= lo && t <= hi).forEach(t => {
            children.push(svgEl("line", { class: "grid-line", x1: M.left, x2: W - M.right, y1: y(t), y2: y(t) }));
            children.push(svgEl("text", { class: "axis", x: M.left - 6, y: y(t) + 4, "text-anchor": "end" }, [fmt(t)]));
        });
        dateTicks(dates, Math.max(4, Math.floor(W / 110))).forEach(i => {
            children.push(svgEl("text", { class: "axis", x: x(i), y: H - 6, "text-anchor": "middle" }, [formatMonth(dates[i])]));
        });
        (opts.refs || []).forEach(ref => {
            children.push(svgEl("line", { class: "ref-line", x1: M.left, x2: W - M.right, y1: y(ref.y), y2: y(ref.y) }));
            if (ref.label) children.push(svgEl("text", { class: "ref-label", x: M.left + 6, y: y(ref.y) - 5, "text-anchor": "start" }, [ref.label]));
        });
        series.forEach(s => {
            let d = "", pen = false;
            s.values.forEach((v, i) => {
                if (v === null || !Number.isFinite(v)) { pen = false; return; }
                d += `${pen ? "L" : "M"}${x(i).toFixed(1)},${y(v).toFixed(1)}`;
                pen = true;
            });
            children.push(svgEl("path", {
                d, fill: "none", stroke: s.color, "stroke-width": s.width || 2,
                "stroke-linejoin": "round", "stroke-linecap": "round", ...(s.dash ? { "stroke-dasharray": s.dash } : {})
            }));
        });
        (opts.markers || []).forEach(m => {
            const s = series[m.series || 0];
            const v = s.values[m.index];
            if (v === null || v === undefined) return;
            children.push(svgEl("circle", { cx: x(m.index), cy: y(v), r: 5, fill: m.color, stroke: "#fff", "stroke-width": 2, class: "mark" }));
        });

        const cross = svgEl("line", { class: "crosshair", y1: M.top, y2: H - M.bottom, visibility: "hidden" });
        const dots = series.map(s => svgEl("circle", { r: 4, fill: s.color, stroke: "#fff", "stroke-width": 2, visibility: "hidden", class: "mark" }));
        const overlay = svgEl("rect", { class: "hit", x: M.left, y: M.top, width: W - M.left - M.right, height: H - M.top - M.bottom });
        asSlider(overlay, opts.label, n);
        // A group, not an image: an image's contents are hidden from screen readers.
        const svg = svgEl("svg", { viewBox: `0 0 ${W} ${H}`, role: "group" }, [...children, cross, ...dots, overlay]);
        svg.setAttribute("aria-label", opts.label || "");

        let current = n - 1;
        const markerAt = i => (opts.markers || []).filter(m => m.index === i);
        const contentAt = i => {
            const rows = series.map(s => ({ label: s.name, value: s.values[i] === null || s.values[i] === undefined ? "–" : (s.format || fmt)(s.values[i]), color: s.color }));
            markerAt(i).forEach(m => rows.push({ label: "", value: m.label }));
            return { head: formatDate(dates[i]), rows };
        };
        // Read before the first key press too.
        if (n) sliderAt(overlay, current, contentAt(current));
        const show = (i, clientX, clientY) => {
            current = Math.max(0, Math.min(n - 1, i));
            const cx = x(current);
            cross.setAttribute("x1", cx); cross.setAttribute("x2", cx); cross.setAttribute("visibility", "visible");
            series.forEach((s, k) => {
                const v = s.values[current];
                if (v === null || v === undefined) { dots[k].setAttribute("visibility", "hidden"); return; }
                dots[k].setAttribute("cx", cx); dots[k].setAttribute("cy", y(v)); dots[k].setAttribute("visibility", "visible");
            });
            let px = clientX, py = clientY;
            if (px === undefined) {
                const box = svg.getBoundingClientRect();
                px = box.left + (cx / W) * box.width; py = box.top + (M.top / H) * box.height;
            }
            const content = contentAt(current);
            sliderAt(overlay, current, content);
            showTip(content, px, py);
        };
        const hide = () => {
            cross.setAttribute("visibility", "hidden");
            dots.forEach(d => d.setAttribute("visibility", "hidden"));
            hideTip();
        };
        overlay.addEventListener("pointermove", event => {
            const box = svg.getBoundingClientRect();
            const sx = ((event.clientX - box.left) / box.width) * W;
            const i = Math.round(((sx - M.left) / (W - M.left - M.right)) * (n - 1));
            show(i, event.clientX, event.clientY);
        });
        overlay.addEventListener("pointerleave", hide);
        overlay.addEventListener("focus", () => show(current));
        overlay.addEventListener("blur", hide);
        overlay.addEventListener("keydown", event => {
            const move = { ArrowRight: 1, ArrowLeft: -1, PageUp: 20, PageDown: -20 }[event.key];
            if (move) { event.preventDefault(); show(current + move); }
            else if (event.key === "Home" || event.key === "End") { event.preventDefault(); show(event.key === "Home" ? 0 : n - 1); }
        });
        return el("div", { className: "chart" }, [svg]);
    };

    /* ---------- diverging bar chart (up/down per date) ---------- */
    // opts: {dates, up:[], down:[], height, label, upName, downName}
    const upDownBars = opts => {
        const W = fitWidth(opts), H = opts.height || 170, M = { top: 10, right: 14, bottom: 24, left: 46 };
        const { dates, up, down } = opts;
        const n = dates.length;
        const peak = Math.max(1, ...up.map(v => v || 0), ...down.map(v => v || 0));
        const ticks = niceTicks(0, peak, 2);
        const top = ticks[ticks.length - 1];
        const x = i => M.left + (i + 0.5) * ((W - M.left - M.right) / n);
        const bw = Math.max(1, ((W - M.left - M.right) / n) - (n > 150 ? 0 : 1));
        const mid = M.top + (H - M.top - M.bottom) / 2;
        const scale = v => (v / top) * ((H - M.top - M.bottom) / 2);
        const children = [];
        [-top, 0, top].forEach(t => {
            children.push(svgEl("line", { class: "grid-line", x1: M.left, x2: W - M.right, y1: mid - scale(t), y2: mid - scale(t) }));
            children.push(svgEl("text", { class: "axis", x: M.left - 6, y: mid - scale(t) + 4, "text-anchor": "end" }, [String(Math.abs(t))]));
        });
        dateTicks(dates, Math.max(4, Math.floor(W / 110))).forEach(i => children.push(svgEl("text", { class: "axis", x: x(i), y: H - 6, "text-anchor": "middle" }, [formatMonth(dates[i])])));
        dates.forEach((d, i) => {
            if (up[i]) children.push(svgEl("rect", { class: "mark", x: x(i) - bw / 2, y: mid - scale(up[i]), width: bw, height: scale(up[i]), fill: BULL }));
            if (down[i]) children.push(svgEl("rect", { class: "mark", x: x(i) - bw / 2, y: mid, width: bw, height: scale(down[i]), fill: BEAR }));
        });
        const cross = svgEl("line", { class: "crosshair", y1: M.top, y2: H - M.bottom, visibility: "hidden" });
        const overlay = svgEl("rect", { class: "hit", x: M.left, y: M.top, width: W - M.left - M.right, height: H - M.top - M.bottom });
        asSlider(overlay, opts.label, n);
        const svg = svgEl("svg", { viewBox: `0 0 ${W} ${H}`, role: "group" }, [...children, cross, overlay]);
        svg.setAttribute("aria-label", opts.label || "");
        let current = n - 1;
        const contentAt = i => ({ head: formatDate(dates[i]), rows: [
            { label: opts.upName || "up", value: up[i] ?? "–", color: BULL },
            { label: opts.downName || "down", value: down[i] ?? "–", color: BEAR }
        ] });
        if (n) sliderAt(overlay, current, contentAt(current));
        const show = (i, cx, cy) => {
            current = Math.max(0, Math.min(n - 1, i));
            cross.setAttribute("x1", x(current)); cross.setAttribute("x2", x(current)); cross.setAttribute("visibility", "visible");
            if (cx === undefined) { const box = svg.getBoundingClientRect(); cx = box.left + (x(current) / W) * box.width; cy = box.top; }
            const content = contentAt(current);
            sliderAt(overlay, current, content);
            showTip(content, cx, cy);
        };
        overlay.addEventListener("pointermove", event => {
            const box = svg.getBoundingClientRect();
            const sx = ((event.clientX - box.left) / box.width) * W;
            show(Math.floor(((sx - M.left) / (W - M.left - M.right)) * n), event.clientX, event.clientY);
        });
        const hide = () => { cross.setAttribute("visibility", "hidden"); hideTip(); };
        overlay.addEventListener("pointerleave", hide);
        overlay.addEventListener("focus", () => show(current));
        overlay.addEventListener("blur", hide);
        overlay.addEventListener("keydown", event => {
            const move = { ArrowRight: 1, ArrowLeft: -1 }[event.key];
            if (move) { event.preventDefault(); show(current + move); }
            else if (event.key === "Home" || event.key === "End") { event.preventDefault(); show(event.key === "Home" ? 0 : n - 1); }
        });
        return el("div", { className: "chart" }, [svg]);
    };

    /* ---------- scatter ---------- */
    // opts: {points:[{x, y, color, tip, label, r, trail:[{x,y}]}], xLabel, yLabel, xDomain, yDomain,
    //        center:[x,y], quadrants:[TL, TR, BL, BR] labels, height, label}
    const scatter = opts => {
        const W = Math.min(fitWidth(opts), 1100), H = opts.height || 420, M = { top: 16, right: 16, bottom: 40, left: 54 };
        const xs = opts.points.flatMap(p => [p.x, ...(p.trail || []).map(t => t.x)]);
        const ys = opts.points.flatMap(p => [p.y, ...(p.trail || []).map(t => t.y)]);
        const [cx0, cy0] = opts.center || [0, 0];
        const span = (vals, c) => Math.max(...vals.map(v => Math.abs(v - c)), 1e-9) * 1.1;
        const xr = opts.xDomain ? null : span(xs, cx0), yr = opts.yDomain ? null : span(ys, cy0);
        const [xlo, xhi] = opts.xDomain || [cx0 - xr, cx0 + xr];
        const [ylo, yhi] = opts.yDomain || [cy0 - yr, cy0 + yr];
        const sx = v => M.left + ((Math.max(xlo, Math.min(xhi, v)) - xlo) / (xhi - xlo)) * (W - M.left - M.right);
        const sy = v => M.top + (1 - (Math.max(ylo, Math.min(yhi, v)) - ylo) / (yhi - ylo)) * (H - M.top - M.bottom);
        const children = [];
        niceTicks(xlo, xhi, 6).filter(t => t >= xlo && t <= xhi).forEach(t => {
            children.push(svgEl("line", { class: "grid-line", x1: sx(t), x2: sx(t), y1: M.top, y2: H - M.bottom }));
            children.push(svgEl("text", { class: "axis", x: sx(t), y: H - M.bottom + 15, "text-anchor": "middle" }, [(opts.xFormat || String)(t)]));
        });
        niceTicks(ylo, yhi, 5).filter(t => t >= ylo && t <= yhi).forEach(t => {
            children.push(svgEl("line", { class: "grid-line", x1: M.left, x2: W - M.right, y1: sy(t), y2: sy(t) }));
            children.push(svgEl("text", { class: "axis", x: M.left - 6, y: sy(t) + 4, "text-anchor": "end" }, [(opts.yFormat || String)(t)]));
        });
        children.push(svgEl("line", { x1: sx(cx0), x2: sx(cx0), y1: M.top, y2: H - M.bottom, stroke: "#cfd7dd", "stroke-width": 1.5 }));
        children.push(svgEl("line", { x1: M.left, x2: W - M.right, y1: sy(cy0), y2: sy(cy0), stroke: "#cfd7dd", "stroke-width": 1.5 }));
        if (opts.quadrants) {
            const [tl, tr, bl, br] = opts.quadrants;
            const q = (text, x, y, anchor) => svgEl("text", { class: "ref-label", x, y, "text-anchor": anchor, "font-weight": 600 }, [text]);
            children.push(q(tl, M.left + 6, M.top + 12, "start"), q(tr, W - M.right - 6, M.top + 12, "end"),
                q(bl, M.left + 6, H - M.bottom - 6, "start"), q(br, W - M.right - 6, H - M.bottom - 6, "end"));
        }
        children.push(svgEl("text", { class: "axis", x: (M.left + W - M.right) / 2, y: H - 4, "text-anchor": "middle" }, [opts.xLabel || ""]));
        children.push(svgEl("text", { class: "axis", x: 12, y: (M.top + H - M.bottom) / 2, "text-anchor": "middle", transform: `rotate(-90 12 ${(M.top + H - M.bottom) / 2})` }, [opts.yLabel || ""]));
        opts.points.forEach(p => {
            if (p.trail && p.trail.length) {
                const pts = [...p.trail, { x: p.x, y: p.y }];
                children.push(svgEl("polyline", { points: pts.map(t => `${sx(t.x).toFixed(1)},${sy(t.y).toFixed(1)}`).join(" "), fill: "none", stroke: p.color, "stroke-width": 1.5, "stroke-opacity": 0.55, class: "mark" }));
                p.trail.forEach(t => children.push(svgEl("circle", { cx: sx(t.x), cy: sy(t.y), r: 2.5, fill: p.color, "fill-opacity": 0.5, class: "mark" })));
            }
        });
        opts.points.forEach(p => {
            const r = p.r || 5;
            const hit = withTip(svgEl("circle", { class: "hit", cx: sx(p.x), cy: sy(p.y), r: Math.max(12, r + 6) }), p.tip);
            children.push(hit, svgEl("circle", { class: "mark", cx: sx(p.x), cy: sy(p.y), r, fill: p.color, stroke: "#fff", "stroke-width": 1.5 }));
            if (p.label) children.push(svgEl("text", { class: "mark", x: sx(p.x) + r + 3, y: sy(p.y) + 4, fill: "#33414d", "font-size": 11, "font-weight": 600 }, [p.label]));
        });
        const svg = svgEl("svg", { viewBox: `0 0 ${W} ${H}`, role: "group" }, children);
        svg.setAttribute("aria-label", opts.label || "");
        return el("div", { className: "chart" }, [svg]);
    };

    /* ---------- page furniture ---------- */
    const PAGES = [
        ["index", "Overview"],
        ["trends", "Breadth trends"],
        ["rotation", "Rotation"],
        ["risk", "Risk"],
        ["evidence", "Signal track record"]
    ];
    const renderNav = current => {
        const nav = document.getElementById("lab-nav");
        if (!nav) return;
        nav.replaceChildren(...PAGES.map(([name, title]) => {
            const link = el("a", { href: pageHref(name), textContent: title });
            if (name === current) link.setAttribute("aria-current", "page");
            return el("li", {}, [link]);
        }), el("li", {}, [el("a", { href: `${ROOT}breadth${PAGE_EXT}`, textContent: "Market breadth ↗" })]));
    };
    const fillMarketSelect = (select, groups, { only, selected } = {}) => {
        select.replaceChildren(...groups.map(group => el("optgroup", { label: group.title },
            group.items.filter(m => !only || only(m)).map(m => el("option", { value: m.slug, textContent: m.name, selected: m.slug === selected })))));
    };
    const allMarkets = groups => groups.flatMap(group => group.items.map(item => ({ ...item, group: group.title })));
    const failMessage = () => (location.protocol === "file:"
        ? "This browser blocks pages opened from disk from reading data. Preview the site with `python -m http.server` and open http://localhost:8000/lab/."
        : "The data could not be loaded. Please refresh the page.");

    // Trim aligned series to a recent window. range: "3m" | "6m" | "1y" | "all"
    const RANGE_DAYS = { "3m": 92, "6m": 183, "1y": 366, "2y": 731 };
    const rangeStart = (dates, range) => {
        if (!RANGE_DAYS[range] || !dates.length) return 0;
        const last = new Date(`${dates[dates.length - 1]}T00:00:00Z`);
        const cutoff = new Date(last.getTime() - RANGE_DAYS[range] * 86400000).toISOString().slice(0, 10);
        const i = dates.findIndex(d => d >= cutoff);
        return i < 0 ? 0 : i;
    };

    // Percentile rank of the last value within its own history (0-100).
    const percentileRank = values => {
        const finite = values.filter(v => v !== null && Number.isFinite(v));
        if (finite.length < 20) return null;
        const last = finite[finite.length - 1];
        // Ties count half, so a value equal to its whole history sits at the 50th, not the 100th.
        const below = finite.filter(v => v < last).length, equal = finite.filter(v => v === last).length;
        return ((below + equal / 2) / finite.length) * 100;
    };
    const lastValue = values => {
        for (let i = values.length - 1; i >= 0; i--) if (values[i] !== null && values[i] !== undefined) return values[i];
        return null;
    };

    /* ---------- breadth signals ---------- */
    // Each signal fires at most once per GAP sessions so one episode counts once.
    const GAP = 10, LOOKBACK = 60;
    const SIGNALS = [
        { key: "cross-up", name: "Breadth crosses above 50%", desc: "% bullish rises through 50% after being below it." },
        { key: "cross-down", name: "Breadth crosses below 50%", desc: "% bullish falls through 50% after being above it." },
        { key: "thrust", name: "Breadth thrust", desc: "% bullish jumps from under 25% to over 75% within 10 sessions." },
        { key: "washout", name: "Washout (≤10% bullish)", desc: "Fewer than 1 in 10 symbols bullish." },
        { key: "extended", name: "Overextended (≥90% bullish)", desc: "More than 9 in 10 symbols bullish." },
        { key: "bear-div", name: "Bearish divergence", desc: "Index at a 60-session high while % bullish is at least 15 points below its own 60-session high." },
        { key: "bull-div", name: "Bullish divergence", desc: "Index at a 60-session low while % bullish is at least 15 points above its own 60-session low." }
    ];
    const findSignals = (index, bull) => {
        const n = bull.length;
        const events = [];
        const last = {};
        const fire = (key, i) => {
            if (last[key] !== undefined && i - last[key] < GAP) return;
            last[key] = i;
            events.push({ key, index: i });
        };
        const windowOf = (values, i) => values.slice(Math.max(0, i - LOOKBACK), i).filter(v => v !== null && Number.isFinite(v));
        for (let i = 1; i < n; i++) {
            const b = bull[i], pb = bull[i - 1];
            if (b === null || pb === null) continue;
            if (pb < 50 && b >= 50) fire("cross-up", i);
            if (pb >= 50 && b < 50) fire("cross-down", i);
            if (b > 75) {
                const recent = bull.slice(Math.max(0, i - GAP), i).filter(v => v !== null);
                if (recent.some(v => v < 25)) fire("thrust", i);
            }
            if (b <= 10 && pb > 10) fire("washout", i);
            if (b >= 90 && pb < 90) fire("extended", i);
            const price = index[i];
            if (price === null || price === undefined) continue;
            const pastPrice = windowOf(index, i), pastBull = windowOf(bull, i);
            if (pastPrice.length < LOOKBACK * 0.8 || pastBull.length < LOOKBACK * 0.8) continue;
            if (price >= Math.max(...pastPrice) && b <= Math.max(...pastBull) - 15) fire("bear-div", i);
            if (price <= Math.min(...pastPrice) && b >= Math.min(...pastBull) + 15) fire("bull-div", i);
        }
        return events;
    };
    // Return of `index` over `h` sessions after session i (null when not yet known).
    const forwardReturn = (index, i, h) => {
        const a = index[i], b = index[i + h];
        return a && b ? (b / a - 1) * 100 : null;
    };

    return {
        SIGNALS, findSignals, forwardReturn,
        IS_LOCAL, PAGE_EXT, ROOT, el, svgEl, scanHref, pageHref,
        loadJSON, loadCsv, loadMarkets, loadConfig, loadHistory, num,
        formatDate, formatUpdated, signed, pct, fixed,
        divergingFill, inkOn, paintHeat, paintRamp, mix, BULL, BEAR, SERIES,
        showTip, hideTip, withTip, lineChart, upDownBars, scatter,
        renderNav, fillMarketSelect, allMarkets, failMessage, rangeStart, percentileRank, lastValue, extent
    };
})();
