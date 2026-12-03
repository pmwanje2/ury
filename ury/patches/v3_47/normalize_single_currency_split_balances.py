"""Repair draft single-currency checks whose frozen transaction and base amounts differ."""
import json

import frappe
from frappe import _

from ury.ury_pos.split_balances import normalize_single_currency_snapshot, single_currency_balance


def execute():
    names = frappe.get_all("POS Invoice", filters={
        "docstatus": 0, "custom_split_balance": ["is", "set"],
    }, pluck="name")
    for name in names:
        savepoint = "ury_normalize_split_balance"
        frappe.db.savepoint(savepoint)
        try:
            doc = frappe.get_doc("POS Invoice", name, for_update=True)
            if doc.docstatus or not doc.custom_split_balance or not single_currency_balance(doc):
                continue
            if not normalize_single_currency_snapshot(json.loads(doc.custom_split_balance)):
                continue
            # The controller restores the normalized server allocation during calculation.
            doc.calculate_taxes_and_totals()
            doc.flags.ignore_validate = True
            doc.save()
            doc.add_comment("Comment", _("Repaired split check amounts using the original company-currency allocation."))
        except Exception:
            frappe.db.rollback(save_point=savepoint)
            frappe.log_error(title=f"Split balance repair failed for {name}", message=frappe.get_traceback())
