"""Migrate existing Link metadata before schema sync and index the allowance lookup."""

import frappe


def _has_column():
    return frappe.db.table_exists("POS Invoice") and frappe.db.has_column("POS Invoice", "custom_staff_beneficiary")


def execute():
    field = "POS Invoice-custom_staff_beneficiary"
    if frappe.db.get_value("Custom Field", field, "fieldtype") == "Link" and _has_column():
        # Frappe skips index reconciliation for target TEXT columns. Remove the
        # old Link search index before it changes the column type.
        if frappe.db.db_type == "mariadb":
            frappe.db.sql_ddl("""
                DROP INDEX IF EXISTS custom_staff_beneficiary_index ON `tabPOS Invoice`
            """)
        frappe.db.set_value(
            "Custom Field", field, {"fieldtype": "Small Text", "options": None, "search_index": 0}
        )
        frappe.clear_cache(doctype="POS Invoice")
        frappe.db.updatedb("POS Invoice")


def ensure_index():
    # Runs after fixtures on both install and migrate, including sites new to staff discounts.
    if (frappe.db.db_type == "mariadb" and _has_column()
            and frappe.db.get_value("Custom Field", "POS Invoice-custom_staff_beneficiary", "fieldtype")):
        frappe.db.sql_ddl("""
            CREATE INDEX IF NOT EXISTS idx_pos_inv_staff_beneficiary
            ON `tabPOS Invoice` (custom_staff_beneficiary(140), docstatus)
        """)
