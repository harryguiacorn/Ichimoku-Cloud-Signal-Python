/* Site-wide settings: theme (auto / light / dark), text size and the account link.
   Load it in <head> without async or defer, so the saved theme applies before
   the page paints:  <script src="assets/site.js"></script>
   Header controls go in an element with data-site-controls, or at the end of
   the masthead's <nav> when a page has no such element. */
(() => {
    "use strict";

    /* Accounts (Supabase Auth). Both values are public by design: the anon key
       only allows what the project's Row Level Security allows. Leave them
       empty and the account pages say sign-up is not open yet. */
    const CONFIG = {
        supabaseUrl: "https://auonapgjmocfzhlqeigp.supabase.co",
        supabaseAnonKey: "sb_publishable_KTWp1rCVdtBVjNJfwW0eeQ_xwWUwcdk"
    };
    window.APEX_CONFIG = Object.freeze({ ...CONFIG, ...(window.APEX_CONFIG || {}) });

    const root = document.documentElement;
    const THEME_KEY = "site.theme";
    const TEXT_KEY = "site.text";
    const THEMES = ["auto", "light", "dark"];
    const TEXT_SIZES = ["sm", "md", "lg", "xl"];

    const read = (key, allowed, fallback) => {
        try {
            const value = localStorage.getItem(key);
            return allowed.includes(value) ? value : fallback;
        } catch (error) {
            return fallback;
        }
    };
    const write = (key, value) => {
        try { localStorage.setItem(key, value); } catch (error) { /* storage unavailable */ }
    };

    const systemDark = window.matchMedia ? window.matchMedia("(prefers-color-scheme: dark)") : null;
    let themePref = read(THEME_KEY, THEMES, "auto");
    let textPref = read(TEXT_KEY, TEXT_SIZES, "md");

    const resolvedTheme = () => (themePref === "auto" ? (systemDark && systemDark.matches ? "dark" : "light") : themePref);

    const applyTheme = () => {
        const theme = resolvedTheme();
        if (root.dataset.theme === theme) return;
        root.dataset.theme = theme;
        document.dispatchEvent(new CustomEvent("site:themechange", { detail: { theme } }));
    };
    const applyText = () => {
        if (textPref === "md") delete root.dataset.text;
        else root.dataset.text = textPref;
    };
    applyTheme();
    applyText();
    if (systemDark) {
        const onSystemChange = () => { if (themePref === "auto") { applyTheme(); syncControls(); } };
        if (systemDark.addEventListener) systemDark.addEventListener("change", onSystemChange);
        else if (systemDark.addListener) systemDark.addListener(onSystemChange);
    }
    // Another tab changed a setting.
    window.addEventListener("storage", event => {
        if (event.key === THEME_KEY) { themePref = read(THEME_KEY, THEMES, "auto"); applyTheme(); }
        if (event.key === TEXT_KEY) { textPref = read(TEXT_KEY, TEXT_SIZES, "md"); applyText(); }
        if (event.key && event.key.endsWith("-auth-token")) refreshAccount();
        syncControls();
    });

    /* ---------- site paths ---------- */
    const scriptSrc = document.currentScript && document.currentScript.src;
    const SITE_ROOT = scriptSrc ? new URL("../", scriptSrc).href : new URL("/", location.href).href;
    const IS_LOCAL = location.protocol === "file:" || ["localhost", "127.0.0.1"].includes(location.hostname);
    const sitePage = path => {
        // path like "account/" or "account/reset"
        if (!IS_LOCAL) return SITE_ROOT + path;
        return SITE_ROOT + (path.endsWith("/") ? `${path}index.html` : `${path}.html`);
    };

    /* ---------- downloads shared within a page ----------
       fetchCache() returns load(url, parse, options): one request per URL, and a
       failed one is forgotten, so the next call tries again. */
    const fetchCache = () => {
        const cache = new Map();
        return (url, parse, options) => {
            if (!cache.has(url)) {
                const loading = fetch(url, options).then(response => {
                    if (!response.ok) throw new Error(`${url} (${response.status})`);
                    return parse(response);
                });
                cache.set(url, loading);
                loading.catch(() => cache.delete(url));
            }
            return cache.get(url);
        };
    };

    /* ---------- signed-in user, without loading the Supabase library ---------- */
    const storedUser = () => {
        const url = window.APEX_CONFIG.supabaseUrl;
        if (!url) return null;
        try {
            const ref = new URL(url).hostname.split(".")[0];
            const session = JSON.parse(localStorage.getItem(`sb-${ref}-auth-token`) || "null");
            return session && session.user ? session.user : null;
        } catch (error) {
            return null;
        }
    };

    /* ---------- header controls ---------- */
    const ICONS = {
        menu: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" aria-hidden="true"><path d="M4 7h16M4 12h16M4 17h16"/></svg>',
        sun: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" aria-hidden="true"><circle cx="12" cy="12" r="4.2"/><path d="M12 2.5v2.2M12 19.3v2.2M4.6 4.6l1.6 1.6M17.8 17.8l1.6 1.6M2.5 12h2.2M19.3 12h2.2M4.6 19.4l1.6-1.6M17.8 6.2l1.6-1.6"/></svg>',
        moon: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linejoin="round" aria-hidden="true"><path d="M20.5 14.3A8.5 8.5 0 0 1 9.7 3.5a8.5 8.5 0 1 0 10.8 10.8Z"/></svg>',
        user: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" aria-hidden="true"><circle cx="12" cy="8.5" r="3.8"/><path d="M4.5 20.5c1.2-3.6 4-5.4 7.5-5.4s6.3 1.8 7.5 5.4"/></svg>'
    };
    const THEME_LABEL = { auto: "Auto", light: "Light", dark: "Dark" };
    const TEXT_LABEL = { sm: "Small", md: "Default", lg: "Large", xl: "Extra large" };

    const controls = [];
    const accountLinks = [];

    const renderAccount = account => {
        account.replaceChildren();
        const user = storedUser();
        if (user && user.email) {
            const avatar = Object.assign(document.createElement("span"), { className: "ctl-avatar", textContent: user.email[0].toUpperCase() });
            avatar.setAttribute("aria-hidden", "true");
            account.append(avatar, Object.assign(document.createElement("span"), { className: "ctl-label", textContent: "Account" }));
            account.title = `Signed in as ${user.email}`;
        } else {
            account.insertAdjacentHTML("beforeend", ICONS.user);
            account.append(Object.assign(document.createElement("span"), { className: "ctl-label", textContent: "Log in" }));
            account.title = "Log in or create an account";
        }
    };
    const refreshAccount = () => accountLinks.forEach(renderAccount);

    function syncControls() {
        controls.forEach(({ themeBtn, themeSeg, textSeg }) => {
            const dark = resolvedTheme() === "dark";
            themeBtn.innerHTML = dark ? ICONS.moon : ICONS.sun;
            const next = dark ? "light" : "dark";
            themeBtn.setAttribute("aria-label", `Switch to ${next} theme`);
            themeBtn.title = `Switch to ${next} theme`;
            themeSeg.querySelectorAll("button").forEach(b => b.setAttribute("aria-pressed", String(b.dataset.value === themePref)));
            textSeg.querySelectorAll("button").forEach(b => b.setAttribute("aria-pressed", String(b.dataset.value === textPref)));
        });
    }

    const setTheme = value => { themePref = value; write(THEME_KEY, value); applyTheme(); syncControls(); };
    const setText = value => { textPref = value; write(TEXT_KEY, value); applyText(); syncControls(); };

    const button = (className, html, attrs = {}) => {
        const node = document.createElement("button");
        node.type = "button";
        node.className = className;
        node.innerHTML = html;
        Object.entries(attrs).forEach(([key, value]) => node.setAttribute(key, value));
        return node;
    };

    const segment = (label, values, labels, onPick, sizeClass) => {
        const seg = document.createElement("div");
        seg.className = "seg";
        seg.setAttribute("role", "group");
        seg.setAttribute("aria-label", label);
        values.forEach(value => {
            const html = sizeClass ? "A" : labels[value];
            const b = button(sizeClass ? `size-${value}` : "", html, { "data-value": value });
            if (sizeClass) { b.setAttribute("aria-label", `${labels[value]} text`); b.title = `${labels[value]} text`; }
            b.addEventListener("click", () => onPick(value));
            seg.append(b);
        });
        return seg;
    };

    let menuCount = 0;
    const buildControls = slot => {
        slot.classList.add("site-controls");
        slot.replaceChildren();

        const themeBtn = button("ctl-btn ctl-theme", "");
        themeBtn.addEventListener("click", () => setTheme(resolvedTheme() === "dark" ? "light" : "dark"));

        const menuId = `site-display-menu-${++menuCount}`;
        const wrap = document.createElement("div");
        wrap.className = "ctl-menu-wrap";
        const menuBtn = button("ctl-btn ctl-display", "Aa", {
            "aria-label": "Display settings", title: "Display settings",
            "aria-expanded": "false", "aria-controls": menuId
        });
        const menu = document.createElement("div");
        menu.className = "ctl-menu";
        menu.id = menuId;
        menu.hidden = true;
        menu.setAttribute("role", "dialog");
        menu.setAttribute("aria-label", "Display settings");
        const h = text => Object.assign(document.createElement("h3"), { textContent: text });
        const themeSeg = segment("Theme", THEMES, THEME_LABEL, setTheme, false);
        const textSeg = segment("Text size", TEXT_SIZES, TEXT_LABEL, setText, true);
        menu.append(h("Theme"), themeSeg, h("Text size"), textSeg);
        wrap.append(menuBtn, menu);

        const close = () => { menu.hidden = true; menuBtn.setAttribute("aria-expanded", "false"); };
        menuBtn.addEventListener("click", event => {
            event.stopPropagation();
            const open = menu.hidden;
            menu.hidden = !open;
            menuBtn.setAttribute("aria-expanded", String(open));
            if (open) (menu.querySelector('[aria-pressed="true"]') || menu.querySelector("button")).focus();
        });
        document.addEventListener("click", event => { if (!wrap.contains(event.target)) close(); });
        wrap.addEventListener("keydown", event => { if (event.key === "Escape") { close(); menuBtn.focus(); } });

        const account = document.createElement("a");
        account.className = "ctl-btn ctl-account";
        account.href = sitePage("account/");
        accountLinks.push(account);
        renderAccount(account);
        if (location.pathname.includes("/account")) account.setAttribute("aria-current", "page");

        slot.append(themeBtn, wrap, account);
        controls.push({ themeBtn, themeSeg, textSeg });
        syncControls();
    };

    /* ---------- email sign-up (Kit) ----------
       Links with data-formkit-toggle="<uid>" open Kit's sign-up form. Kit's
       script loads on the first click only, not with the page: its form is
       set to pop up by itself a few seconds after the script loads, and
       visitors who never ask for the digest shouldn't load anything from
       Kit. If the script can't load, the link's own href (Kit's hosted
       form) opens instead. */
    const KIT_HOST = "https://apex-investor-system.kit.com";
    const kitLoads = new Map();
    const loadKit = uid => {
        if (!kitLoads.has(uid)) {
            kitLoads.set(uid, new Promise((resolve, reject) => {
                const script = document.createElement("script");
                script.async = true;
                script.dataset.uid = uid;
                script.src = `${KIT_HOST}/${encodeURIComponent(uid)}/index.js`;
                script.onload = resolve;
                script.onerror = () => { kitLoads.delete(uid); reject(new Error("Kit did not load")); };
                // Kit replaces this script with its form, so it goes where the form can show.
                document.body.append(script);
            }));
        }
        return kitLoads.get(uid);
    };
    document.addEventListener("click", event => {
        const link = event.target.closest && event.target.closest("a[data-formkit-toggle]");
        if (!link || link.dataset.kitReady || event.defaultPrevented || event.button !== 0 ||
            event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
        event.preventDefault();
        const uid = link.dataset.formkitToggle;
        const fallback = () => { location.href = link.href; };
        loadKit(uid).then(() => {
            // The form is set (in Kit) to open by itself a few seconds after
            // loading. It is loading because the visitor asked for it, so turn
            // that timer off before Kit's ck.js reads the settings; if Kit
            // changes this structure, its own setting simply applies.
            (window.__sv_forms || []).forEach(form => {
                const modal = form && form.uid === uid && form.settings && form.settings.modal;
                if (modal && modal.trigger === "timer") modal.trigger = "none";
            });
            // The script builds the form, then loads Kit's ck.js (window.CK),
            // which handles clicks on the toggles. Pass the click on once it's there.
            const form = () => document.querySelector(`form[data-uid="${CSS.escape(uid)}"]`);
            const started = Date.now();
            const open = () => {
                if (form() && window.CK) {
                    document.querySelectorAll(`a[data-formkit-toggle="${CSS.escape(uid)}"]`)
                        .forEach(toggle => { toggle.dataset.kitReady = "1"; });
                    link.click();
                    return;
                }
                if (Date.now() - started > 6000) fallback();
                else setTimeout(open, 50);
            };
            open();
        }, fallback);
    });

    /* ---------- page links on narrow screens ----------
       site.css hides .site-nav there and shows this button, which opens the
       same links in a menu. Built here, so every page gets it. */
    const buildNavMenu = nav => {
        const wrap = document.createElement("div");
        wrap.className = "site-controls ctl-menu-wrap nav-menu";
        const toggle = button("ctl-btn", ICONS.menu, {
            "aria-label": "Site menu", title: "Site menu",
            "aria-expanded": "false", "aria-controls": "site-nav-menu"
        });
        // Not a <nav>: some pages style every nav in the masthead as a row.
        const menu = document.createElement("div");
        menu.setAttribute("role", "navigation");
        menu.className = "ctl-menu nav-menu-list";
        menu.id = "site-nav-menu";
        menu.hidden = true;
        menu.setAttribute("aria-label", "Site");
        menu.append(...[...nav.querySelectorAll("a")].map(link => link.cloneNode(true)));
        wrap.append(toggle, menu);

        const setOpen = open => { menu.hidden = !open; toggle.setAttribute("aria-expanded", String(open)); };
        toggle.addEventListener("click", () => {
            setOpen(menu.hidden);
            if (!menu.hidden) menu.querySelector("a")?.focus();
        });
        document.addEventListener("click", event => { if (!wrap.contains(event.target)) setOpen(false); });
        wrap.addEventListener("keydown", event => {
            if (event.key !== "Escape" || menu.hidden) return;
            setOpen(false);
            toggle.focus();
        });
        nav.after(wrap);
    };

    const mount = () => {
        const siteNav = document.querySelector(".masthead .site-nav");
        if (siteNav) buildNavMenu(siteNav);
        let slots = [...document.querySelectorAll("[data-site-controls]")];
        if (!slots.length) {
            const nav = document.querySelector(".masthead nav");
            if (!nav) return;
            const slot = document.createElement("div");
            slot.setAttribute("data-site-controls", "");
            const subscribe = nav.querySelector(".subscribe-link");
            if (subscribe) subscribe.before(slot);
            else nav.append(slot);
            slots = [slot];
        }
        slots.forEach(buildControls);
    };

    if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", mount);
    else mount();

    /* ---------- data freshness in market terms ----------
       Scans run on US trading days, so on a weekend or a holiday "updated 2
       days ago" reads as if the site had stopped. freshness() says instead
       that the market is closed and the data is from its last close. When a
       trading session has passed with no new data it still gives the plain
       age, so a real gap shows. Times are worked out on the New York clock.
       NYSE full-day holidays: add next year's when this list runs out (an
       old list only means a holiday shows the plain age). */
    const US_HOLIDAYS = new Set([
        "2026-01-01", "2026-01-19", "2026-02-16", "2026-04-03", "2026-05-25",
        "2026-06-19", "2026-07-03", "2026-09-07", "2026-11-26", "2026-12-25",
        "2027-01-01", "2027-01-18", "2027-02-15", "2027-03-26", "2027-05-31",
        "2027-06-18", "2027-07-05", "2027-09-06", "2027-11-25", "2027-12-24"
    ]);
    const DAY = 864e5;
    const OPEN = 9.5 * 36e5;
    const CLOSE = 16 * 36e5;
    const nyClock = new Intl.DateTimeFormat("en-US", {
        timeZone: "America/New_York", hourCycle: "h23",
        year: "numeric", month: "numeric", day: "numeric", hour: "numeric", minute: "numeric"
    });
    // New York wall-clock time, as if it were UTC, so day arithmetic is simple.
    const nyWall = time => {
        const p = Object.fromEntries(nyClock.formatToParts(time).map(x => [x.type, Number(x.value)]));
        return Date.UTC(p.year, p.month - 1, p.day, p.hour, p.minute);
    };
    const tradingDay = day => {
        const weekday = new Date(day).getUTCDay();
        return weekday > 0 && weekday < 6 && !US_HOLIDAYS.has(new Date(day).toISOString().slice(0, 10));
    };
    const weekdayName = day => new Date(day).toLocaleDateString("en-GB", { weekday: "long", timeZone: "UTC" });
    const ago = (when, now) => {
        const minutes = Math.round((now - when) / 6e4);
        if (minutes < 1) return "just now";
        if (minutes < 60) return `${minutes} min ago`;
        const hours = minutes / 60;
        return hours < 36 ? `${Math.round(hours)} h ago` : `${Math.round(hours / 24)} days ago`;
    };

    // state: "live" (fresh), "closed" (market shut, data from its last close)
    // or "stale" (a session has passed without new data).
    const freshness = (when, now = Date.now()) => {
        const wallNow = nyWall(now);
        const today = wallNow - (wallNow % DAY);
        const open = tradingDay(today) && wallNow >= today + OPEN && wallNow < today + CLOSE;

        let closeDay = today;
        if (!(tradingDay(closeDay) && wallNow >= closeDay + CLOSE)) {
            do closeDay -= DAY; while (!tradingDay(closeDay));
        }
        let openDay = today;
        if (!(tradingDay(openDay) && wallNow < openDay + OPEN)) {
            do openDay += DAY; while (!tradingDay(openDay));
        }

        const age = ago(when, now);
        const exact = new Date(when).toLocaleString(undefined, {
            weekday: "short", day: "numeric", month: "short", hour: "2-digit", minute: "2-digit"
        });
        if (now - when < 2 * 36e5) {
            return { state: "live", label: `Updated ${age}`, detail: `updated ${age}`, title: `Updated ${exact}` };
        }
        const close = closeDay === today ? "today's close" : `${weekdayName(closeDay)}'s close`;
        const hasClose = nyWall(when) >= closeDay + CLOSE;
        const capital = text => text[0].toUpperCase() + text.slice(1);
        if (!open && hasClose) {
            const reopens = openDay === today ? "today"
                : openDay === today + DAY ? "tomorrow"
                    : weekdayName(openDay);
            return {
                state: "closed",
                label: `Market closed \u00b7 ${capital(close)}`,
                detail: `market closed, showing ${close}`,
                title: `Data from ${close} (updated ${exact}). The US market reopens ${reopens} at 9:30 ET.`
            };
        }
        // Just after the open the first hourly scan is not due yet (scans run
        // after each hourly bar closes), so the last close is still current.
        if (open && hasClose && wallNow < today + OPEN + 1.5 * 36e5) {
            return {
                state: "closed",
                label: `Market open \u00b7 ${capital(close)}`,
                detail: `market open, first update after 10:30 ET`,
                title: `Data from ${close} (updated ${exact}). The first update of the session comes after 10:30 ET.`
            };
        }
        return { state: "stale", label: `Updated ${age}`, detail: `updated ${age}`, title: `Updated ${exact}` };
    };

    window.Site = Object.freeze({
        root: SITE_ROOT,
        page: sitePage,
        isLocal: IS_LOCAL,
        theme: resolvedTheme,
        setTheme,
        setText,
        refreshAccount,
        fetchCache,
        /** The signed-in user from the stored session, or null; no network. */
        user: storedUser,
        freshness
    });
})();
