// Tests for assets/screener.js, run with `node --test tests/js`.
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import vm from "node:vm";

const sandbox = {};
sandbox.window = sandbox;
vm.createContext(sandbox);
vm.runInContext(readFileSync(new URL("../../assets/screener.js", import.meta.url), "utf8"), sandbox);
const { Screener } = sandbox;

const source = (slug, timeframes, rows) => ({
    market: { slug, name: slug },
    columns: ["Symbol", "Name", "Close", ...timeframes.map(t => `${t} Cloud Score`), "Cloud Score Sum", "1D TKx Score"],
    records: rows.map(([Symbol, Name, ...scores]) => ({
        Symbol, Name, "Cloud Score Sum": scores.reduce((a, b) => a + b, 0), "1D TKx Score": 9,
        ...Object.fromEntries(timeframes.map((t, i) => [`${t} Cloud Score`, scores[i]]))
    }))
});
const STANDARD = ["1H", "1D", "1W", "1M"];
const US = [
    ["AAPL", "Apple", 5, 1, 10, 20],
    ["AA", "Alcoa", 5, 3, 10, 20],
    ["LATE", "Late Mover", 5, 4, 10, 20],
    ["DIP", "Dip Holdings", -2, 30, 10, 20],
    ["DOWN", "Down Corp", -5, -1, -10, -20],
    ["FLAT", "Pineapple Flat", 0, 0, 0, 0]
];
const rows = Screener.buildRows([
    source("sp500", STANDARD, US),
    source("nasdaq100", STANDARD, [US[0]]),
    source("kraken", ["1H", "4H", "1D", "1W", "15D"], [["XBTUSD", "Bitcoin", -1, 2, 9, 9, 9], ["ETHUSD", "Ether", 4, -2, 9, 9, 9]])
]);
const found = options => [...Screener.search(rows, options)].map(row => row.symbol);

test("a symbol in several markets is one row that links to each", () => {
    const apple = rows.filter(row => row.symbol === "AAPL");
    assert.equal(apple.length, 1);
    assert.deepEqual([...apple[0].markets].map(market => market.slug), ["sp500", "nasdaq100"]);
    assert.deepEqual(Object.keys(apple[0].scores), STANDARD);
});

test("presets", () => {
    assert.deepEqual(found({ preset: "breakouts" }), ["AAPL"]);
    assert.deepEqual(found({ preset: "breakdowns" }), ["DOWN"]);
    assert.deepEqual(found({ preset: "bearish" }), ["DOWN"]);
    // Every timeframe counts, including Kraken's 4H.
    assert.deepEqual(found({ preset: "bullish" }).sort(), ["AA", "AAPL", "LATE"]);
    // Kraken's 15-day chart stands in for the monthly one.
    assert.deepEqual(found({ preset: "pullbacks" }), ["DIP", "XBTUSD"]);
});

test("search puts the exact symbol first, then symbols, then names", () => {
    assert.deepEqual(found({ q: "aa" }), ["AA", "AAPL"]);
    assert.deepEqual(found({ q: " apple " }), ["AAPL", "FLAT"]);
    assert.deepEqual(found({ q: "nothing" }), []);
});

test("a symbol without its exchange suffix is an exact match", () => {
    const london = Screener.buildRows([source("ftse", STANDARD, [["BPCR.L", "Biopharma", 9, 9, 9, 9], ["BP.L", "BP", 1, 1, 1, 1]])]);
    assert.equal(Screener.search(london, { q: "bp" })[0].symbol, "BP.L");
});

test("search, preset and market combine", () => {
    assert.deepEqual(found({ q: "a", preset: "breakouts", market: "nasdaq100" }), ["AAPL"]);
});

test("per-sector pages are not searched twice", () => {
    const groups = [{ items: [{ cloud: "SPX500" }] }, { items: [{ cloud: "SPDR_ETFS" }, { cloud: "SPDR_ETF-XLB" }] }];
    assert.deepEqual([...Screener.marketsToSearch(groups)].map(market => market.cloud), ["SPX500", "SPDR_ETFS"]);
});

test("results come in pages of a fixed size", () => {
    const list = Array.from({ length: 32 }, (_, i) => i);
    const last = Screener.pageOf(list, 2, 15);
    assert.deepEqual([last.current, last.pages, last.from, [...last.rows]], [2, 3, 30, [30, 31]]);
    assert.equal(Screener.pageOf(list, 0, 15).rows.length, 15);
    // Fewer matches than before: stay on a page that exists.
    assert.equal(Screener.pageOf(list, 9, 15).current, 2);
    assert.equal(Screener.pageOf([], 1, 15).pages, 1);
});

test("each preset card pictures its setup and timeframes", () => {
    const plain = value => JSON.parse(JSON.stringify(value));
    const tones = id => Screener.stripOf(Screener.PRESETS.find(p => p.id === id).picture).map(s => s.tone + (s.fresh ? "*" : "")).join(" ");
    assert.equal(tones("breakouts"), "any bull* bull any");
    assert.equal(tones("breakdowns"), "any bear* bear any");
    assert.equal(tones("bullish"), "bull bull bull bull");
    assert.equal(tones("bearish"), "bear bear bear bear");
    assert.equal(tones("pullbacks"), "bear bull bull bull");
    const tags = shapes => shapes.map(s => s.tag + (s.attrs.class ? `.${s.attrs.class.replace(/ /g, ".")}` : "")).join(" ");
    assert.equal(tags(plain(Screener.presetShapes({ scene: "cross", dir: 1 }))), "polygon.pa-cloud.up polyline.pa-price polygon.pa-mark.up");
    const down = plain(Screener.presetShapes({ scene: "cross", dir: -1 }));
    assert.equal(down[0].attrs.transform, "matrix(1 0 0 -1 0 44)");
    assert.equal(tags(down[0].children), "polygon.pa-cloud.down polyline.pa-price polygon.pa-mark.down");
    assert.deepEqual(plain(Screener.presetShapes(null)), []);
    for (const preset of Screener.PRESETS) {
        const shapes = plain(Screener.presetShapes(preset.picture));
        assert.ok(shapes.length, preset.id);
        const points = list => list.flatMap(s => [...(s.attrs.points || "").split(" ").filter(Boolean).map(p => p.split(",").map(Number)), ...(s.children ? points(s.children) : [])]);
        for (const [x, y] of points(shapes)) assert.ok(x >= 0 && x <= 72 && y >= 0 && y <= 44, `${preset.id} ${x},${y}`);
    }
});
