"""Permission-scoped projections of the immutable POS void ledger."""
from collections import defaultdict
from datetime import time, timedelta
from urllib.parse import urlencode

import frappe
from frappe.utils import flt, get_datetime

from ury.ury.report_api.utils import validate_date_range
from ury.ury_pos import void_events
from ury.ury.report_api.void_scope import report_scope

REPORT = "/ury/reports/cancelled-invoices"
FIELDS = """name event_time invoice against_invoice restaurant_table item_code item_name qty_before
qty_after qty_voided unit_rate voided_amount void_type action reason_code reason_text reason_note
requested_by approved_by approval_mode was_sent after_served is_waste waste_stock_entry kot
authorisation_log currency""".split()


summarize = void_events.summarize_lines


def _posting_seconds(value):
    if isinstance(value, timedelta):
        return value.total_seconds()
    if not value:
        return 0
    if not isinstance(value, time):
        hours, minutes, seconds = str(value).split(":")
        return int(hours) * 3600 + int(minutes) * 60 + float(seconds)
    return value.hour * 3600 + value.minute * 60 + value.second + value.microsecond / 1e6


def check_row(doc, rows):
    lines = [r for r in rows if r["void_type"] == "Cancelled Check"]
    approver = doc.get("custom_return_approver") or next((r["approved_by"] for r in lines if r.get("approved_by")), None)
    seconds = _posting_seconds(doc.get("posting_time"))
    hour, minute = int(seconds // 3600) % 24, int(seconds // 60) % 60
    return dict(invoice=doc["name"], date=str(doc.get("custom_business_date") or doc["posting_date"]),
                time=f"{hour % 12 or 12:02}:{minute:02} {'PM' if hour >= 12 else 'AM'}", posting_seconds=seconds, amount=flt(doc.get("grand_total")),
                cancelled_by=approver, cancellation_reason=doc.get("cancel_reason") or next(
                    (r["reason_text"] for r in lines if r.get("reason_text")), None),
                item_count=sum(flt(r.get("qty_voided")) for r in lines) if lines else doc.get("total_qty"),
                cancelled_value=sum(flt(r.get("voided_amount")) for r in lines) if lines else doc.get("grand_total"))


def _group(doctype, parent, names, fields, filters=None, **kwargs):
    rows = frappe.get_all(doctype, filters={**(filters or {}), parent: ["in", names]},
                          fields=fields if fields == ["*"] else [parent, *fields], **kwargs) if names else []
    groups = defaultdict(list)
    for row in rows:
        groups[row[parent]].append(row)
    return groups


def _same_void(row, event):
    """Match one ledger entry to one piece of historical evidence for this invoice."""
    if row["void_type"] != event["void_type"]:
        return False
    for field in ("item_code", "line_key"):
        if row.get(field) and event.get(field) and row[field] != event[field]:
            return False
    if not any(row.get(k) and row[k] == event.get(k) for k in ("item_code", "line_key", "invoice_item")):
        return False
    if any(row.get(k) is not None and event.get(k) is not None and flt(row[k]) != flt(event[k])
           for k in ("qty_before", "qty_after", "qty_voided")):
        return False
    if row.get("kot") and event.get("kot"):
        return row["kot"] == event["kot"]
    if row.get("authorisation_log") and event.get("authorisation_log"):
        return row["authorisation_log"] == event["authorisation_log"]
    # Version and ledger timestamps can differ within one save (as with KOT replay).
    return bool(row.get("event_time") and event.get("event_time") and
                abs((get_datetime(row["event_time"]) - get_datetime(event["event_time"])).total_seconds()) <= 5)


def _legacy_rows(headers, scope, cutoff):
    if not headers:
        return []
    names = [doc.name for doc in headers]
    # Include ledger evidence outside the selected business dates when matching.
    recorded = _group("POS Void Event", "invoice", names,
                      ["event_time", "void_type", "item_code", "invoice_item", "line_key", "kot",
                       "authorisation_log", "qty_before", "qty_after", "qty_voided"])
    candidates = [doc for doc in headers if cutoff or doc.name not in recorded]
    names = [doc.name for doc in candidates]
    versions = _group("Version", "docname", names, ["data", "creation", "owner"],
                      {"ref_doctype": "POS Invoice"}, order_by="creation desc")
    logs = _group("POS Authorisation Log", "reference_name", names,
                  ["name", "event_time", "claim_values", "requester", "approver", "privilege", "reason"],
                  {"reference_doctype": "POS Invoice", "outcome": "Consumed",
                   "privilege": ["in", ["cancel_check", "void_sent_item", "reduce_sent_qty"]]})
    kot_scope = {key: value for key, value in scope.items() if key != "company"}
    tickets = _group("URY KOT", "invoice", names,
                     ["name", "creation", "type", "comments", "custom_void_reason_code", "custom_waste_stock_entry"],
                     dict(kot_scope, type=["in", ["Cancelled", "Partially cancelled"]]))
    signalled = [doc for doc in candidates if doc.docstatus == 2 or doc.name in versions
                 or doc.name in logs or doc.name in tickets]
    items = _group("POS Invoice Item", "parent", [doc.name for doc in signalled], ["*"],
                   {"parenttype": "POS Invoice", "parentfield": "items"})
    ticket_items = _group("URY KOT Items", "parent", [k.name for batch in tickets.values() for k in batch],
                          ["*"], {"parenttype": "URY KOT", "parentfield": "kot_items"})
    cutoff_time = get_datetime(cutoff) if cutoff else None
    result = []
    for doc in signalled:
        doc["items"] = items[doc.name]
        for row in void_events.replay_legacy_lines(doc, versions[doc.name], logs[doc.name], tickets[doc.name], ticket_items):
            if cutoff_time and (not row.get("event_time") or get_datetime(row["event_time"]) >= cutoff_time):
                continue
            matches = recorded[doc.name]
            match = next((i for i, event in enumerate(matches) if _same_void(row, event)), None)
            if match is not None:
                matches.pop(match)
                continue
            row["restaurant_table"] = doc.restaurant_table
            result.append(row)
    return result


def _read(start, end, branch, profile, *, reconstruct=True, checks_only=False):
    scope = report_scope(branch, profile, legacy_manager=True)
    if not scope["branch"][1]:
        return [], [], 0
    dates = ["between", [start, end]]
    event_filters = dict(scope, business_date=dates)
    header_scope = dict(scope)
    if checks_only:
        event_filters["void_type"] = "Cancelled Check"
        header_scope["docstatus"] = 2
    elif not reconstruct:
        header_scope["docstatus"] = ["in", [1, 2]]
    rows = frappe.get_all("POS Void Event", filters=event_filters, fields=["*"])
    by_invoice = defaultdict(list)
    for r in rows:
        by_invoice[r.invoice].append(r)
    fields = "name creation modified currency docstatus posting_date posting_time grand_total total_qty cancel_reason is_return restaurant_table".split()
    meta = frappe.get_meta("POS Invoice")
    dates_filters = [{"posting_date": dates}]
    if meta.has_field("custom_business_date"):
        fields.append("custom_business_date")
        dates_filters = [{"custom_business_date": dates}, {"custom_business_date": ["is", "not set"], "posting_date": dates}]
    if meta.has_field("custom_return_approver"):
        fields.append("custom_return_approver")
    cutoff = frappe.db.get_default("ury_void_events_since") if reconstruct else None
    checks, gross = [], 0
    historical = []
    for date_filter in dates_filters:
        for doc in frappe.get_all("POS Invoice", fields=fields, filters={**header_scope, **date_filter}, limit_page_length=0):
            lines = by_invoice[doc.name]
            if reconstruct and void_events.before_cutover(doc, cutoff):
                historical.append(doc)
            if void_events.cancelled_check(doc, any(r["void_type"] == "Cancelled Check" for r in lines)):
                checks.append(check_row(doc, lines))
            elif doc.docstatus == 1 and not doc.is_return:
                gross += flt(doc.grand_total)
    if historical:
        rows.extend(_legacy_rows(historical, scope, cutoff))
    return rows, checks, gross


def _integer(value, default):
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return default


def report(start_date, end_date, branch=None, page=1, page_size=50, tab="cancelled_checks",
           pos_profile=None, void_type=None, reason=None, requester=None, approver=None, search=None):
    if not (void_events.audit_access() or "Manager" in frappe.get_roles()):
        frappe.throw("Void audit access required", frappe.PermissionError)
    validate_date_range(start_date, end_date)
    if tab not in ("voided_items", "cancelled_checks"):
        frappe.throw("Unknown void report tab")
    rows, checks, gross = (_read(start_date, end_date, branch, pos_profile) if tab == "voided_items" else
                           _read(start_date, end_date, branch, pos_profile, reconstruct=False, checks_only=True))
    page, size = max(1, _integer(page, 1)), min(200, max(1, _integer(page_size, 50)))
    window = slice((page - 1) * size, page * size)
    options = {}
    if tab == "voided_items":
        options = {key: sorted({r[field] for r in rows if r.get(field)})
                   for key, field in (("requester", "requested_by"), ("approver", "approved_by"))}
        filters = {"void_type": void_type, "reason_code": reason, "requested_by": requester, "approved_by": approver}
        rows = [r for r in rows if all(not v or r.get(k) == v for k, v in filters.items()) and
                (not search or any(str(search).casefold() in str(r.get(k) or "").casefold() for k in FIELDS))]
        summary = summarize(rows, gross)
        rows.sort(key=lambda r: (str(r.get("event_time")), str(r.get("name"))), reverse=True)
        total = len(rows)
        records = [dict({k: r.get(k) for k in FIELDS}, reconstructed=r.get("source") == "Legacy Reconstructed")
                   for r in rows[window]]
        key = "rows"
    else:
        checks.sort(key=lambda r: (r["date"], r.get("posting_seconds", 0), r["invoice"]), reverse=True)
        total = len(checks)
        records = checks[window]
        amount = sum(r["amount"] for r in checks)
        summary = dict(total_count=len(checks), total_amount=amount, avg_amount=amount / len(checks) if checks else 0,
                       unique_cancellers=len({r["cancelled_by"] for r in checks if r["cancelled_by"]}))
        key = "invoices"
    return {"options": options, key: records, "summary": summary, "branch": branch,
            "start_date": str(start_date), "end_date": str(end_date),
            "pagination": dict(page=page, page_size=size, total=total, total_pages=(total + size - 1) // size)}


def day_summary(branch, date):
    rows, checks, gross = _read(date, date, branch, None, reconstruct=True)
    summary = summarize(rows, gross)
    # Headers retain the cancelled value on checks discarded before ledger cutover.
    recorded = {r["invoice"] for r in rows if r["void_type"] == "Cancelled Check"}
    for check in checks:
        if check["invoice"] not in recorded:
            summary["cancelled_check_count"] += 1
            summary["count"] += 1
            summary["total_void_value"] += check["amount"]
    return dict(summary, business_date=str(date))


def advisory_summary(branch, date):
    try:
        # A shift metrics entry cached before the upgrade has no business date.
        if date is None:
            from ury.ury.api.ury_dashboard import _business_day_bounds
            start, _ = _business_day_bounds(branch)
            date = start.date()
        return day_summary(branch, date)
    except Exception:
        frappe.log_error(title="Void summary unavailable")
        return dict(summarize([], 0), business_date=str(date or ""), unavailable=True)


def review_items(summary, pending, branch, date):
    query = urlencode(dict(branch=branch, start_date=str(date), end_date=str(date)))
    return [
        dict(key="void_review", label="Void review", count=summary["count"], blocking=False,
             unavailable=bool(summary.get("unavailable")), total_void_value=summary["total_void_value"], manager_pin_count=summary["manager_pin_count"],
             href=REPORT + "?tab=voided_items&" + query),
        dict(key="void_dispositions", label="Pending KOT dispositions", count=pending or 0, blocking=False, unavailable=pending is None,
             href="/app/query-report/Cancelled%20KOT%27s?" + query),
    ]
