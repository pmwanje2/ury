"""Permission-scoped projections of the immutable POS void ledger."""
from collections import Counter, defaultdict
from urllib.parse import urlencode

import frappe
from frappe.utils import flt

from ury.ury.report_api.utils import validate_date_range
from ury.ury_pos import void_events

REPORT = "/ury/reports/cancelled-invoices"
FIELDS = """event_time invoice against_invoice restaurant_table item_code item_name qty_before
qty_after qty_voided unit_rate voided_amount void_type action reason_code reason_text reason_note
requested_by approved_by approval_mode was_sent after_served is_waste waste_stock_entry kot
authorisation_log currency""".split()


def summarize(rows, gross=0):
    counts = Counter()
    checks, approvals = set(), set()
    groups = {key: defaultdict(lambda: {"count": 0, "value": 0}) for key in ("reason_code", "requested_by", "approved_by")}
    total = 0
    for i, row in enumerate(rows):
        kind = row["void_type"]
        counts[kind] += 1
        if kind == "Cancelled Check":
            checks.add(row["invoice"])
        loss = kind in ("Item Void", "Cancelled Check") and not row.get("in_sales_ledger")
        amount = flt(row.get("voided_amount")) if loss else 0
        total += amount
        if loss and row.get("approval_mode") == "Manager PIN":
            approvals.add(row.get("authorisation_log") or row.get("event_group") or i)
        for field, breakdown in groups.items():
            bucket = breakdown[row.get(field) or "Unspecified"]
            bucket["count"] += 1
            bucket["value"] += amount
    result = dict(count=counts["Item Void"] + len(checks), total_void_value=total,
                  item_void_count=counts["Item Void"], cancelled_check_count=len(checks),
                  error_correct_count=counts["Error Correct"], post_close_reversal_count=counts["Post-Close Reversal"],
                  manager_pin_count=len(approvals), void_pct_gross=100 * total / flt(gross) if gross else 0,
                  total_count=sum(counts.values()))
    for key, field in (("by_reason", "reason_code"), ("by_employee", "requested_by"), ("by_approver", "approved_by")):
        result[key] = [dict(name=name, **data) for name, data in
                       sorted(groups[field].items(), key=lambda pair: (-pair[1]["value"], pair[0]))]
    return result


def check_row(doc, rows):
    lines = [r for r in rows if r["void_type"] == "Cancelled Check"]
    approver = doc.get("custom_return_approver") or next((r["approved_by"] for r in lines if r.get("approved_by")), None)
    return dict(invoice=doc["name"], date=str(doc.get("custom_business_date") or doc["posting_date"]),
                time=str(doc.get("posting_time") or ""), amount=flt(doc.get("grand_total")),
                cancelled_by=approver, cancellation_reason=doc.get("cancel_reason") or next(
                    (r["reason_text"] for r in lines if r.get("reason_text")), None),
                item_count=sum(flt(r.get("qty_voided")) for r in lines) if lines else doc.get("total_qty"),
                cancelled_value=sum(flt(r.get("voided_amount")) for r in lines) if lines else doc.get("grand_total"))


def _read(start, end, branch, profile):
    for value in (branch, profile):
        if value is not None and not isinstance(value, str):
            frappe.throw("Invalid outlet filter")
    branches = frappe.get_list("Branch", filters={"name": branch} if branch else {},
                               fields=["name", "company"], limit_page_length=0)
    allowed = [b.name for b in branches if b.company and frappe.has_permission("Company", "read", doc=b.company)]
    if not allowed:
        if branch:
            frappe.throw("Branch access required", frappe.PermissionError)
        return [], [], 0
    scope = {"branch": ["in", allowed], "company": ["in", list({b.company for b in branches if b.name in allowed})]}
    if profile:
        scope["pos_profile"] = profile
    dates = ["between", [start, end]]
    rows = frappe.get_list("POS Void Event", filters=dict(scope, business_date=dates), fields=["*"], limit_page_length=0)
    by_invoice = defaultdict(list)
    for r in rows:
        by_invoice[r.invoice].append(r)
    fields = "name creation docstatus posting_date posting_time grand_total total_qty cancel_reason is_return restaurant_table".split()
    meta = frappe.get_meta("POS Invoice")
    dates_filters = [{"posting_date": dates}]
    if meta.has_field("custom_business_date"):
        fields.append("custom_business_date")
        dates_filters = [{"custom_business_date": dates}, {"custom_business_date": ["is", "not set"], "posting_date": dates}]
    if meta.has_field("custom_return_approver"):
        fields.append("custom_return_approver")
    cutoff = frappe.db.get_default("ury_void_events_since")
    checks, gross = [], 0
    for date_filter in dates_filters:
        for doc in frappe.get_list("POS Invoice", fields=fields, filters={**scope, **date_filter}, limit_page_length=0):
            lines = by_invoice[doc.name]
            if not lines and void_events.before_cutover(doc, cutoff) and not frappe.db.exists("POS Void Event", {"invoice": doc.name}):
                lines = void_events.legacy_lines(frappe.get_doc("POS Invoice", doc.name))
                for line in lines:
                    line.setdefault("restaurant_table", doc.restaurant_table)
                rows.extend(lines)
            if void_events.cancelled_check(doc, any(r["void_type"] == "Cancelled Check" for r in lines)):
                checks.append(check_row(doc, lines))
            elif doc.docstatus == 1 and not doc.is_return:
                gross += flt(doc.grand_total)
    return rows, checks, gross


def report(start_date, end_date, branch=None, page=1, page_size=50, tab="cancelled_checks",
           pos_profile=None, void_type=None, reason=None, requester=None, approver=None, search=None):
    if not void_events.audit_access():
        frappe.throw("Void audit access required", frappe.PermissionError)
    validate_date_range(start_date, end_date)
    rows, checks, gross = _read(start_date, end_date, branch, pos_profile)
    if tab == "voided_items":
        filters = {"void_type": void_type, "reason_code": reason, "requested_by": requester, "approved_by": approver}
        rows = [r for r in rows if all(not v or r.get(k) == v for k, v in filters.items()) and
                (not search or any(str(search).casefold() in str(r.get(k) or "").casefold() for k in FIELDS))]
        summary = summarize(rows, gross)
        records = [dict({k: r.get(k) for k in FIELDS}, reconstructed=r.get("source") == "Legacy Reconstructed")
                   for r in sorted(rows, key=lambda r: (str(r.get("event_time")), str(r.get("name"))), reverse=True)]
        key = "rows"
    elif tab == "cancelled_checks":
        records = sorted(checks, key=lambda r: (r["date"], r["time"], r["invoice"]), reverse=True)
        amount = sum(r["amount"] for r in checks)
        summary = dict(total_count=len(checks), total_amount=amount, avg_amount=amount / len(checks) if checks else 0,
                       unique_cancellers=len({r["cancelled_by"] for r in checks if r["cancelled_by"]}))
        key = "invoices"
    else:
        frappe.throw("Unknown void report tab")
    page, size = max(1, int(page)), min(200, max(1, int(page_size)))
    return {key: records[(page-1)*size:page*size], "summary": summary, "branch": branch,
            "start_date": str(start_date), "end_date": str(end_date),
            "pagination": dict(page=page, page_size=size, total=len(records), total_pages=(len(records)+size-1)//size)}


def day_summary(branch, date):
    rows, _, gross = _read(date, date, branch, None)
    return dict(summarize(rows, gross), business_date=str(date))


def review_items(summary, pending, branch, date):
    query = urlencode(dict(branch=branch, start_date=str(date), end_date=str(date)))
    return [
        dict(key="void_review", label="Void review", count=summary["count"], blocking=False,
             total_void_value=summary["total_void_value"], manager_pin_count=summary["manager_pin_count"],
             href=REPORT + "?tab=voided_items&" + query),
        dict(key="void_dispositions", label="Pending KOT dispositions", count=pending, blocking=False,
             href="/app/query-report/Cancelled%20KOT%27s?" + query),
    ]
