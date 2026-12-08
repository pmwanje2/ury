"""Permission-scoped projections of the immutable POS void ledger."""
from collections import defaultdict
from datetime import time, timedelta
from urllib.parse import urlencode

import frappe
from frappe.utils import flt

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
    return dict(invoice=doc["name"], currency=doc.get("currency"), date=str(doc.get("custom_business_date") or doc["posting_date"]),
                time=f"{hour % 12 or 12:02}:{minute:02} {'PM' if hour >= 12 else 'AM'}", posting_seconds=seconds, amount=flt(doc.get("grand_total")),
                cancelled_by=approver, cancellation_reason=doc.get("cancel_reason") or next(
                    (r["reason_text"] for r in lines if r.get("reason_text")), None),
                item_count=sum(flt(r.get("qty_voided")) for r in lines) if lines else doc.get("total_qty"),
                cancelled_value=sum(flt(r.get("voided_amount")) for r in lines) if lines else doc.get("grand_total"))


def _read(start, end, branch, profile, *, reconstruct=True, checks_only=False, pos_profiles=None, currency_totals=False):
    scope = report_scope(branch, profile, legacy_manager=True)
    if pos_profiles:
        allowed = {pos_profiles} if isinstance(pos_profiles, str) else set(pos_profiles)
        existing = scope.get("pos_profile")
        if existing:
            allowed.intersection_update([existing] if isinstance(existing, str) else existing[1])
        if not allowed:
            return [], [], {} if currency_totals else 0
        scope["pos_profile"] = ["in", sorted(allowed)]
    if not scope["branch"][1]:
        return [], [], {} if currency_totals else 0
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
    gross_by_currency = defaultdict(float)
    historical = []
    for date_filter in dates_filters:
        for doc in frappe.get_all("POS Invoice", fields=fields, filters={**header_scope, **date_filter}, limit_page_length=0):
            lines = by_invoice[doc.name]
            if reconstruct and void_events.before_cutover(doc, cutoff):
                historical.append(doc)
            if void_events.cancelled_check(doc, any(r["void_type"] == "Cancelled Check" for r in lines)):
                checks.append(check_row(doc, lines))
            elif doc.docstatus == 1 and not doc.is_return:
                if currency_totals:
                    gross_by_currency[doc.get("currency")] += flt(doc.grand_total)
                else:
                    gross += flt(doc.grand_total)
    if historical:
        rows.extend(void_events.reconstructed_lines(historical, scope, cutoff))
    return rows, checks, gross_by_currency if currency_totals else gross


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


def day_summary(branch, date, *, pos_profiles=None):
    rows, checks, gross = _read(date, date, branch, None, reconstruct=True, pos_profiles=pos_profiles, currency_totals=True)
    rows = [r for r in rows if r["void_type"] != "Cancelled Check" or r.get("source") != "Legacy Reconstructed"]
    rows_by_currency, checks_by_currency = defaultdict(list), defaultdict(list)
    for row in rows:
        rows_by_currency[row.get("currency")].append(row)
    for check in checks:
        checks_by_currency[check.get("currency")].append(check)
    if not isinstance(gross, dict):
        gross = {None: gross}
    currencies = rows_by_currency.keys() | checks_by_currency.keys() | gross.keys()
    breakdown = [dict(_void_totals(rows_by_currency[c], checks_by_currency[c], gross.get(c, 0)), currency=c)
                 for c in sorted(currencies, key=lambda value: value or "")]
    summary = summarize([], 0)
    if len(breakdown) == 1:
        summary.update(breakdown[0])
    elif breakdown:
        for key in summary:
            if key == "count" or key.endswith("_count"):
                summary[key] = sum(row[key] for row in breakdown)
        summary.update(total_void_value=None, void_pct_gross=None)
    return dict(summary, business_date=str(date), currency_breakdown=breakdown)


def _void_totals(rows, checks, gross):
    summary = summarize(rows, gross)
    # Replace each cancelled check's ledger subtotal with its tax- and discount-inclusive header.
    recorded = defaultdict(float)
    for row in rows:
        if row["void_type"] == "Cancelled Check":
            recorded[row["invoice"]] += 0 if row.get("in_sales_ledger") else flt(row.get("voided_amount"))
    for check in checks:
        if check["invoice"] not in recorded:
            summary["cancelled_check_count"] += 1
            summary["count"] += 1
        summary["total_void_value"] += check["amount"] - recorded[check["invoice"]]
    return summary


def advisory_summary(branch, date, *, pos_profiles=None):
    try:
        # A shift metrics entry cached before the upgrade has no business date.
        if date is None:
            from ury.ury.api.ury_dashboard import _business_day_bounds
            start, _ = _business_day_bounds(branch)
            date = start.date()
        return day_summary(branch, date, pos_profiles=pos_profiles)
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
