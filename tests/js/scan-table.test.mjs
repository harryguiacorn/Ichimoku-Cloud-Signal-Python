// Tests for assets/scan-table.js and scan-data.js, run with `node --test tests/js`.
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import vm from "node:vm";

const sandbox = { URLSearchParams };
sandbox.window = sandbox;
vm.createContext(sandbox);
for (const name of ["scan-data", "scan-table"]) {
    vm.runInContext(readFileSync(new URL(`../../assets/${name}.js`, import.meta.url), "utf8"), sandbox);
}
const { ScanTable, ScanData } = sandbox;
const plain = value => JSON.parse(JSON.stringify(value));

test("numeric filters", () => {
    const cases = [
        ["1", 1, true], ["1", 2, false], ["=1", 1, true],
        [">1", 1, false], ["1+", 2, true], [">=1", 1, true], ["<1", 0, true], ["<=1", 2, false],
        ["0+", 0, false], ["0-", -3, true], ["0-3", 3, true], ["0-3", 4, false], ["-5--1", -2, true],
        ["", null, true], ["0", null, false], ["<1", "", false], [">1+", 5, false], ["abc", 1, false],
        [">1", "1,234", true]
    ];
    for (const [query, value, expected] of cases) {
        assert.equal(ScanTable.numericFilter(query, value), expected, `${query} on ${value}`);
    }
});

test("text filters match a part, or the whole value after =", () => {
    assert.equal(ScanTable.textFilter("app", "Apple"), true);
    assert.equal(ScanTable.textFilter("=A", "AAPL"), false);
    assert.equal(ScanTable.textFilter("=a", "A"), true);
    assert.equal(ScanTable.textFilter("=", "GC=F"), true);
});

const COLUMNS = ["Symbol", "Name", "Close", "1H", "1D", "Sum"].map(field => ({ field }));
const order = options => plain(ScanTable.arrange(COLUMNS, options)).map(column => column.field);

test("on phones the score comes right after the symbol", () => {
    assert.deepEqual(order({ phone: true, mainField: "Sum" }), ["Symbol", "Sum", "1H", "1D", "Close", "Name"]);
    assert.deepEqual(order({ phone: false, mainField: "Sum" }), ["Symbol", "Name", "Close", "1H", "1D", "Sum"]);
});

test("phone headings keep only the timeframe, unless that is ambiguous", () => {
    assert.deepEqual(plain(ScanTable.shortTitles(["1H<br>Cloud Score", "15D<br>Cloud Score", "Close<br>&nbsp;"])), ["1H", "15D", "Close<br>&nbsp;"]);
    const both = ["1D<br>Direction", "1D<br>Count"];
    assert.deepEqual(plain(ScanTable.shortTitles(both)), both);
});

const FIELDS = ["Symbol", "1D Cloud Score", "Sum"];
const DEFAULT = { column: "Sum", dir: "desc" };

test("sorting and filters survive a round trip through the address", () => {
    const state = {
        sort: { column: "1D Cloud Score", dir: "asc" },
        filters: [{ field: "Symbol", value: "=A&B" }, { field: "1D Cloud Score", value: "0+" }]
    };
    const query = ScanTable.writeState("?market=sp500&sort=Sum:asc&f.Symbol=old", state, DEFAULT);
    assert.equal(new URLSearchParams(query).get("market"), "sp500");
    assert.deepEqual(plain(ScanTable.readState(query, FIELDS)), state);
});

test("the default view adds nothing to the address", () => {
    assert.equal(ScanTable.writeState("?sort=Sum:asc", { sort: DEFAULT, filters: [] }, DEFAULT), "");
});

test("unknown fields and bad sorts in the address are ignored", () => {
    const state = plain(ScanTable.readState("?sort=Nope:desc&f.Nope=1&f.Sum=%20", FIELDS));
    assert.deepEqual(state, { sort: null, filters: [] });
    assert.equal(ScanTable.readState("?sort=Sum:sideways", FIELDS).sort, null);
});

test("CSV file names come from the page title", () => {
    assert.equal(ScanTable.fileName("S&P 500 Combined Scan | Apex Investor System"), "sp-500-combined-scan.csv");
});

test("parseCsv reads quotes, blanks and numbers", () => {
    const { columns, records } = ScanData.parseCsv('Symbol,Name,Sum\r\nA,"Smith, ""J""",-3\r\nB,,\r\n');
    assert.deepEqual(plain(columns), ["Symbol", "Name", "Sum"]);
    assert.deepEqual(plain(records), [
        { Symbol: "A", Name: 'Smith, "J"', Sum: -3 }, { Symbol: "B", Name: null, Sum: null }
    ]);
});

test("a page's symbol address template fills in the symbol, on this site only", () => {
    assert.equal(ScanTable.templateHref("/#/symbol/{symbol}", "AAPL"), "/#/symbol/AAPL");
    assert.equal(ScanTable.templateHref("/#/symbol/{symbol}", "^GSPC"), "/#/symbol/%5EGSPC");
    assert.equal(ScanTable.templateHref("/#/symbol/{symbol}", "BRK B"), "/#/symbol/BRK%20B");
    assert.equal(ScanTable.templateHref("/x/{symbol}?s={symbol}", "GC=F"), "/x/GC%3DF?s=GC%3DF");
    // Other sites, protocol-relative addresses and templates without {symbol} are ignored.
    for (const bad of ["https://example.com/{symbol}", "//example.com/{symbol}", "javascript:{symbol}", "/symbol/", "", null]) {
        assert.equal(ScanTable.templateHref(bad, "AAPL"), null, String(bad));
    }
});
