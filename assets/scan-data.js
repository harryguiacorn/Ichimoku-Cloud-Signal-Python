/* Reading the scan CSVs in output/sum. Used by the Combined Scan page and
   the screener's symbol search. */
(() => {
    "use strict";

    /** CSV text -> { columns, records }; numbers become numbers, blanks null. */
    const parseCsv = text => {
        const rows = [];
        let row = [], field = "", quoted = false;
        for (let i = 0; i < text.length; i++) {
            const char = text[i];
            if (quoted) {
                if (char === '"' && text[i + 1] === '"') { field += '"'; i++; }
                else if (char === '"') quoted = false;
                else field += char;
            } else if (char === '"') quoted = true;
            else if (char === ",") { row.push(field); field = ""; }
            else if (char === "\n" || char === "\r") {
                if (char === "\r" && text[i + 1] === "\n") i++;
                row.push(field); rows.push(row); row = []; field = "";
            } else field += char;
        }
        if (field || row.length) { row.push(field); rows.push(row); }
        const [header = [], ...body] = rows.filter(r => r.some(cell => cell !== ""));
        return {
            columns: header,
            records: body.map(values => Object.fromEntries(header.map((name, index) => {
                const raw = (values[index] ?? "").trim();
                const number = raw === "" ? NaN : Number(raw);
                return [name, raw === "" ? null : (Number.isFinite(number) ? number : raw)];
            })))
        };
    };

    window.ScanData = Object.freeze({ parseCsv });
})();
