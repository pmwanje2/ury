"""Operational menus available to the current user at a serving branch."""

import frappe

from ury.ury.api.ury_availability import branch_operational_menus


def visible_served_menus(branch, menu=None):
    filters = {"enabled": 1}
    if menu:
        filters["name"] = menu
    alternatives = {"branch": branch}
    referenced = branch_operational_menus(branch)
    if referenced:
        alternatives["name"] = ["in", sorted(referenced)]
    try:
        return frappe.get_list("URY Menu", filters=filters, or_filters=alternatives,
                               pluck="name", limit_page_length=0, order_by="name")
    except frappe.PermissionError:
        return []
