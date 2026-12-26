// Tests for assets/watchlist.js, run with `node --test tests/js`.
// The script runs in a sandbox with a fake localStorage, Site and Supabase client.
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import vm from "node:vm";

const SOURCE = readFileSync(new URL("../../assets/watchlist.js", import.meta.url), "utf8");
const KEY = "site.watchlist";

/** A Supabase client over one in-memory watchlist_items table. */
const fakeClient = (rows = [], userId = "alice", failures = {}, limit = Infinity) => {
    const calls = [];
    const result = (error, data = null) => Promise.resolve({ data, error });
    return {
        rows,
        calls,
        from(table) {
            assert.equal(table, "watchlist_items");
            return {
                select(columns) {
                    calls.push(["select", columns]);
                    if (failures.select) return result(failures.select);
                    return result(null, rows.filter(r => r.user_id === userId).map(r => ({ symbol: r.symbol })));
                },
                upsert(items, options) {
                    calls.push(["upsert", items.map(i => i.symbol), options]);
                    if (failures.upsert) return result(failures.upsert);
                    // Like the database's row limit trigger: one statement, all or nothing.
                    const mine = rows.filter(r => r.user_id === userId).length;
                    const added = items.filter(({ symbol }) => !rows.some(r => r.user_id === userId && r.symbol === symbol)).length;
                    if (mine + added > limit) {
                        return result({ code: "23514", message: `You can keep at most ${limit} entries here.` });
                    }
                    items.forEach(({ symbol }) => {
                        if (!rows.some(r => r.user_id === userId && r.symbol === symbol)) rows.push({ user_id: userId, symbol });
                    });
                    return result(null);
                },
                insert({ symbol }) {
                    calls.push(["insert", symbol]);
                    if (failures.insert) return result(failures.insert);
                    if (rows.some(r => r.user_id === userId && r.symbol === symbol)) {
                        return result({ code: "23505", message: "duplicate key" });
                    }
                    rows.push({ user_id: userId, symbol });
                    return result(null);
                },
                delete() {
                    return {
                        eq(column, value) {
                            calls.push(["delete", value]);
                            assert.equal(column, "symbol");
                            if (failures.delete) return result(failures.delete);
                            const index = rows.findIndex(r => r.user_id === userId && r.symbol === value);
                            if (index >= 0) rows.splice(index, 1);
                            return result(null);
                        }
                    };
                }
            };
        }
    };
};

/** Load watchlist.js; returns its Watchlist and the sandbox's storage. */
const start = async ({ stored, user = null, client = null } = {}) => {
    const storage = new Map(stored === undefined ? [] : [[KEY, JSON.stringify(stored)]]);
    const listeners = {};
    const sandbox = {
        console,
        setTimeout,
        clearTimeout,
        localStorage: {
            getItem: key => (storage.has(key) ? storage.get(key) : null),
            setItem: (key, value) => storage.set(key, String(value))
        },
        addEventListener: (type, listener) => { (listeners[type] ||= []).push(listener); },
        Site: { root: "https://example.test/", user: () => user },
        Auth: client ? { ready: Promise.resolve(client) } : undefined
    };
    sandbox.window = sandbox;
    vm.runInNewContext(SOURCE, sandbox);
    const { Watchlist } = sandbox;
    await Watchlist.ready();
    const saved = () => JSON.parse(storage.get(KEY) || "null");
    const fire = (type, event) => (listeners[type] || []).forEach(listener => listener(event));
    return { Watchlist, saved, storage, fire, sandbox };
};

const plain = value => JSON.parse(JSON.stringify(value));

test("a guest's stars are kept in this browser", async () => {
    const { Watchlist, saved } = await start();
    assert.deepEqual(plain(Watchlist.list()), []);
    assert.equal(await Watchlist.toggle("AAPL"), true);
    assert.equal(await Watchlist.add("brk-b"), true);
    assert.equal(Watchlist.has("AAPL"), true);
    assert.deepEqual(saved(), { owner: null, symbols: ["AAPL", "brk-b"] });
    assert.equal(await Watchlist.toggle("AAPL"), false);
    assert.deepEqual(plain(Watchlist.list()), ["brk-b"]);
    assert.equal(Watchlist.status().status, "guest");
});

test("odd symbols are refused and bad stored data is cleaned", async () => {
    const { Watchlist } = await start({ stored: { owner: 7, symbols: ["MSFT", "MSFT", "<b>", "", null, "ES=F"] } });
    assert.deepEqual(plain(Watchlist.list()), ["ES=F", "MSFT"]);
    await assert.rejects(Watchlist.add("<script>"), /Not a symbol/);
});

test("guest stars are added to the account at the first sign-in", async () => {
    const client = fakeClient([{ user_id: "alice", symbol: "MSFT" }, { user_id: "bob", symbol: "TSLA" }]);
    const { Watchlist, saved } = await start({
        stored: { owner: null, symbols: ["AAPL", "MSFT"] },
        user: { id: "alice" },
        client
    });
    assert.deepEqual(plain(Watchlist.list()), ["AAPL", "MSFT"]);
    assert.deepEqual(saved(), { owner: "alice", symbols: ["AAPL", "MSFT"] });
    const upsert = client.calls.find(call => call[0] === "upsert");
    assert.deepEqual(plain(upsert), ["upsert", ["AAPL"], { onConflict: "user_id,symbol", ignoreDuplicates: true }]);
    assert.equal(Watchlist.status().status, "synced");
});

test("the account wins over this user's copy, and another user's copy is replaced", async () => {
    // Removed on another device: the copy still has it, the account does not.
    let client = fakeClient([{ user_id: "alice", symbol: "NVDA" }]);
    let { Watchlist } = await start({ stored: { owner: "alice", symbols: ["AAPL", "NVDA"] }, user: { id: "alice" }, client });
    assert.deepEqual(plain(Watchlist.list()), ["NVDA"]);
    assert.equal(client.calls.some(call => call[0] === "upsert"), false);

    client = fakeClient([{ user_id: "alice", symbol: "NVDA" }]);
    ({ Watchlist } = await start({ stored: { owner: "bob", symbols: ["TSLA"] }, user: { id: "alice" }, client }));
    assert.deepEqual(plain(Watchlist.list()), ["NVDA"]);
    assert.equal(client.rows.some(r => r.symbol === "TSLA"), false);
});

test("signed-in changes go to the account", async () => {
    const client = fakeClient([]);
    const { Watchlist } = await start({ user: { id: "alice" }, client });
    await Watchlist.add("AAPL");
    await Watchlist.add("0005.HK");
    await Watchlist.remove("AAPL");
    assert.deepEqual(client.rows.map(r => r.symbol), ["0005.HK"]);
    assert.deepEqual(plain(Watchlist.list()), ["0005.HK"]);
});

test("a symbol another tab already added is not an error", async () => {
    const client = fakeClient([]);
    const { Watchlist } = await start({ user: { id: "alice" }, client });
    client.rows.push({ user_id: "alice", symbol: "AAPL" });
    assert.equal(await Watchlist.add("AAPL"), true);
    assert.equal(Watchlist.status().status, "synced");
});

test("a failed change is undone and reported", async () => {
    const client = fakeClient([], "alice", { insert: { code: "23514", message: "You can keep at most 500 entries here." } });
    const { Watchlist, saved } = await start({ user: { id: "alice" }, client });
    const changes = [];
    Watchlist.onChange((symbols, state) => changes.push([plain(symbols), state.status]));
    assert.equal(await Watchlist.add("AAPL"), false);
    assert.deepEqual(plain(Watchlist.list()), []);
    assert.deepEqual(saved().symbols, []);
    assert.deepEqual(plain(Watchlist.status()), { status: "error", detail: "You can keep at most 500 entries here." });
    // Shown as added at once, then taken back.
    assert.deepEqual(changes.map(change => change[0]), [["AAPL"], []]);
});

test("an expired session asks to log in again", async () => {
    const client = fakeClient([], "alice", { select: { message: "JWT expired" } });
    const { Watchlist } = await start({ stored: { owner: "alice", symbols: ["AAPL"] }, user: { id: "alice" }, client });
    assert.equal(Watchlist.status().status, "error");
    assert.match(Watchlist.status().detail, /Log in again/);
    // The copy is kept, not wiped, while the account cannot be read.
    assert.deepEqual(plain(Watchlist.list()), ["AAPL"]);
});

test("signed in but accounts unreachable: changes are refused, not lost later", async () => {
    // No Auth and no document: loading auth.js fails.
    const { Watchlist } = await start({ stored: { owner: "alice", symbols: ["AAPL"] }, user: { id: "alice" } });
    assert.equal(Watchlist.status().status, "error");
    await assert.rejects(Watchlist.add("MSFT"));
    assert.deepEqual(plain(Watchlist.list()), ["AAPL"]);
});

test("signing out clears the account's copy", async () => {
    const { Watchlist, saved } = await start({ stored: { owner: "alice", symbols: ["AAPL"] }, user: null });
    assert.deepEqual(plain(Watchlist.list()), []);
    assert.deepEqual(saved(), { owner: null, symbols: [] });
});

test("a change in another tab is picked up", async () => {
    const { Watchlist, storage, fire } = await start();
    const seen = [];
    Watchlist.onChange(symbols => seen.push(plain(symbols)));
    storage.set(KEY, JSON.stringify({ owner: null, symbols: ["XOM"] }));
    fire("storage", { key: KEY });
    assert.deepEqual(plain(Watchlist.list()), ["XOM"]);
    assert.deepEqual(seen, [["XOM"]]);
});

test("merge rules", async () => {
    const { Watchlist } = await start();
    const merge = (local, server, user) => plain(Watchlist.merge(local, server, user));
    assert.deepEqual(merge({ owner: null, symbols: ["A", "B"] }, ["B", "C"], "u"), { symbols: ["A", "B", "C"], upload: ["A"] });
    assert.deepEqual(merge({ owner: "u", symbols: ["A"] }, ["C"], "u"), { symbols: ["C"], upload: [] });
    assert.deepEqual(merge({ owner: "v", symbols: ["A"] }, ["C"], "u"), { symbols: ["C"], upload: [] });
});

test("over the account's limit, the stars that fit are added and the rest named", async () => {
    const client = fakeClient([{ user_id: "alice", symbol: "MSFT" }], "alice", {}, 3);
    const { Watchlist, saved } = await start({
        stored: { owner: null, symbols: ["AAPL", "AMZN", "GOOG", "MSFT", "NVDA"] },
        user: { id: "alice" },
        client
    });
    assert.deepEqual(plain(Watchlist.list()), ["AAPL", "AMZN", "MSFT"]);
    assert.deepEqual(saved(), { owner: "alice", symbols: ["AAPL", "AMZN", "MSFT"] });
    assert.deepEqual(plain(client.calls.filter(c => c[0] === "upsert").map(c => c[1])), [["AAPL", "AMZN", "GOOG", "NVDA"], ["AAPL", "AMZN"]]);
    const status = plain(Watchlist.status());
    assert.equal(status.status, "error");
    assert.equal(status.detail, "You can keep at most 3 entries here. 2 stars saved in this browser were not added: GOOG, NVDA.");
});

test("an account already at its limit takes none, and many left out are counted", async () => {
    const symbols = Array.from({ length: 13 }, (_, i) => `S${String(i).padStart(2, "0")}`);
    const client = fakeClient([{ user_id: "alice", symbol: "MSFT" }], "alice", {}, 1);
    const { Watchlist } = await start({ stored: { owner: null, symbols }, user: { id: "alice" }, client });
    assert.deepEqual(plain(Watchlist.list()), ["MSFT"]);
    assert.equal(client.calls.filter(c => c[0] === "upsert").length, 1, "no second upload when nothing fits");
    assert.match(Watchlist.status().detail, /13 stars saved in this browser were not added: S00, S01, .*S09 and 3 more\.$/);
});

test("other upload errors still stop the sync", async () => {
    const client = fakeClient([], "alice", { upsert: { message: "network down" } });
    const { Watchlist, saved } = await start({ stored: { owner: null, symbols: ["AAPL"] }, user: { id: "alice" }, client });
    assert.equal(Watchlist.status().status, "error");
    assert.deepEqual(saved(), { owner: null, symbols: ["AAPL"] }, "the browser keeps its stars to try again");
});
