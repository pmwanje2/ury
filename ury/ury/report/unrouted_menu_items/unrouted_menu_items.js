frappe.query_reports["Unrouted Menu Items"] = {
    filters: [
        {fieldname: "branch", label: __("Branch"), fieldtype: "Link", options: "Branch"},
        {fieldname: "menu", label: __("Menu"), fieldtype: "Link", options: "URY Menu"},
        {fieldname: "show_routed", label: __("Show Routed"), fieldtype: "Check", default: 0},
    ],
};
