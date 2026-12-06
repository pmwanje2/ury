frappe.query_reports["Cancelled KOT's"] = {
    filters: [
        { fieldname: "branch", fieldtype: "Data", label: __("Branch") },
        { fieldname: "start_date", fieldtype: "Date", label: __("From Date") },
        { fieldname: "end_date", fieldtype: "Date", label: __("To Date") },
        { fieldname: "from_date", fieldtype: "Date", label: __("From Date"), hidden: 1 },
        { fieldname: "to_date", fieldtype: "Date", label: __("To Date"), hidden: 1 },
    ],

    async onload(report) {
        // Desk has already populated the declared route controls. Consume each
        // alias once so later edits to the visible dates reach the server.
        for (const [alias, field] of [["from_date", "start_date"], ["to_date", "end_date"]]) {
            const control = report.get_filter(alias);
            const value = control.get_value();
            if (value) {
                await report.get_filter(field).set_value(value);
                await control.set_value(null);
            }
        }
    },
};
