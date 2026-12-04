"""Immutable POS void audit records."""

from __future__ import annotations

import frappe
from frappe import _
from frappe.model.document import Document

from ury.brand import coded_message


class POSVoidEvent(Document):
    def before_insert(self):
        if self.flags.pos_void_server_insert and self.flags.pos_void_verified_log:
            self.authorisation_log = self.flags.pos_void_verified_log

    def validate(self):
        if not self.is_new():
            frappe.throw(
                coded_message("VOID-IMMUTABLE", _("Void audit events cannot be modified after recording.")),
                frappe.ValidationError,
            )
        if not getattr(self.flags, "pos_void_server_insert", False):
            frappe.throw(
                coded_message(
                    "VOID-IMMUTABLE", _("Void audit events can only be created by the till server.")
                ),
                frappe.PermissionError,
            )

    def on_trash(self):
        frappe.throw(
            coded_message("VOID-IMMUTABLE", _("Void audit events cannot be deleted.")),
            frappe.ValidationError,
        )


def on_doctype_update():
    for columns in (
        ("company", "business_date", "void_type"),
        ("pos_opening_entry", "void_type"),
        ("invoice", "event_time"),
    ):
        frappe.db.add_index("POS Void Event", list(columns))
