const assert = require("node:assert/strict");
const { existsSync, readFileSync } = require("node:fs");
const { resolve } = require("node:path");
const { test } = require("node:test");
const vm = require("node:vm");

const base = resolve(__dirname, "../ury/ury/report/cancelled_kot's/cancelled_kot's");
const doc = JSON.parse(readFileSync(base + ".json", "utf8"));
const script = existsSync(base + ".js") ? readFileSync(base + ".js", "utf8") : "";
const start = "2026-01-03";
const end = "2026-01-05";

for (const [label, route] of Object.entries({
    standard: { from_date: start, to_date: end },
    mixedStart: { from_date: start, end_date: end },
    mixedEnd: { start_date: start, to_date: end },
    legacy: { start_date: start, end_date: end },
    omitted: {},
})) {
    test("Desk date filters on the " + label + " route", async () => {
        const report = { report_doc: doc };
        const frappe = { query_reports: {}, query_report: report, route_options: { ...route } };
        vm.runInNewContext(script, { frappe, __: (text) => text });
        const settings = frappe.query_reports[doc.name] || {};
        const values = {};
        const controls = (settings.filters || doc.filters).map(df => ({
            df, get_value: () => values[df.fieldname],
            set_value: async value => { values[df.fieldname] = value; },
        }));
        report.get_filter = name => controls.find(f => f.df.fieldname === name);
        report.get_filter_value = name => report.get_filter(name)?.get_value();

        // QueryReport.refresh_report sets only declared route fields and clears
        // route_options before awaiting onload and checking mandatory filters.
        for (const control of controls) {
            if (Object.hasOwn(route, control.df.fieldname)) await control.set_value(route[control.df.fieldname]);
        }
        frappe.route_options = null;
        await settings.onload?.(report);
        for (const { df, get_value } of controls) {
            if (df.reqd || df.mandatory) assert.ok(get_value(), "Filter missing: " + df.fieldname);
        }
        const active = Object.fromEntries(Object.entries(values).filter(([, value]) => value));
        assert.deepEqual(active, label === "omitted" ? {} : { start_date: start, end_date: end });
        assert.deepEqual(Array.from(controls).filter(f => !f.df.hidden).map(f => f.df.fieldname).sort(),
            ["branch", "end_date", "start_date"]);
    });
}
