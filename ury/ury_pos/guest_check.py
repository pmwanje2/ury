"""Financial identity and delivery history of an open guest check."""

import hashlib
import json
from contextlib import contextmanager
from contextvars import ContextVar

# These contexts are entered only by the server, for one specific document instance.
_settlement = ContextVar("settling_guest_checks", default=())
_mirror = ContextVar("mirroring_guest_check", default=None)


@contextmanager
def settling_check(doc):
    token = _settlement.set((*_settlement.get(), doc))
    try:
        yield
    finally:
        _settlement.reset(token)


def is_settling(doc):
    return any(check is doc for check in _settlement.get())


@contextmanager
def mirroring_print_state(doc):
    token = _mirror.set(doc)
    try:
        yield
    finally:
        _mirror.reset(token)


def _values(row, identifiers, amounts):
    return tuple(str(row.get(field) or "") for field in identifiers) + tuple(
        float(row.get(field) or 0) for field in amounts
    )


def bill_contents(doc):
    totals = _values(doc, ("currency",), (
        "discount_amount", "additional_discount_percentage", "net_total", "total",
        "total_taxes_and_charges", "grand_total", "rounded_total",
    ))
    items = sorted(_values(row, ("item_code", "uom"), (
        "qty", "rate", "amount", "price_list_rate", "discount_percentage", "discount_amount",
        "net_rate", "net_amount",
    )) for row in doc.get("items") or [])
    taxes = sorted(_values(row, ("account_head", "charge_type"), (
        "rate", "tax_amount", "tax_amount_after_discount_amount", "total",
    )) for row in doc.get("taxes") or [])
    return totals, items, taxes


def bill_digest(doc):
    return hashlib.sha256(json.dumps(bill_contents(doc), separators=(",", ":")).encode()).hexdigest()


def matches_legacy_network_snapshot(doc, digest):
    """Verify CUPS jobs enqueued before delivery IDs, using their original serialization."""
    header = ("customer", "currency", "pos_profile", "restaurant_table", "custom_guest_label",
              "discount_amount", "additional_discount_percentage", "net_total", "total",
              "total_taxes_and_charges", "grand_total", "rounded_total")
    lines = {
        "items": ("item_code", "item_name", "description", "uom", "qty", "rate", "amount", "price_list_rate",
                  "discount_percentage", "discount_amount", "net_rate", "net_amount", "custom_seat_no",
                  "custom_course", "comment"),
        "taxes": ("account_head", "description", "charge_type", "rate", "tax_amount", "total"),
    }
    snapshot = [tuple(doc.get(field) for field in header)]
    for table, fields in lines.items():
        snapshot.append([tuple(row.get(field) for field in fields) for row in doc.get(table) or []])
    return hashlib.sha256(json.dumps(snapshot, default=str).encode()).hexdigest() == digest


def delivery_history(invoice, digest):
    import frappe

    # Current read under the invoice lock, including concurrent tills' commits.
    return frappe.db.get_all(
        "URY Receipt Delivery", filters={"invoice": invoice, "financial_digest": digest},
        fields=["delivered", "copies_represented"], run=False,
    ).for_update().run(as_dict=True)


def remember_legacy_print(doc):
    """Anchor a pre-upgrade printed bill before its first edit or authorization."""
    import frappe

    if not doc.get("invoice_printed"):
        return
    if frappe.db.get_value(
        "URY Receipt Delivery", {"invoice": doc.name, "delivered": 1, "financial_digest": ["is", "set"]},
        "name", for_update=True,
    ):
        return
    count = max(1, int(doc.get("custom_bill_print_count") or 0))
    frappe.get_doc({
        "doctype": "URY Receipt Delivery", "invoice": doc.name, "financial_digest": bill_digest(doc),
        "print_number": count, "copies_represented": count, "delivered": 1,
    }).insert(ignore_permissions=True)


def refresh_print_state(doc, method=None):
    before = doc.get_doc_before_save()
    if not before or before.docstatus != 0:
        return
    doc.custom_bill_print_count = before.get("custom_bill_print_count")
    if _mirror.get() is doc:
        return
    doc.invoice_printed = before.get("invoice_printed")
    doc.custom_printing_time = before.get("custom_printing_time")
    if not is_settling(doc) and bill_contents(before) != bill_contents(doc):
        remember_legacy_print(before)
        if before.get("invoice_printed") and not doc.custom_bill_print_count:
            doc.custom_bill_print_count = 1
        doc.invoice_printed = 0
        doc.custom_printing_time = None
