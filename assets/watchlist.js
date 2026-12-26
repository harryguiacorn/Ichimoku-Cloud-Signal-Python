/* Watchlist: the symbols a visitor starred on the scan pages.

   Load it after site.js. Without an account the list is kept in this
   browser. Once signed in it is kept in the account (Supabase table
   watchlist_items) and this browser only holds a copy, so it follows the
   user to every device. Stars added before signing in are added to the
   account at the first sign-in, as many as the account's limit allows (the
   rest are named in a message); signing out clears the copy.

   Scan tables get a star column from Watchlist.starColumn(). Its header
   button shows only the starred rows. Other pages read the list with
   list(), has() and onChange(). */
(() => {
    "use strict";

    const KEY = "site.watchlist";
    const TABLE = "watchlist_items";
    const SYMBOL = /^[A-Za-z0-9._=^-]{1,24}$/;

    /* ---------- state: { owner: user id or null, symbols: [...] } ---------- */
    const clean = symbols => [...new Set((Array.isArray(symbols) ? symbols : [])
        .map(symbol => String(symbol ?? "").trim())
        .filter(symbol => SYMBOL.test(symbol)))].sort();

    const load = () => {
        try {
            const saved = JSON.parse(localStorage.getItem(KEY) || "null");
            if (saved && typeof saved === "object") {
                return { owner: typeof saved.owner === "string" ? saved.owner : null, symbols: clean(saved.symbols) };
            }
        } catch (error) { /* unreadable or unavailable storage */ }
        return { owner: null, symbols: [] };
    };
    const save = () => {
        try { localStorage.setItem(KEY, JSON.stringify(state)); } catch (error) { /* storage unavailable */ }
    };

    /* What to keep and what to send to the account when it is read.
       - The copy already belongs to this user: the account wins.
       - The list was made before signing in: add its stars to the account.
       - The copy belongs to someone else: use the account's list alone. */
    const merge = (local, server, userId) => {
        const fromServer = clean(server);
        if (local.owner === null) {
            const upload = local.symbols.filter(symbol => !fromServer.includes(symbol));
            return { symbols: clean([...fromServer, ...upload]), upload };
        }
        return { symbols: fromServer, upload: [] };
    };

    /* The row limit in a refusal such as "You can keep at most 500 entries
       here.", or null for any other error. */
    const rowLimit = error => {
        const match = /at most (\d+)/.exec((error && error.message) || "");
        return match ? Number(match[1]) : null;
    };

    /* When the account cannot take every star: the database's reason and the
       symbols left out (the first ten, then a count). */
    const leftOutMessage = (error, leftOut) => {
        const shown = leftOut.slice(0, 10).join(", ");
        const more = leftOut.length > 10 ? ` and ${leftOut.length - 10} more` : "";
        const count = `${leftOut.length} star${leftOut.length === 1 ? "" : "s"} saved in this browser ${leftOut.length === 1 ? "was" : "were"} not added`;
        return `${error.message} ${count}: ${shown}${more}.`;
    };

    let state = load();
    let status = "guest";          // guest | syncing | synced | error
    let statusDetail = "";
    let client = null;             // Supabase client, once signed in
    const listeners = new Set();

    const notify = () => {
        const symbols = [...state.symbols];
        paintStars();
        refreshFilters();
        listeners.forEach(listener => {
            try { listener(symbols, { status, detail: statusDetail }); } catch (error) { console.error(error); }
        });
    };
    const setStatus = (next, detail = "") => { status = next; statusDetail = detail; notify(); };

    /* ---------- account ---------- */
    const signedInUser = () => (window.Site && Site.user ? Site.user() : null);

    // auth.js loads the Supabase library; account pages already include it.
    let authScript = null;
    const loadAuth = () => {
        if (window.Auth) return Promise.resolve(window.Auth);
        if (!authScript) {
            authScript = new Promise((resolve, reject) => {
                const script = document.createElement("script");
                script.src = new URL("assets/auth.js", window.Site ? Site.root : location.href).href;
                script.onload = () => (window.Auth ? resolve(window.Auth) : reject(new Error("Accounts could not load.")));
                script.onerror = () => reject(new Error("Accounts could not load."));
                document.head.append(script);
            });
        }
        return authScript;
    };

    const friendly = error => {
        const text = (error && error.message) || String(error || "");
        if (/at most \d+/.test(text)) return text;
        if (/JWT|token|401|not authenticated/i.test(text)) return "Your session has ended. Log in again to sync your watchlist.";
        return "Your watchlist could not be reached. Try again in a moment.";
    };

    let syncing = null;
    const sync = () => {
        syncing = (async () => {
            const user = signedInUser();
            if (!user) {
                client = null;
                if (state.owner !== null) { state = { owner: null, symbols: [] }; save(); }
                setStatus("guest");
                return;
            }
            setStatus("syncing");
            try {
                const auth = await loadAuth();
                client = await auth.ready;
                if (!client) { setStatus("guest"); return; }
                const { data, error } = await client.from(TABLE).select("symbol");
                if (error) throw error;
                const server = clean((data || []).map(row => row.symbol));
                const plan = merge(state, server, user.id);
                const upload = symbols => client.from(TABLE)
                    .upsert(symbols.map(symbol => ({ symbol })), { onConflict: "user_id,symbol", ignoreDuplicates: true });
                let leftOut = [];
                let refusal = null;
                if (plan.upload.length) {
                    const { error: uploadError } = await upload(plan.upload);
                    if (uploadError) {
                        // Over the account's limit: add the stars that fit and
                        // say which were left out, rather than not syncing at all.
                        const limit = rowLimit(uploadError);
                        if (limit === null) throw uploadError;
                        const fits = plan.upload.slice(0, Math.max(0, limit - server.length));
                        if (fits.length) {
                            const { error: retryError } = await upload(fits);
                            if (retryError) throw retryError;
                        }
                        leftOut = plan.upload.slice(fits.length);
                        refusal = uploadError;
                        plan.symbols = clean([...server, ...fits]);
                    }
                }
                state = { owner: user.id, symbols: plan.symbols };
                save();
                if (leftOut.length) {
                    const message = leftOutMessage(refusal, leftOut);
                    setStatus("error", message);
                    toast(message);
                } else {
                    setStatus("synced");
                }
            } catch (error) {
                setStatus("error", friendly(error));
            }
        })();
        return syncing;
    };

    /* ---------- changes ---------- */
    const has = symbol => state.symbols.includes(String(symbol ?? "").trim());

    const set = async (symbol, on) => {
        symbol = String(symbol ?? "").trim();
        if (!SYMBOL.test(symbol)) throw new Error(`Not a symbol: ${symbol}`);
        if (syncing) await syncing.catch(() => {});
        // Signed in, but the account could not be reached: try once more
        // rather than change a copy that the next sync would overwrite.
        if (state.owner !== null && !client) await sync();
        if (state.owner !== null && !client) throw new Error(statusDetail || friendly(null));
        if (has(symbol) === on) return on;
        const before = state.symbols;
        state = { ...state, symbols: clean(on ? [...before, symbol] : before.filter(s => s !== symbol)) };
        save();
        notify();
        if (state.owner !== null && client) {
            const { error } = on
                ? await client.from(TABLE).insert({ symbol })
                : await client.from(TABLE).delete().eq("symbol", symbol);
            // Already there (another tab added it) is fine.
            if (error && !(on && error.code === "23505")) {
                state = { ...state, symbols: before };
                save();
                const message = friendly(error);
                setStatus("error", message);
                toast(message);
                return !on;
            }
            if (status === "error") setStatus("synced");
        }
        return on;
    };
    const toggle = symbol => set(symbol, !has(symbol));

    /* ---------- star buttons ---------- */
    const STAR = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 3.2l2.7 5.6 6.1.8-4.5 4.2 1.1 6.1L12 17l-5.4 2.9 1.1-6.1-4.5-4.2 6.1-.8z"/></svg>';

    const paintStar = button => {
        const symbol = button.dataset.watch;
        const on = has(symbol);
        button.setAttribute("aria-pressed", String(on));
        const label = on ? `Remove ${symbol} from your watchlist` : `Add ${symbol} to your watchlist`;
        button.setAttribute("aria-label", label);
        button.title = label;
    };
    const paintStars = () => {
        if (typeof document === "undefined") return;
        document.querySelectorAll("button.watch-star").forEach(paintStar);
    };

    const starButton = symbol => {
        const button = document.createElement("button");
        button.type = "button";
        button.className = "watch-star";
        button.dataset.watch = String(symbol ?? "").trim();
        button.innerHTML = STAR;
        paintStar(button);
        button.addEventListener("click", event => {
            event.stopPropagation();
            toggle(button.dataset.watch).catch(error => toast(error.message));
        });
        return button;
    };

    /* ---------- "watchlist only" filter on Tabulator tables ---------- */
    const filtered = new Set();     // tables showing only starred rows
    const watched = new WeakSet();  // tables whose destruction is handled
    const onlyStarred = row => has(row.Symbol);

    const paintFilter = table => {
        const on = filtered.has(table);
        table.getColumns().forEach(column => {
            const button = column.getElement().querySelector(".watch-filter");
            if (!button) return;
            button.setAttribute("aria-pressed", String(on));
            const label = on ? "Show all symbols" : "Show only your watchlist";
            button.setAttribute("aria-label", label);
            button.title = label;
        });
    };
    const toggleFilter = table => {
        if (filtered.has(table)) { filtered.delete(table); table.removeFilter(onlyStarred); }
        else {
            filtered.add(table);
            table.addFilter(onlyStarred);
            if (!watched.has(table)) {
                watched.add(table);
                table.on("tableDestroyed", () => filtered.delete(table));
            }
        }
        paintFilter(table);
    };
    const refreshFilters = () => filtered.forEach(table => table.refreshFilter());

    const starColumn = ({ frozen = false } = {}) => ({
        title: `<button type="button" class="watch-filter" aria-pressed="false" aria-label="Show only your watchlist" title="Show only your watchlist">${STAR}</button>`,
        headerSort: false,
        headerHozAlign: "center",
        hozAlign: "center",
        vertAlign: "middle",
        width: 44,
        minWidth: 44,
        resizable: false,
        frozen,
        cssClass: "watch-cell",
        formatter: cell => starButton(cell.getRow().getData().Symbol),
        headerClick: (event, column) => toggleFilter(column.getTable())
    });

    /* ---------- messages ---------- */
    let toastBox = null;
    let toastTimer = 0;
    const toast = message => {
        if (typeof document === "undefined" || !message) return;
        if (!toastBox) {
            toastBox = document.createElement("div");
            toastBox.className = "watch-toast";
            toastBox.setAttribute("role", "status");
            document.body.append(toastBox);
        }
        toastBox.textContent = message;
        toastBox.hidden = false;
        clearTimeout(toastTimer);
        toastTimer = setTimeout(() => { toastBox.hidden = true; }, 5000);
    };

    /* ---------- other tabs ---------- */
    window.addEventListener("storage", event => {
        if (event.key === KEY) { state = load(); notify(); }
        if (event.key && event.key.endsWith("-auth-token")) sync();
    });

    window.Watchlist = Object.freeze({
        list: () => [...state.symbols],
        has,
        add: symbol => set(symbol, true),
        remove: symbol => set(symbol, false),
        toggle,
        status: () => ({ status, detail: statusDetail }),
        onChange: listener => { listeners.add(listener); return () => listeners.delete(listener); },
        sync,
        ready: () => syncing || Promise.resolve(),
        starColumn,
        starButton,
        /** Whether a table shows only starred rows, and switching that. */
        isFiltered: table => filtered.has(table),
        toggleFilter,
        merge
    });

    sync();
})();
