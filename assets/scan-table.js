/* The Tabulator table on the scan pages and the Combined Scan page.

   Load it after site.js, watchlist.js and Tabulator.
   - Header filters: text, and numbers such as >1, 0+ or 0-3.
   - Score tints and price formatting.
   - Star and Symbol stay in view when scrolling sideways. On phones the
     Score Sum comes next, and the name sits under the symbol.
   - Sorting and filters are kept in the address (?sort=field:desc and
     f.<field>=<filter>), so a view can be shared or bookmarked.
   - Download CSV saves the rows and columns on screen.
   - A page may name where each symbol opens, in
     <meta name="scan-symbol-href" content="/path/{symbol}">. Links the page
     gives a symbol (a sector ETF's own scan) then move to its name. */
(() => {
    "use strict";

    const PHONE = "(max-width: 560px)";
    const FILTER_PREFIX = "f.";

    /* ---------- header filters ---------- */
    // "=AAPL" matches the whole text; anything else matches a part of it.
    const textFilter = (headerValue, rowValue) => {
        const query = String(headerValue ?? "").trim().toLowerCase();
        const value = String(rowValue ?? "").toLowerCase();
        return query.length > 1 && query.startsWith("=")
            ? value.trim() === query.slice(1).trim()
            : value.includes(query);
    };

    const NUMBER = "[+-]?(?:[0-9]+(?:[.][0-9]*)?|[.][0-9]+)";
    const RANGE = new RegExp(`^(${NUMBER}) *- *(${NUMBER})$`);
    const COMPARISON = new RegExp(`^(>=|<=|>|<|=)? *(${NUMBER}) *([+-]?)$`);

    const numericFilter = (headerValue, rowValue) => {
        const query = String(headerValue ?? "").trim();
        if (!query) return true;
        if (rowValue === null || rowValue === undefined || rowValue === "") return false;
        const value = Number(String(rowValue).replace(/,/g, ""));
        if (!Number.isFinite(value)) return false;

        const range = query.match(RANGE);
        if (range) return value >= Number(range[1]) && value <= Number(range[2]);

        const match = query.match(COMPARISON);
        if (!match) return false;
        const [, operator, thresholdText, suffix] = match;
        const threshold = Number(thresholdText);
        if (suffix) {
            if (operator) return false;
            return suffix === "+" ? value > threshold : value < threshold;
        }
        switch (operator) {
            case ">": return value > threshold;
            case ">=": return value >= threshold;
            case "<": return value < threshold;
            case "<=": return value <= threshold;
            default: return value === threshold;
        }
    };

    /* ---------- cells ---------- */
    const TINTS = ["highlight-positive", "highlight-negative", "highlight-neutral"];
    const tint = (cell, name) => {
        const element = cell.getElement();
        element.classList.remove(...TINTS);
        if (name) element.classList.add(name);
    };
    const text = value => document.createTextNode(String(value ?? ""));

    const scoreFormatter = cell => {
        const value = cell.getValue();
        const isNumber = typeof value === "number" && Number.isFinite(value);
        tint(cell, isNumber ? TINTS[value > 0 ? 0 : value < 0 ? 1 : 2] : null);
        return isNumber ? value : text(value);
    };
    const stateFormatter = cell => {
        const value = String(cell.getValue() ?? "").trim().toLowerCase();
        tint(cell, value.startsWith("above") ? TINTS[0] : value.startsWith("below") ? TINTS[1] : null);
        return text(cell.getValue());
    };
    // 100 and up: 2 decimals. Smaller prices: 5 significant figures.
    const closeFormatter = cell => {
        const value = cell.getValue();
        if (typeof value !== "number" || !Number.isFinite(value)) return text(value);
        if (Number(value.toFixed(2)) === value) return value;
        if (Math.abs(value) >= 100) return value.toFixed(2);
        return Number(value.toPrecision(5));
    };
    const linkOrText = (value, href) => {
        if (!href) return text(value);
        const link = document.createElement("a");
        link.href = href;
        link.textContent = String(value ?? "");
        return link;
    };
    const symbolFormatter = (hrefFor, phone, nameHrefFor = null) => cell => {
        const symbol = String(cell.getValue() ?? "").trim();
        const node = linkOrText(symbol, hrefFor ? hrefFor(symbol) : null);
        const name = phone ? cell.getRow().getData().Name : null;
        if (!name) return node;
        const box = document.createElement("div");
        const small = document.createElement("small");
        small.className = "cell-name";
        small.append(linkOrText(name, nameHrefFor ? nameHrefFor(symbol) : null));
        box.append(node, small);
        return box;
    };
    const nameFormatter = nameHrefFor => cell => {
        const symbol = String(cell.getRow().getData().Symbol ?? "").trim();
        return linkOrText(cell.getValue(), nameHrefFor(symbol));
    };

    /** A symbol's address from a page's template, e.g. "/#/symbol/{symbol}".
        Only paths on this site: anything else gives null. */
    const templateHref = (template, symbol) => {
        const value = String(template ?? "").trim();
        if (!/^\/(?!\/)/.test(value) || !value.includes("{symbol}")) return null;
        return value.split("{symbol}").join(encodeURIComponent(symbol));
    };
    const pageTemplate = () => {
        const meta = typeof document !== "undefined" && document.querySelector('meta[name="scan-symbol-href"]');
        return meta ? meta.getAttribute("content") : null;
    };

    /* ---------- columns ---------- */
    const textColumn = (title, field, extra = {}) => ({
        title, field, headerFilter: "input", headerFilterFunc: textFilter, ...extra
    });
    const numberColumn = (title, field, extra = {}) => ({
        title, field, sorter: "number", hozAlign: "right", headerFilter: "input",
        headerFilterFunc: numericFilter, formatter: scoreFormatter, ...extra
    });

    /** Symbol first. On phones the main score is next, Close and Name are last. */
    const arrange = (columns, { phone = false, mainField = null } = {}) => {
        const take = field => columns.filter(column => column.field === field);
        const symbol = take("Symbol");
        const first = phone && mainField ? take(mainField) : [];
        const last = phone ? [...take("Close"), ...take("Name")] : [];
        const placed = new Set([...symbol, ...first, ...last]);
        return [...symbol, ...first, ...columns.filter(column => !placed.has(column)), ...last];
    };
    /** Phone headings: "1D<br>Cloud Score" -> "1D", unless two would look alike. */
    const shortTitles = titles => {
        const short = titles.map(title => title.replace(/^(\d+[HDWMY])<br>.*$/, "$1"));
        return new Set(short).size === new Set(titles).size ? short : titles;
    };
    const leaves = columns => columns.flatMap(column => (column.columns ? leaves(column.columns) : [column]));

    /* ---------- sorting and filters in the address ---------- */
    const readState = (search, fields) => {
        const params = new URLSearchParams(search);
        const [, field, dir] = (params.get("sort") || "").match(/^(.+):(asc|desc)$/) || [];
        return {
            sort: field && fields.includes(field) ? { column: field, dir } : null,
            filters: fields
                .map(name => ({ field: name, value: (params.get(FILTER_PREFIX + name) || "").trim() }))
                .filter(filter => filter.value)
        };
    };
    /** The address's query with this state; other parameters are kept. */
    const writeState = (search, { sort, filters }, defaultSort) => {
        const params = new URLSearchParams(search);
        [...params.keys()]
            .filter(key => key === "sort" || key.startsWith(FILTER_PREFIX))
            .forEach(key => params.delete(key));
        if (sort && !(defaultSort && sort.column === defaultSort.column && sort.dir === defaultSort.dir)) {
            params.set("sort", `${sort.column}:${sort.dir}`);
        }
        filters.forEach(({ field, value }) => {
            const trimmed = String(value ?? "").trim();
            if (trimmed) params.set(FILTER_PREFIX + field, trimmed);
        });
        const query = params.toString();
        return query ? `?${query}` : "";
    };

    /* ---------- the buttons above the table ---------- */
    const button = (label, onClick) => {
        const node = document.createElement("button");
        node.type = "button";
        node.className = "button";
        node.textContent = label;
        node.addEventListener("click", onClick);
        return node;
    };
    const fileName = title => `${title.split("|")[0].replace(/&/g, "").toLowerCase()
        .replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "") || "scan"}.csv`;

    const wireFilterGuide = () => {
        const dialog = document.querySelector("[data-search-help-dialog]");
        const opener = document.querySelector("[data-search-help-open]");
        if (!dialog || !opener) return;
        opener.addEventListener("click", () => dialog.showModal());
        // A click on the backdrop closes it.
        dialog.addEventListener("click", event => {
            if (event.target !== dialog) return;
            const box = dialog.getBoundingClientRect();
            if (event.clientX < box.left || event.clientX > box.right
                || event.clientY < box.top || event.clientY > box.bottom) dialog.close();
        });
    };

    /** Tabulator's roles, made valid: its header wrapper is a second rowgroup
        around the header rowgroup, and its focusable scrolling body sits
        between the grid and the rows with no role. */
    const fixRoles = host => {
        const header = host.querySelector(".tabulator-header");
        if (header) header.setAttribute("role", "presentation");
        // The scrolling body stays focusable (keyboard scrolling) as the rows'
        // rowgroup; the table inside it, also a rowgroup, steps aside.
        const body = host.querySelector(".tabulator-tableholder");
        if (body) body.setAttribute("role", "rowgroup");
        const rows = host.querySelector(".tabulator-table");
        if (rows) rows.setAttribute("role", "presentation");
    };

    /* ---------- the table ----------
       columns() returns fresh column definitions: the table is built again
       when the screen crosses the phone width. */
    const create = ({ element, data, columns, defaultSort, mainField = defaultSort.column, symbolHref = null }) => {
        const host = document.querySelector(element);
        const phoneQuery = window.matchMedia(PHONE);
        // The page controls go below the table, not inside it: inside, they
        // break the table's grid role for screen readers (only rows belong there).
        const pager = document.createElement("div");
        pager.className = "tabulator scan-pager";
        const pagerFooter = document.createElement("div");
        pagerFooter.className = "tabulator-footer";
        pager.append(pagerFooter);
        host.after(pager);
        let table = null;
        let ready = false;
        let timer = 0;
        // With the page's own symbol address, the link given here moves to the name.
        const template = pageTemplate();
        const nameHref = template && templateHref(template, "X") ? symbolHref : null;
        const linkFor = template && templateHref(template, "X") ? (symbol => templateHref(template, symbol)) : symbolHref;

        const bar = document.createElement("div");
        bar.className = "table-actions";
        const count = document.createElement("p");
        count.className = "table-count";
        count.setAttribute("role", "status");
        const clear = button("Clear filters", () => table.clearHeaderFilter());
        clear.hidden = true;
        const copy = button("Copy link", async () => {
            save();
            let message = "Link copied";
            try { await navigator.clipboard.writeText(location.href); } catch (error) { message = "Copy the address bar"; }
            copy.textContent = message;
            setTimeout(() => { copy.textContent = "Copy link"; }, 2500);
        });
        const download = button("Download CSV", () =>
            table.download("csv", fileName(document.title), { bom: true }));
        bar.append(count, clear, copy, download);
        host.before(bar);

        const currentState = () => {
            const [sorter] = table.getSorters();
            return {
                sort: sorter ? { column: sorter.field, dir: sorter.dir } : null,
                filters: table.getHeaderFilters().map(({ field, value }) => ({ field, value }))
            };
        };
        const save = () => {
            clearTimeout(timer);
            if (!ready) return;
            const query = writeState(location.search, currentState(), defaultSort);
            if (query === location.search) return;
            // Pages opened from disk may not change their address.
            try { history.replaceState(null, "", `${location.pathname}${query}${location.hash}`); } catch (error) { /* keep going */ }
        };
        const saveSoon = () => { clearTimeout(timer); timer = setTimeout(save, 250); };
        const showCount = shown => {
            count.textContent = shown === data.length ? "" : `${shown.toLocaleString()} of ${data.length.toLocaleString()} symbols`;
            clear.hidden = !ready || table.getHeaderFilters().length === 0;
        };

        const build = () => {
            const phone = phoneQuery.matches;
            const list = arrange(columns(), { phone, mainField });
            const fields = leaves(list).map(column => column.field);
            leaves(list).forEach(column => {
                column.titleDownload ??= column.field;
                // Each filter box needs a name for screen readers.
                if (column.headerFilter) {
                    column.headerFilterParams = {
                        ...(column.headerFilterParams || {}),
                        elementAttributes: { "aria-label": `Filter ${column.field}` }
                    };
                }
            });
            if (phone) {
                const titles = shortTitles(list.map(column => column.title));
                list.forEach((column, index) => {
                    column.title = titles[index];
                    if (/ Score Sum$/.test(column.field)) column.title = "Score<br>Sum";
                });
                // Rows are two lines high; Symbol fills both.
                leaves(list).filter(column => column.field !== "Symbol")
                    .forEach(column => { column.vertAlign = "middle"; });
            }
            const symbol = list.find(column => column.field === "Symbol");
            if (symbol) {
                Object.assign(symbol, { frozen: true, formatter: symbolFormatter(linkFor, phone, nameHref) });
                if (phone) symbol.width = 118;
            }
            const name = nameHref && list.find(column => column.field === "Name");
            if (name) name.formatter = nameFormatter(nameHref);
            if (window.Watchlist) {
                list.unshift({
                    ...Watchlist.starColumn({ frozen: true }),
                    download: false,
                    ...(phone ? { width: 38, minWidth: 38 } : {})
                });
            }
            const state = readState(location.search, fields);
            ready = false;
            const next = new Tabulator(element, {
                data,
                columns: list,
                layout: "fitDataTable",
                responsiveLayout: false,
                pagination: true,
                paginationElement: pagerFooter,
                paginationSize: 50,
                paginationSizeSelector: [25, 50, 100, true],
                // A copy: Tabulator changes the object it is given.
                initialSort: [{ ...(state.sort || defaultSort) }],
                initialHeaderFilter: state.filters,
                downloadConfig: { columnGroups: false },
                placeholder: "No matching rows"
            });
            table = next;
            next.on("tableBuilt", () => {
                if (table !== next) return;
                fixRoles(host);
                ready = true;
                showCount(next.getDataCount("active"));
                save();
            });
            next.on("dataFiltered", (filters, rows) => {
                if (table !== next || !ready) return;
                showCount(rows.length);
                saveSoon();
            });
            next.on("dataSorted", () => { if (table === next && ready) saveSoon(); });
        };

        const rebuild = () => {
            save();
            const starredOnly = Boolean(window.Watchlist && Watchlist.isFiltered(table));
            const old = table;
            table = null;
            old.destroy();
            pagerFooter.replaceChildren();   // outside the table, so destroy() leaves it
            build();
            if (starredOnly) table.on("tableBuilt", () => Watchlist.toggleFilter(table));
        };
        phoneQuery.addEventListener("change", rebuild);
        build();

        return {
            get table() { return table; },
            destroy() {
                save();
                phoneQuery.removeEventListener("change", rebuild);
                ready = false;
                const old = table;
                table = null;
                old.destroy();
                bar.remove();
                pager.remove();
            }
        };
    };

    /* ---------- a generated scan page (cloud_signal/mvc/html_creator.py) ---------- */
    const page = ({ data, columns, sectorScan = null, sectorSymbols = [] }) => {
        wireFilterGuide();
        const definitions = () => columns.map(({ title, field, sorter }) => {
            if (sorter !== "number") return textColumn(title, field, /state/i.test(field) ? { formatter: stateFormatter } : {});
            return numberColumn(title, field, field === "Close" ? { formatter: closeFormatter } : {});
        });
        const scores = columns.filter(column => column.sorter === "number" && column.field !== "Close");
        return create({
            element: "#dataTableTabulator",
            data,
            columns: definitions,
            defaultSort: { column: columns[columns.length - 1].field, dir: "desc" },
            mainField: scores.length ? scores[scores.length - 1].field : null,
            // On "All sectors", each ETF links to the scan of its companies.
            symbolHref: sectorScan && (symbol => (sectorSymbols.includes(symbol)
                ? Site.page(`scans/${symbol.toLowerCase()}/${sectorScan}`) : null))
        });
    };

    window.ScanTable = Object.freeze({
        textFilter, numericFilter, closeFormatter, textColumn, numberColumn,
        arrange, shortTitles, readState, writeState, fileName, wireFilterGuide, templateHref, create, page
    });
})();
