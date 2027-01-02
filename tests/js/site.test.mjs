// Tests for assets/site.js, run with `node --test tests/js/*.test.mjs`.
// The script runs in a sandbox with a very small fake DOM.
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import vm from "node:vm";

const read = path => readFileSync(new URL(`../../${path}`, import.meta.url), "utf8");
const SOURCE = read("assets/site.js");

class FakeNode {
    constructor(tag, attributes = {}) {
        Object.assign(this, { tag, attributes, children: [], listeners: {}, hidden: false, dataset: {}, className: "" });
        this.classList = { add: () => {} };
    }
    append(...nodes) { this.children.push(...nodes); }
    replaceChildren(...nodes) { this.children = nodes; }
    after(node) { this.next = node; }
    insertAdjacentHTML() {}
    setAttribute(name, value) { this.attributes[name] = String(value); }
    getAttribute(name) { return this.attributes[name] ?? null; }
    addEventListener(type, listener) { (this.listeners[type] ||= []).push(listener); }
    fire(type, event = {}) { (this.listeners[type] || []).forEach(listener => listener(event)); }
    cloneNode() { return new FakeNode(this.tag, { ...this.attributes }); }
    contains(node) { return node === this || this.children.some(child => child.contains?.(node)); }
    querySelectorAll(selector) {
        return this.children.flatMap(child => [
            ...(child.tag === selector ? [child] : []), ...(child.querySelectorAll?.(selector) || [])
        ]);
    }
    querySelector(selector) { return this.querySelectorAll(selector)[0] || null; }
    focus() { FakeNode.focused = this; }
}

const start = ({ fetch = () => Promise.reject(new Error("offline")), nav = null } = {}) => {
    const document = Object.assign(new FakeNode("document"), {
        readyState: "complete",
        documentElement: new FakeNode("html"),
        createElement: tag => new FakeNode(tag),
        dispatchEvent: () => {}
    });
    document.querySelector = selector => (selector === ".masthead .site-nav" ? nav : null);
    document.querySelectorAll = () => [];
    const sandbox = {
        document, fetch, URL, console, CustomEvent: class {},
        location: { protocol: "https:", hostname: "example.test", pathname: "/", href: "https://example.test/" },
        localStorage: { getItem: () => null, setItem: () => {} },
        addEventListener: () => {}
    };
    sandbox.window = sandbox;
    vm.runInNewContext(SOURCE, sandbox);
    return { Site: sandbox.Site, document };
};

const answer = (body, ok = true) => ({ ok, status: ok ? 200 : 503, text: async () => body });
const text = response => response.text();

test("a failed download is tried again, a good one is kept", async () => {
    const replies = [() => { throw new Error("offline"); }, () => answer("", false), () => answer("data")];
    let calls = 0;
    const { Site } = start({ fetch: async () => replies[calls++]() });
    const load = Site.fetchCache();

    await assert.rejects(load("a.csv", text), /offline/);
    await assert.rejects(load("a.csv", text), /a\.csv \(503\)/);
    assert.equal(await load("a.csv", text), "data");
    assert.equal(await load("a.csv", text), "data");
    assert.equal(calls, 3);
});

test("requests made at the same time share one download", async () => {
    let calls = 0;
    const { Site } = start({ fetch: async () => { calls++; return answer("data"); } });
    const load = Site.fetchCache();

    assert.deepEqual(await Promise.all([load("a", text), load("a", text)]), ["data", "data"]);
    assert.equal(calls, 1);
});

test("the pages that read scan data use the retrying download", () => {
    for (const page of ["combined.html", "breadth.html", "lab/lab.js"]) {
        assert.match(read(page), /const fetchOnce = Site\.fetchCache\(\)/, page);
    }
});

const siteNav = () => {
    const nav = new FakeNode("nav");
    nav.append(new FakeNode("a", { href: "screener.html", "aria-current": "page" }), new FakeNode("a", { href: "lab/" }));
    return nav;
};

test("narrow screens get a menu with the same links", () => {
    const nav = siteNav();
    const { document } = start({ nav });
    const [toggle, menu] = nav.next.children;

    assert.deepEqual(menu.children.map(link => link.attributes), nav.children.map(link => link.attributes));
    assert.equal(menu.hidden, true);
    assert.equal(toggle.getAttribute("aria-expanded"), "false");

    toggle.fire("click");
    assert.equal(menu.hidden, false);
    assert.equal(toggle.getAttribute("aria-expanded"), "true");
    assert.equal(FakeNode.focused, menu.children[0]);

    nav.next.fire("keydown", { key: "Escape" });
    assert.equal(menu.hidden, true);
    assert.equal(FakeNode.focused, toggle);

    toggle.fire("click");
    document.fire("click", { target: new FakeNode("main") });
    assert.equal(menu.hidden, true);
});

test("a page without site links gets no menu", () => {
    assert.doesNotThrow(() => start());
});
