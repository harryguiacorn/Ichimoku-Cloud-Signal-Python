// Tests for lab/lab.js, run with `node --test tests/js`.
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import vm from "node:vm";

const node = () => ({ style: {}, dataset: {}, classList: { add() {}, remove() {} }, append() {}, setAttribute() {}, addEventListener() {} });
const sandbox = {
    URL, URLSearchParams, console,
    location: { protocol: "https:", hostname: "example.com", href: "https://example.com/lab/", search: "", pathname: "/lab/" },
    document: { ...node(), documentElement: node(), body: node(), createElement: node, querySelector: () => null, querySelectorAll: () => [] },
    addEventListener() {}, Site: { isLocal: false, fetchCache: () => () => Promise.resolve() }
};
sandbox.window = sandbox;
vm.createContext(sandbox);
vm.runInContext(`${readFileSync(new URL("../../lab/lab.js", import.meta.url), "utf8")}\n;globalThis.__lab = Lab;`, sandbox);
const { monthlyOr15D } = sandbox.__lab;

test("the 1M column falls back to 15-day bars only when a market has no monthly ones", () => {
    const kraken = new Map([["cloud.15D.bull", [null, 6]], ["cloud.1W.bull", [10]]]);
    const stocks = new Map([["cloud.1M.bull", [72]]]);
    assert.equal(monthlyOr15D(kraken, "cloud", "1M"), "15D");
    assert.equal(monthlyOr15D(kraken, "cloud", "1W"), "1W");
    assert.equal(monthlyOr15D(stocks, "cloud", "1M"), "1M");
    assert.equal(monthlyOr15D(new Map(), "cloud", "1M"), "1M");
});
