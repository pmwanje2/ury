import frappe
from frappe.utils import now_datetime


def execute():
    if not frappe.db.get_default("ury_void_events_since"):
        frappe.db.set_default("ury_void_events_since", now_datetime().isoformat())
