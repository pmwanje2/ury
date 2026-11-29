"""Resolve an optional POS Profile order-type selling Price List."""

import json


def channel_price_list_name(profile, order_type):
    """Read the configured name without requiring the former channel to still be sellable."""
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
    return matches[0].strip() or None


def resolve_channel_price_list(profile, order_type, *, invoice_currency=None):
    name = channel_price_list_name(profile, order_type)
    if not name:
        return None

    import frappe

    fields = ["name", "enabled", "selling", "currency"]
    if frappe.db.has_column("Price List", "custom_company"):
        fields.append("custom_company")
    row = frappe.db.get_value("Price List", name, fields, as_dict=True)
    if (
        not row or row.enabled != 1 or row.selling != 1
        or (row.get("custom_company") and row.custom_company != profile.get("company"))
    ):
        frappe.throw(frappe._("Set an enabled selling Price List valid for the POS Profile company."))
    currency = row.get("currency")
    if not currency or currency != profile.get("currency") or (invoice_currency and currency != invoice_currency):
        frappe.throw(frappe._("Price List {0} must use the same currency as the POS Profile and invoice.").format(name))
    return row.name
