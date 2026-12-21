"""Discount audit receipt on the POS Invoice Commercial Detail companion row (SiteOps sales-pos v2).

SiteOps moves `custom_discount_reason`, `custom_discount_note`, `custom_discount_approver` and
`custom_discount_approved_percent` onto the one-row table `POS Invoice.custom_pos_commercial_detail`.
Migrated v1->v2 sites keep the retired parent columns hidden; fresh v2 sites never had them.
SiteOps `commercial_receipt(invoice)` refuses a parent value that is missing from or differs from
that row ("POS-DETAIL").

Mirrors `ury.ury_pos.package_allowance._package_allowance_row`: when the companion table exists,
its single row is the only store; without it (upstream URY), the parent fields are used as before.
"""

from decimal import Decimal, InvalidOperation

COMMERCIAL_DETAIL_TABLE = "custom_pos_commercial_detail"
APPROVED_PERCENT = "custom_discount_approved_percent"
DISCOUNT_COMMERCIAL_FIELDS = (
    "custom_discount_reason",
    "custom_discount_note",
    "custom_discount_approver",
    APPROVED_PERCENT,
)


def _throw(message):
    import frappe

    translate = getattr(frappe, "_", None)
    frappe.throw(translate(message) if callable(translate) else message)


def _pos_invoice_meta():
    try:
        import frappe

        return frappe.get_meta("POS Invoice")
    except Exception:
        return None


def _meta_has(meta, field):
    return bool(meta and meta.has_field(field))


def has_commercial_detail_table(doc=None) -> bool:
    """True when POS Invoice carries the companion table (or `doc` already holds its row)."""
    if doc is not None and _rows(doc):
        return True
    meta = _pos_invoice_meta()
    try:
        return bool(meta) and meta.has_field(COMMERCIAL_DETAIL_TABLE) is True
    except Exception:
        return False


def _rows(doc):
    rows = doc.get(COMMERCIAL_DETAIL_TABLE) or []
    return list(rows) if isinstance(rows, (list, tuple)) else []


def _has_value(value):
    return bool(value)


def _flt6(value):
    try:
        return round(float(Decimal(str(value or 0))), 6)
    except (InvalidOperation, TypeError, ValueError):
        return value


def _same(field, header, child):
    if field == APPROVED_PERCENT:
        return _flt6(header) == _flt6(child)
    return header == child


def _single_row(doc):
    rows = _rows(doc)
    if len(rows) > 1:
        _throw("POS-DETAIL: Multiple commercial rows on POS Invoice.")
    return rows[0] if rows else None


def _assign(target, field, value):
    if callable(getattr(target, "set", None)):
        target.set(field, value)
    elif isinstance(target, dict):
        target[field] = value
    else:
        setattr(target, field, value)


def _is_draft(doc):
    try:
        return int(float(doc.get("docstatus") or 0)) == 0
    except (TypeError, ValueError):
        return False


def read_commercial_receipt(doc):
    """Return the discount receipt: the companion row, else the parent header. Fail closed on conflict."""
    row = _single_row(doc)
    if row is None:
        return doc
    for field in DISCOUNT_COMMERCIAL_FIELDS:
        header = doc.get(field)
        if _has_value(header) and not _same(field, header, row.get(field)):
            _throw("POS-DETAIL: Conflicting commercial receipt.")
    return row


def read_discount_field(doc, field):
    return read_commercial_receipt(doc).get(field)


def write_discount_commercial_fields(doc, updates):
    """Write discount audit fields to the single source of truth.

    With the companion table: write `custom_pos_commercial_detail[0]` (created only for a non-empty
    receipt), promote unmigrated legacy header values, and clear the retired header columns on
    drafts. Without it: write the parent fields the POS Invoice meta declares, exactly as before.
    """
    meta = _pos_invoice_meta()
    if not has_commercial_detail_table(doc):
        for field, value in updates.items():
            if _meta_has(meta, field):
                _assign(doc, field, value)
        return

    row = _single_row(doc)
    draft = _is_draft(doc)
    legacy = {
        field: doc.get(field)
        for field in DISCOUNT_COMMERCIAL_FIELDS
        if field not in updates and _has_value(doc.get(field))
    }
    if row is None and (any(_has_value(value) for value in updates.values()) or (draft and legacy)):
        doc.append(COMMERCIAL_DETAIL_TABLE, {})
        row = _single_row(doc)
    if row is not None:
        for field, value in legacy.items():
            if not _has_value(row.get(field)):
                _assign(row, field, value)
        for field, value in updates.items():
            _assign(row, field, value)
    if draft:
        for field in DISCOUNT_COMMERCIAL_FIELDS:
            if _meta_has(meta, field) and _has_value(doc.get(field)):
                _assign(doc, field, 0.0 if field == APPROVED_PERCENT else None)
