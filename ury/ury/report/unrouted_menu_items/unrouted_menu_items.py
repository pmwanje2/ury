"""List routing diagnostics for active rows on menus visible to the caller."""

import frappe

from ury.ury.api.ury_kot_routing_coverage import routing_status


def _routed_by(row):
    if row["tier"] == "item_group":
        group = row["item_group"]
        label = f"Item Group {group}"
        if row["matched_group"] != group:
            label += f", inherited from {row['matched_group']}"
        return label
    return {"override": "Routing Override", "exact": "Exact Item Configuration"}.get(row["tier"], "")


def _fix(row):
    if row["routed"]:
        return ""
    if row["reason_code"] == "PRODUCTION_UNIT_DISABLED":
        return "Enable the production unit or configure an enabled failover station."
    if row["reason_code"] == "ROUTING_AMBIGUOUS":
        return "Resolve conflicting routing rules for this item in the branch."
    return "Map the item or its item group to an enabled production unit in this branch."


def execute(filters=None):
    filters = filters or {}
    menu_filters = {"enabled": 1}
    if filters.get("branch"):
        menu_filters["branch"] = filters["branch"]
    if filters.get("menu"):
        menu_filters["name"] = filters["menu"]
    menus = frappe.get_list("URY Menu", filters=menu_filters, fields=["name", "branch"],
                            limit_page_length=0, order_by="branch, name")
    show_routed = str(filters.get("show_routed")) in ("1", "True")
    data = []
    for menu in menus:
        items = frappe.get_all("URY Menu Item", filters={
            "parent": menu["name"], "parenttype": "URY Menu", "parentfield": "items", "disabled": 0,
        }, fields=["idx", "item", "item_name"], order_by="idx")
        diagnostics = {r["item_code"]: r for r in routing_status(menu["branch"], [i["item"] for i in items])}
        for item in items:
            row = diagnostics.get(item["item"])
            if not row or (row["routed"] and not show_routed):
                continue
            data.append(dict(branch=menu["branch"], menu=menu["name"], row=item["idx"], item=item["item"],
                             item_name=item["item_name"], item_group=row["item_group"],
                             status="Routed" if row["routed"] else "Unrouted", routed_by=_routed_by(row),
                             stations=", ".join(row["units"]), fix=_fix(row)))
    return COLUMNS, data


COLUMNS = [
    dict(label="Branch", fieldname="branch", fieldtype="Link", options="Branch", width=140),
    dict(label="Menu", fieldname="menu", fieldtype="Link", options="URY Menu", width=140),
    dict(label="Row", fieldname="row", fieldtype="Int", width=60),
    dict(label="Item", fieldname="item", fieldtype="Link", options="Item", width=140),
    dict(label="Item Name", fieldname="item_name", fieldtype="Data", width=180),
    dict(label="Item Group", fieldname="item_group", fieldtype="Link", options="Item Group", width=140),
    dict(label="Status", fieldname="status", fieldtype="Data", width=100),
    dict(label="Routed by", fieldname="routed_by", fieldtype="Data", width=260),
    dict(label="Stations", fieldname="stations", fieldtype="Data", width=180),
    dict(label="Fix", fieldname="fix", fieldtype="Data", width=360),
]
