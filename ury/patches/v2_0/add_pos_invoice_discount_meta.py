"""Install the discount audit field on sites that predate its install-time definition."""

import frappe
from frappe.custom.doctype.custom_field.custom_field import create_custom_fields

from ury.setup_customizations import get_custom_fields


def execute():
    if frappe.db.exists("Custom Field", "POS Invoice-ury_discount_meta"):
        return

    field = next(f for f in get_custom_fields()["POS Invoice"] if f["fieldname"] == "ury_discount_meta")
    create_custom_fields({"POS Invoice": [field]})
