"""Resolve an optional POS Profile order-type selling Price List."""

import json


def resolve_channel_price_list(profile, order_type):
    raw = profile.get("custom_order_type_price_lists") if hasattr(profile, "get") else None
    if not isinstance(raw, (str, dict)) or not raw or not order_type:
        return None

    import frappe

    if isinstance(raw, str):
        if not raw.strip():
            return None
        try:
            raw = json.loads(raw)
        except ValueError:
            frappe.throw(frappe._("Order type price lists must be a JSON object."))
    if not isinstance(raw, dict):
        frappe.throw(frappe._("Order type price lists must be a JSON object."))

    order_type = order_type.strip()
    matches = [value for key, value in raw.items() if key.strip() == order_type]
    if not matches:
        return None
    if len(matches) != 1 or not isinstance(matches[0], str):
        frappe.throw(frappe._("Set one Price List name for this order type."))
    name = matches[0].strip()
    if not name:
        return None

    fields = ["name", "enabled", "selling"]
    if frappe.get_meta("Price List").has_field("custom_company"):
        fields.append("custom_company")
    row = frappe.db.get_value("Price List", name, fields, as_dict=True)
    if (
        not row or row.enabled != 1 or row.selling != 1
        or (row.get("custom_company") and row.custom_company != profile.get("company"))
    ):
        frappe.throw(frappe._("Set an enabled selling Price List valid for the POS Profile company."))
    return row.name
