import json
from urllib.parse import urlencode

import frappe
from frappe.utils import add_days, cint, getdate

from ury.ury.report_api.day_close_guard import (
	EARLY_CLOSE_PERMITTED_ROLE_CEILING,
	assert_recover_branch_cas,
	build_close_context,
	enforce_branch_day_close,
	last_closed_day_info,
	throw_refusal,
)
from ury.ury.report_api.utils import require_manager


def _assert_branch_business_date_field():
	branch_meta = frappe.get_meta("Branch")
	if branch_meta and not branch_meta.has_field("custom_current_business_date"):
		throw_refusal(
			"FIN-DAYCLOSE-008",
			"FIN-DAYCLOSE-POLICY-BOUNDS",
			frappe._(
				"Branch business date field (custom_current_business_date) is not installed on this site. "
				"Run site migrations before closing or recovering a branch business date."
			),
			stage="controller_validate",
			recoverable=False,
			retryable=False,
			field="branch",
			expected={"required_field": "Branch.custom_current_business_date"},
			title=frappe._("Migration required"),
		)


def _assert_branch_scope(branch, *, write=False):
	if not branch:
		frappe.throw("branch is required")
	if not frappe.has_permission("Branch", "read", doc=branch):
		frappe.throw(frappe._("Not permitted to view this branch."), frappe.PermissionError)
	if write and not frappe.has_permission("Branch", "write", doc=branch):
		frappe.throw(frappe._("Not permitted to close this branch."), frappe.PermissionError)
	company = frappe.db.get_value("Branch", branch, "company")
	if company and not frappe.has_permission("Company", "read", doc=company):
		frappe.throw(frappe._("Not permitted to view this company."), frappe.PermissionError)
	return company


def _collect_checklist_signals(branch, company, service_date):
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
				**row,
				"user_full_name": frappe.db.get_value("User", row["user"], "full_name"),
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
	unposted_fulfilment = [
		row for row in fulfilment_rows
		if not row.get("posted_to_erpnext") or not row.get("posting_reference")
	]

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
			"scope_note": "Fulfilment records or posting intents without submitted posting evidence",
		},
		{
			"key": "stale_reservations",
			"label": "Stale stock reservations",
			"count": len(stale_reservations),
			"blocking": bool(stale_reservations),
			"scope_note": "Reserved rows created before the close date require reconciliation or expiry",
		},
	]
	return items, open_tills, pos_profiles


def _emit_early_close_override_alert(doc, override_meta):
	"""Emit a detective four-eyes alert and immutable comment for every early-close override."""
	branch = doc.get("branch")
	business_date = doc.get("business_date")
	actor = override_meta.get("actor") or frappe.session.user
	reason_code = override_meta.get("reason_code")
	rationale = override_meta.get("rationale")
	minutes_early = override_meta.get("minutes_early")
	eligible_local = override_meta.get("eligible_at_local")

	try:
		frappe.get_doc({
			"doctype": "Comment",
			"comment_type": "Info",
			"reference_doctype": "URY Branch Day Close",
			"reference_name": doc.get("name"),
			"content": (
				f"[EARLY-CLOSE OVERRIDE: {reason_code}] {actor} closed branch {branch} for "
				f"{business_date} {minutes_early}m before normal window ({eligible_local}). "
				f"Rationale: {rationale}"
			),
		}).insert(ignore_permissions=True)
	except Exception:
		frappe.log_error(title="Branch day-close override comment failed")

	alert_roles = sorted(EARLY_CLOSE_PERMITTED_ROLE_CEILING - {"Administrator"})
	try:
		role_rows = frappe.get_all(
			"Has Role",
			filters={"role": ["in", alert_roles], "parenttype": "User"},
			fields=["parent"],
		)
		recipients = sorted({
			row.get("parent")
			for row in (role_rows or [])
			if isinstance(row, dict) and row.get("parent") and row.get("parent") not in ("Guest",)
		})
		other_recipients = [u for u in recipients if u != actor]
		targets = other_recipients or recipients or ["Administrator"]
		subject = frappe._(
			"Early day-close override: {0} closed {1} for {2} ({3})"
		).format(actor, branch, business_date, reason_code)
		body = frappe._(
			"Branch {0} business date {1} was closed {2} minutes before its normal close window ({3}). "
			"Reason: {4}. Rationale: {5}"
		).format(branch, business_date, minutes_early, eligible_local, reason_code, rationale)
		for recipient in targets:
			frappe.get_doc({
				"doctype": "Notification Log",
				"for_user": recipient,
				"from_user": actor,
				"type": "Alert",
				"document_type": "URY Branch Day Close",
				"document_name": doc.get("name"),
				"subject": subject,
				"email_content": body,
			}).insert(ignore_permissions=True)
	except Exception:
		frappe.log_error(title="Branch day-close override alert failed")


def _publish_branch_roll(branch, next_business_date):
	try:
		from ury.ury_pos.business_date import publish_roll

		publish_roll(branch, None, next_business_date)
	except Exception:
		try:
			frappe.publish_realtime(
				f"business_date_update_{branch}",
				{"branch": branch, "property": None, "business_date": str(next_business_date)},
				after_commit=True,
			)
		except Exception:
			pass


@frappe.whitelist(methods=["GET"])
def get_close_day_context(branch=None):
	"""Server-authoritative branch day-close context: branch clock, business date,
	last closed day, 6-state close window, company policy floor notice, and
	hotel-linked audit delegation flag."""
	require_manager()
	company = _assert_branch_scope(branch, write=False)
	return build_close_context(branch, user=frappe.session.user, company=company)


@frappe.whitelist(methods=["GET"])
def get_close_day_checklist(branch=None, service_date=None):
	"""Close-day blocker checklist for a single branch/service date, enriched with
	authoritative branch day-close context (`close_window`, `last_closed_day`,
	`business_date`, `branch_timezone`, `branch_date`, `branch_now`,
	`branch_now_utc`, `effective_floor_notice`)."""
	require_manager()

	if not branch:
		frappe.throw("branch is required")
	if service_date == "":
		frappe.throw("service_date is required")

	company = _assert_branch_scope(branch, write=False)
	context = build_close_context(branch, user=frappe.session.user, company=company)

	resolved_service_date = getdate(service_date) if service_date is not None else getdate(context["business_date"])
	items, open_tills, pos_profiles = _collect_checklist_signals(branch, company, resolved_service_date)

	from ury.ury_pos.void_events import audit_access
	from ury.ury.report_api.void_reporting import advisory_summary, review_items

	if audit_access():
		from ury.ury.api.kitchen_ticket_history import pending_cancellation_items

		try:
			pending = pending_cancellation_items(frappe, branch, resolved_service_date)
		except Exception:
			frappe.log_error(title="Pending KOT dispositions unavailable")
			pending = None
		items.extend(review_items(advisory_summary(branch, resolved_service_date), pending, branch, resolved_service_date))

	return {
		"branch": branch,
		"service_date": str(resolved_service_date),
		"items": items,
		"open_tills": open_tills,
		"has_pos_profile": bool(pos_profiles),
		"unposted_production_is_company_wide": True,
		"branch_timezone": context["branch_timezone"],
		"branch_date": context["branch_date"],
		"branch_now": context["branch_now"],
		"branch_now_utc": context["branch_now_utc"],
		"business_date": context["business_date"],
		"last_closed_day": context["last_closed_day"],
		"close_window": context["close_window"],
		"effective_floor_notice": context["effective_floor_notice"],
		"managed_by_hotel_audit": context["managed_by_hotel_audit"],
		"linked_property": context["linked_property"],
		"hotel_audit_notice": context["hotel_audit_notice"],
		"stuck_date": context["stuck_date"],
	}


@frappe.whitelist(methods=["POST"])
def close_branch_day(
	branch=None,
	expected_business_date=None,
	early_close_override=0,
	early_close_reason_code=None,
	early_close_rationale=None,
	confirm_business_date=None,
	notes=None,
):
	"""Atomically close a standalone branch's operational business date `D` and
	advance `Branch.custom_current_business_date` to `D + 1`.

	Enforces:
	- Manager access + Branch read/write & Company read permissions
	- `FOR UPDATE NOWAIT` serialization lock on `tabBranch` (FIN-DAYCLOSE-007)
	- Hotel-linked branch delegation safety (never forks Property.business_date)
	- Mandatory `expected_business_date` CAS (FIN-DAYCLOSE-001 / FIN-DAYCLOSE-002)
	- Branch-TZ future date hard block (FIN-DAYCLOSE-006, never overridable)
	- Earliest-close cutoff + aware-UTC cooldown (FIN-DAYCLOSE-003)
	- OB52 role-gated 4-factor early-close override (FIN-DAYCLOSE-004/005/009)
	  with immutable audit comment and leadership four-eyes alert.
	"""
	require_manager()
	company = _assert_branch_scope(branch, write=True)

	actor = frappe.session.user
	guard_result = enforce_branch_day_close(
		branch,
		expected_business_date=expected_business_date,
		early_close_override=early_close_override,
		early_close_reason_code=early_close_reason_code,
		early_close_rationale=early_close_rationale,
		confirm_business_date=confirm_business_date,
		user=actor,
		company=company,
	)

	_assert_branch_business_date_field()

	target_date = guard_result["business_date"]
	target_dt = getdate(target_date)
	eff_company = guard_result["company"] or company
	items, open_tills, _profiles = _collect_checklist_signals(branch, eff_company, target_dt)
	open_tills_count = len(open_tills)
	has_warnings = open_tills_count > 0 or any(item.get("blocking") for item in items)
	status = "Completed with Warnings" if has_warnings else "Completed"

	closed_by_name = frappe.db.get_value("User", actor, "full_name") or actor
	override_meta = guard_result["override"]
	closed_at_utc_dt = guard_result["now_utc"].replace(tzinfo=None)

	doc = frappe.get_doc({
		"doctype": "URY Branch Day Close",
		"branch": branch,
		"company": eff_company,
		"business_date": target_date,
		"status": status,
		"run_trigger": "Manual",
		"closed_by": actor,
		"closed_by_name": str(closed_by_name),
		"closed_at_utc": closed_at_utc_dt,
		"closed_at_local": guard_result["closed_at_local_iso"],
		"open_tills_count": open_tills_count,
		"checklist_snapshot": json.dumps({"items": items, "open_tills_count": open_tills_count}, default=str),
		"early_close_override": 1 if override_meta else 0,
		"early_close_reason_code": override_meta["reason_code"] if override_meta else None,
		"early_close_rationale": override_meta["rationale"] if override_meta else None,
		"notes": str(notes or "").strip() or None,
	})
	if getattr(doc, "flags", None) is None:
		doc.flags = frappe._dict()
	doc.flags.ury_day_close_document = doc
	try:
		doc.insert(ignore_permissions=True)
	finally:
		if hasattr(doc.flags, "pop"):
			doc.flags.pop("ury_day_close_document", None)
		elif hasattr(doc.flags, "ury_day_close_document"):
			delattr(doc.flags, "ury_day_close_document")

	next_business_date = str(add_days(target_dt, 1))
	frappe.db.set_value("Branch", branch, "custom_current_business_date", next_business_date)

	if override_meta:
		_emit_early_close_override_alert(doc, override_meta)

	_publish_branch_roll(branch, next_business_date)

	return {
		"day_close": doc.get("name"),
		"branch": branch,
		"company": eff_company,
		"business_date": target_date,
		"next_business_date": next_business_date,
		"status": status,
		"run_trigger": "Manual",
		"closed_by": actor,
		"closed_by_name": str(closed_by_name),
		"closed_at_utc": guard_result["closed_at_utc_iso"],
		"closed_at_local": guard_result["closed_at_local_iso"],
		"open_tills_count": open_tills_count,
		"early_close_override": bool(override_meta),
		"early_close_reason_code": override_meta["reason_code"] if override_meta else None,
	}


@frappe.whitelist(methods=["POST"])
def recover_stuck_branch_business_date(branch=None, expected_business_date=None):
	"""Advance a standalone branch's stuck `custom_current_business_date` from `D`
	to `D + 1` when a completed `URY Branch Day Close` already exists for `D`,
	under `FOR UPDATE NOWAIT` and `expected_business_date` CAS."""
	require_manager()
	_assert_branch_scope(branch, write=True)

	state = assert_recover_branch_cas(branch, expected_business_date=expected_business_date)
	current = state["business_date"]
	completed = last_closed_day_info(
		branch,
		business_date=current,
		now_utc=state["now_utc"],
		tz_name=state["tz_name"],
	)
	if not completed:
		frappe.throw(
			frappe._("No completed day close exists for {0}; nothing to advance.").format(current),
			frappe.ValidationError,
		)

	_assert_branch_business_date_field()

	next_business_date = str(add_days(getdate(current), 1))
	frappe.db.set_value("Branch", branch, "custom_current_business_date", next_business_date)

	_publish_branch_roll(branch, next_business_date)

	return {
		"ok": True,
		"day_close": completed["day_close"],
		"branch": branch,
		"business_date": current,
		"next_business_date": next_business_date,
	}
