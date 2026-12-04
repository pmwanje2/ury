from urllib.parse import urlencode

import frappe
from frappe.utils import add_days, getdate

from ury.ury.report_api.utils import require_manager


@frappe.whitelist(methods=["GET"])
def get_close_day_checklist(branch=None, service_date=None):
	"""Close-day blocker checklist for a single branch/service date.

	Assembles four independently-sourced signals that already exist
	elsewhere in the schema -- this endpoint does no new bookkeeping of
	its own, it just reads and packages what's already there:

	  - open_tables: URY Table.occupied for the branch (same source as
	    ury_dashboard.get_dashboard_stats' "active_tables").
	  - unposted_production: submitted Work Order records not yet
	    Completed/Stopped/Cancelled. Work Order has no `branch` field in
	    this schema (see report_api/operations.py's
	    get_completed_work_orders docstring for the same finding), so
	    this count is company-wide, not branch-scoped -- documented via
	    the `unposted_production_is_company_wide` flag in the response
	    rather than silently mislabeled as branch data.
	  - closing_counts_done: whether a submitted POS Closing Entry exists
	    for this branch's POS Profile(s) on this date (POS Profile has a
	    `branch` custom field, used the same way in
	    ury/doctype/sub_pos_closing/sub_pos_closing.py and
	    ury/api/ury_kot_validation.py).
	  - wastage_unsigned: count of URY Wastage records still in
	    Draft (not yet Authorized/Rejected) for this branch.

	Each item reports a boolean `blocking` the frontend can render as a
	checklist state; nothing here infers or enforces an actual close-day
	workflow gate -- that judgment call is left to the manager reading
	the checklist.
	"""
	require_manager()

	if not branch:
		frappe.throw("branch is required")
	if not service_date:
		frappe.throw("service_date is required")

	if not frappe.has_permission("Branch", "read", doc=branch):
		frappe.throw(frappe._("Not permitted to view this branch."), frappe.PermissionError)
	company = frappe.db.get_value("Branch", branch, "company")
	if company and not frappe.has_permission("Company", "read", doc=company):
		frappe.throw(frappe._("Not permitted to view this company."), frappe.PermissionError)
	service_date = getdate(service_date)

	open_tables = frappe.db.count("URY Table", {"branch": branch, "occupied": 1})

	unposted_production = frappe.db.count(
		"Work Order",
		{
			"docstatus": 1,
			"status": ["not in", ["Completed", "Stopped", "Cancelled"]],
		},
	)

	pos_profiles = frappe.get_all("POS Profile", filters={"branch": branch}, pluck="name")
	open_tills = []
	if pos_profiles:
		openings = frappe.get_list(
			"POS Opening Entry",
			filters={"pos_profile": ["in", pos_profiles], "docstatus": 1, "status": "Open"},
			fields=["name", "pos_profile", "user", "period_start_date"],
			order_by="period_start_date",
			limit_page_length=0,
		)
		for row in openings:
			open_tills.append({
				**row, "user_full_name": frappe.db.get_value("User", row["user"], "full_name"),
				"open_checks_count": frappe.db.count("POS Invoice", {"pos_profile": row["pos_profile"], "docstatus": 0}),
				"close_url": "/pos?" + urlencode({"close_opening": row["name"]}),
			})
	closing_counts_done = False
	if pos_profiles:
		closing_counts_done = bool(
			frappe.db.count(
				"POS Closing Entry",
				{
					"pos_profile": ["in", pos_profiles],
					"posting_date": service_date,
					"docstatus": 1,
				},
			)
		)

	wastage_unsigned = frappe.db.count(
		"URY Wastage",
		{"branch": branch, "status": "Draft"},
	)

	fulfilment_rows = frappe.get_all(
		"URY Fulfilment Record",
		filters={
			"branch": branch,
			"company": company,
			"fulfilled_at": ["between", [service_date, add_days(service_date, 1)]],
		},
		fields=["name", "posted_to_erpnext", "posting_reference"],
	)
	unposted_fulfilment = [row for row in fulfilment_rows if not row.get("posted_to_erpnext") or not row.get("posting_reference")]

	posting_intents = frappe.get_all(
		"URY Fulfilment Posting Intent",
		filters={
			"branch": branch,
			"company": company,
			"ready_at": ["between", [service_date, add_days(service_date, 1)]],
			"status": ["in", ["PENDING", "POSTING", "FAILED"]],
		},
		fields=["name", "status"],
	)
	stale_reservations = frappe.get_all(
		"URY Stock Reservation",
		filters={
			"branch": branch,
			"company": company,
			"creation": ["<", add_days(service_date, 1)],
			"status": "Reserved",
		},
		fields=["name"],
	)

	items = [
		{
			"key": "open_tables",
			"label": "Open tables",
			"count": open_tables,
			"blocking": open_tables > 0,
		},
		{
			"key": "unposted_production",
			"label": "Unposted production (Work Orders)",
			"count": unposted_production,
			"blocking": unposted_production > 0,
			"scope_note": "company-wide -- Work Order has no branch field",
		},
		{
			"key": "closing_counts",
			"label": "Closing counts",
			"count": 0 if closing_counts_done else 1,
			"blocking": not closing_counts_done,
		},
		{
			"key": "wastage_signoff",
			"label": "Wastage sign-off",
			"count": wastage_unsigned,
			"blocking": wastage_unsigned > 0,
		},
		{
			"key": "fulfilment_posting",
			"label": "Fulfilment stock posting",
			"count": len(unposted_fulfilment) + len(posting_intents),
			"blocking": bool(unposted_fulfilment or posting_intents),
			"scope_note": "V3 fulfilment records or posting intents without submitted ERPNext posting evidence",
		},
		{
			"key": "stale_reservations",
			"label": "Stale stock reservations",
			"count": len(stale_reservations),
			"blocking": bool(stale_reservations),
			"scope_note": "Reserved rows created before the close date require reconciliation or expiry",
		},
	]

	from ury.ury_pos.void_events import audit_access
	from ury.ury.report_api.void_reporting import advisory_summary, review_items

	if audit_access():
		from ury.ury.api.kitchen_ticket_history import pending_cancellation_items

		try:
			pending = pending_cancellation_items(frappe, branch, service_date)
		except Exception:
			frappe.log_error(title="Pending KOT dispositions unavailable")
			pending = None
		items.extend(review_items(advisory_summary(branch, service_date), pending, branch, service_date))

	return {
		"branch": branch,
		"service_date": str(service_date),
		"items": items,
		"open_tills": open_tills,
		"has_pos_profile": bool(pos_profiles),
		"unposted_production_is_company_wide": True,
	}
