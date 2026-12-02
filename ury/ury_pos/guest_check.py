"""Guest-facing contents used to determine whether a printed bill is current."""

_HEADER = (
    "customer", "currency", "pos_profile", "restaurant_table", "custom_guest_label",
    "discount_amount", "additional_discount_percentage", "net_total", "total",
    "total_taxes_and_charges", "grand_total", "rounded_total",
)
_LINES = {
    "items": ("item_code", "item_name", "description", "uom", "qty", "rate", "amount",
              "price_list_rate", "discount_percentage", "discount_amount", "net_rate", "net_amount",
              "custom_seat_no", "custom_course", "comment"),
    "taxes": ("account_head", "description", "charge_type", "rate", "tax_amount", "total"),
}


def bill_contents(doc):
    contents = [tuple(doc.get(field) for field in _HEADER)]
    for table, fields in _LINES.items():
        rows = doc.get(table) or []
        contents.append([tuple(row.get(field) for field in fields) for row in rows])
    return contents


def bill_digest(doc):
    import hashlib
    import json

    return hashlib.sha256(json.dumps(bill_contents(doc), default=str).encode()).hexdigest()


def refresh_print_state(doc, method=None):
    before = doc.get_doc_before_save()
    if not before or before.docstatus != 0:
        return
    if bill_contents(before) != bill_contents(doc):
        doc.invoice_printed = 0
        doc.custom_bill_print_count = 0
        doc.custom_printing_time = None
    else:
        for field in ("invoice_printed", "custom_bill_print_count", "custom_printing_time"):
            doc.set(field, before.get(field))
