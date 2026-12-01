"""Schema-aware lookup shared by till and order discount policy."""


def active_approval_limit(frappe, company):
    fields = ["max_document_discount_percent", "discount_limits_by_role", "discount_approver_role"]
    get_meta = getattr(frappe, "get_meta", None)
    meta = get_meta("Approval Limit") if callable(get_meta) else None
    has_field = getattr(meta, "has_field", None)
    if callable(has_field):
        fields = [field for field in fields if has_field(field)]
    if not fields:
        return None

    row = frappe.db.get_value("Approval Limit", company, fields, as_dict=True)
    if not row:
        return None
    # Before role caps existed, a blank company limit left till rules in charge.
    schema = fields if callable(has_field) else row
    if "discount_limits_by_role" not in schema and row.get("max_document_discount_percent") in (None, ""):
        return None
    return row
