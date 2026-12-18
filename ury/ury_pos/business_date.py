import logging
import math
from contextlib import contextmanager
from datetime import date, datetime, time, timedelta
from functools import partial

import frappe


# Only the server replay entry points can attach this identity to an invoice.
_REPLAY_PROOF = object()


def mark_verified_replay(invoice, capture):
	invoice._ury_replay_proof = (_REPLAY_PROOF, capture)
	invoice.flags.ury_trusted_offline_capture = True
	invoice.flags._ury_offline_posting_dt = capture


def verified_replay(invoice, capture):
	return getattr(invoice, "_ury_replay_proof", None) == (_REPLAY_PROOF, capture)


def profile_property(pos_profile):
	if not frappe.db.exists("DocType", "Property"):
		return None
	branch = frappe.db.get_value("POS Profile", pos_profile, "branch")
	if branch and frappe.get_meta("Branch").has_field("custom_property"):
		mapped = frappe.db.get_value("Branch", branch, "custom_property")
		if mapped:
			return mapped
	company = frappe.db.get_value("POS Profile", pos_profile, "company")
	if company and frappe.get_meta("Property").has_field("company"):
		properties = frappe.get_all("Property", filters={"company": company}, pluck="name", limit_page_length=2)
		if len(properties) == 1:
			return properties[0]
	return None


def property_business_date(pos_profile):
	return hotel_business_date(profile_property(pos_profile))


def hotel_business_date(prop):
	if prop and frappe.get_meta("Property").has_field("business_date"):
		return frappe.db.get_value("Property", prop, "business_date")


def done_audit(property_name, business_date):
	if not property_name or not business_date or not frappe.db.exists("DocType", "Night Audit Run"):
		return None
	fields = ["name", "creation"]
	if frappe.get_meta("Night Audit Run").has_field("finished_at"):
		fields.append("finished_at")
	row = frappe.db.get_value("Night Audit Run", {
		"property": property_name, "business_date": business_date,
		"status": ["in", ["Completed", "Completed with Warnings"]],
	}, fields, as_dict=True, order_by="creation asc")
	if row:
		return {"audit": row.name, "completed_at": row.get("finished_at") or row.creation}


def _doc_value(doc, fieldname):
	if doc is None:
		return None
	if isinstance(doc, dict):
		return doc.get(fieldname)
	getter = getattr(doc, "get", None)
	if callable(getter):
		try:
			return getter(fieldname)
		except Exception:
			pass
	return getattr(doc, fieldname, None)


def profile_day_cutoff(pos_profile: str):
	"""POS Profile.custom_business_day_start as a time, or None."""
	if pos_profile and frappe.get_meta("POS Profile").has_field("custom_business_day_start"):
		value = frappe.get_cached_value("POS Profile", pos_profile, "custom_business_day_start")
		# MariaDB represents an explicit midnight cutoff as timedelta(0).
		if value not in (None, ""):
			return frappe.utils.get_time(value)
	return None


def service_day(doc) -> str:
	"""Allowance/consumption day. Precedence matches bridge scripts 30/31/32:
	custom_service_date -> service_date -> posting_date. Returns an ISO date string."""
	for fieldname in ("custom_service_date", "service_date", "posting_date"):
		value = _doc_value(doc, fieldname)
		if value not in (None, ""):
			return str(value)[:10]
	return ""


def check_business_date(doc, cutoff=None) -> str | None:
	"""The business date of a POS Invoice.

	Prefers the shift-stamped `custom_business_date` (meta-guarded). When that
	field is absent or empty and a POS cutoff time is provided, derives the
	business date from `(posting_date, posting_time)` via `business_day(...)`
	so post-midnight checks before cutoff resolve to the prior business day
	rather than raw calendar `posting_date`.
	"""
	if frappe.get_meta("POS Invoice").has_field("custom_business_date"):
		value = _doc_value(doc, "custom_business_date")
		if value not in (None, ""):
			return str(value)[:10]
	if cutoff is not None:
		posting_date = _doc_value(doc, "posting_date")
		if posting_date not in (None, ""):
			posting_time = _doc_value(doc, "posting_time")
			if isinstance(posting_time, timedelta):
				base_day = (
					posting_date
					if isinstance(posting_date, date) and not isinstance(posting_date, datetime)
					else date.fromisoformat(str(posting_date)[:10])
				)
				posted = datetime.combine(base_day, time.min) + posting_time
			else:
				t_part = str(posting_time or "00:00:00").strip()
				h_part = t_part.split(":", 1)[0]
				if len(h_part) == 1 and h_part.isdigit():
					t_part = f"0{t_part}"
				posted = frappe.utils.get_datetime(f"{str(posting_date)[:10]} {t_part}")
			return str(business_day(posted, cutoff))
	return None


def opening_business_date(opening, cutoff) -> str:
	pinned = _doc_value(opening, "custom_business_date")
	if pinned not in (None, ""):
		return str(pinned)[:10]
	start = _doc_value(opening, "period_start_date")
	if not isinstance(start, datetime):
		start = frappe.utils.get_datetime(start)
	return str(business_day(start, cutoff))


DEFAULT_SHIFT_MODE = "Multi-Shift (Timed)"
SINGLE_SHIFT_MODE = "Single Shift per Business Day"
DEFAULT_MAX_SHIFT_HOURS = 24
DEFAULT_SHIFT_WARNING_MINUTES = 60


def _effective_shift_hours(max_shift_hours, shift_mode=DEFAULT_SHIFT_MODE):
	"""Return None when untimed (Single Shift + <= 0), else a positive finite hour cap."""
	try:
		hours = None if max_shift_hours is None else float(max_shift_hours)
	except (TypeError, ValueError):
		hours = None
	if shift_mode == SINGLE_SHIFT_MODE and (hours is None or not math.isfinite(hours) or hours <= 0):
		return None
	if hours is None or not math.isfinite(hours) or hours <= 0:
		return float(DEFAULT_MAX_SHIFT_HOURS)
	return hours


def profile_shift_policy(pos_profile: str | None) -> dict:
	"""Read governed shift policy fields from POS Profile (meta-guarded).

	Uses 3-arg frappe.get_cached_value (same pattern as profile_day_cutoff) so
	cached POS Profile lookups require zero extra DB round trips and stay
	compatible with 3-arg db.get_value unit test doubles.
	Defaults match legacy behavior (Multi-Shift Timed, 24h max, 60m warning) so
	existing profiles without the custom fields remain 100% unchanged.
	"""
	policy = {
		"shift_mode": DEFAULT_SHIFT_MODE,
		"max_shift_hours": DEFAULT_MAX_SHIFT_HOURS,
		"warning_minutes": DEFAULT_SHIFT_WARNING_MINUTES,
		"business_date_source": None,
	}
	if not pos_profile:
		return policy
	meta = frappe.get_meta("POS Profile")
	if not meta:
		return policy
	row = {}
	for field in (
		"custom_shift_mode",
		"custom_max_shift_hours",
		"custom_shift_expiry_warning_minutes",
		"custom_business_date_source",
	):
		if meta.has_field(field):
			row[field] = frappe.get_cached_value("POS Profile", pos_profile, field)
	if not row:
		return policy
	raw_mode = row.get("custom_shift_mode")
	mode = raw_mode.strip() if isinstance(raw_mode, str) else ""
	if mode in (DEFAULT_SHIFT_MODE, SINGLE_SHIFT_MODE):
		policy["shift_mode"] = mode
	raw_hours = row.get("custom_max_shift_hours")
	if raw_hours not in (None, ""):
		try:
			hours = float(raw_hours)
			if math.isfinite(hours):
				if policy["shift_mode"] == SINGLE_SHIFT_MODE and hours >= 0:
					policy["max_shift_hours"] = int(hours) if hours.is_integer() else hours
				elif hours > 0:
					policy["max_shift_hours"] = int(hours) if hours.is_integer() else hours
		except (TypeError, ValueError):
			pass
	raw_warn = row.get("custom_shift_expiry_warning_minutes")
	if raw_warn not in (None, ""):
		try:
			warn_f = float(raw_warn)
			if math.isfinite(warn_f) and warn_f >= 0:
				policy["warning_minutes"] = int(warn_f)
		except (TypeError, ValueError):
			pass
	raw_source = row.get("custom_business_date_source")
	source = raw_source.strip() if isinstance(raw_source, str) else ""
	if source in ("Hotel Night Audit", "POS Cutoff"):
		policy["business_date_source"] = source
	return policy


def business_day(moment, cutoff):
	return moment.date() - timedelta(days=int(cutoff is not None and moment.time() < cutoff))


def shift_window(
	start,
	pinned,
	cutoff,
	hotel_date,
	audit_done=False,
	*,
	max_shift_hours=DEFAULT_MAX_SHIFT_HOURS,
	shift_mode=DEFAULT_SHIFT_MODE,
):
	day = str(pinned or business_day(start, cutoff))
	effective_hours = _effective_shift_hours(max_shift_hours, shift_mode)
	cap = None if effective_hours is None else start + timedelta(hours=effective_hours, microseconds=1)
	if hotel_date:
		closed = None
		if str(hotel_date) != day:
			closed = "night_audit"
		elif audit_done:
			closed = "audit_stuck"
		if closed:
			return {"day": day, "closed": closed, "deadline": None, "reason": closed}
		return {"day": day, "closed": None, "deadline": cap, "reason": None if cap is None else "max_duration"}
	end = datetime.combine(date.fromisoformat(day) + timedelta(days=1), cutoff or time.min)
	if cap is None:
		return {"day": day, "closed": None, "deadline": end, "reason": "business_day_end"}
	return {"day": day, "closed": None, "deadline": min(end, cap),
		"reason": "business_day_end" if end <= cap else "max_duration"}


def posting_deadline(
	start,
	pinned,
	cutoff,
	hotel_date,
	*,
	max_shift_hours=DEFAULT_MAX_SHIFT_HOURS,
	shift_mode=DEFAULT_SHIFT_MODE,
):
	window = shift_window(
		start,
		pinned,
		cutoff,
		hotel_date,
		max_shift_hours=max_shift_hours,
		shift_mode=shift_mode,
	)
	if window["closed"] is None and window["deadline"] is None:
		return None
	return window["deadline"] or start


def shift_has_postings(profile, start):
	query = """
		SELECT 1 FROM `tabPOS Invoice` WHERE pos_profile = %s AND docstatus = 1
		AND (posting_date > %s OR (posting_date = %s AND posting_time >= %s)) LIMIT 1
	"""
	return bool(frappe.db.sql(query, (profile, start.date(), start.date(), start.time())))


def publish_shift_close(profile):
	if not profile.get("branch"):
		return
	prop = profile_property(profile.name)
	day = hotel_business_date(prop)
	if not day:
		value = profile.get("custom_business_day_start")
		cutoff = frappe.utils.get_time(value) if value not in (None, "") else None
		day = business_day(frappe.utils.now_datetime(), cutoff)
	publish_roll(profile.branch, prop, day)


def publish_roll(branch, prop, day, *, after_commit=True):
	if branch:
		frappe.publish_realtime(f"business_date_update_{branch}",
			{"branch": branch, "property": prop, "business_date": str(day) if day else None}, after_commit=after_commit)


def _locked_opening(name):
	return frappe.db.get_value("POS Opening Entry", name,
		["name", "user", "pos_profile", "custom_business_date", "docstatus", "status", "period_start_date"],
		as_dict=True, for_update=True)


def _roll(opening, closed_date, business_date):
	if not opening or opening.docstatus != 1 or opening.status != "Open" or not opening.custom_business_date:
		return False
	pinned = str(opening.custom_business_date)
	if pinned > str(closed_date) or str(business_date) <= pinned:
		return False
	start = frappe.utils.get_datetime(opening.period_start_date)
	policy = profile_shift_policy(opening.pos_profile)
	effective_hours = _effective_shift_hours(policy["max_shift_hours"], policy["shift_mode"])
	if (effective_hours is not None and frappe.utils.now_datetime() >= start + timedelta(hours=effective_hours)) or shift_has_postings(opening.pos_profile, start):
		return False
	values = {"custom_business_date": business_date}
	if frappe.get_meta("POS Opening Entry").has_field("custom_business_date_rolled_from"):
		values["custom_business_date_rolled_from"] = closed_date
	frappe.db.set_value("POS Opening Entry", opening.name, values)
	if frappe.get_meta("POS Invoice").has_field("custom_business_date"):
		drafts = {"pos_profile": opening.pos_profile, "docstatus": 0}
		for name in frappe.get_all("POS Invoice", filters=drafts, pluck="name", order_by="name"):
			# Include the PK in every UPDATE and recheck draft ownership at write time.
			frappe.db.set_value("POS Invoice", {"name": name, **drafts}, "custom_business_date", business_date)
	frappe.get_doc({"doctype": "Comment", "comment_type": "Info", "reference_doctype": "POS Opening Entry",
		"reference_name": opening.name, "content": f"Business date rolled from {pinned} to {business_date}."}
	).insert(ignore_permissions=True)
	return True


@contextmanager
def _roll_connection():
	# Frappe's commit/rollback drain or discard callbacks on that DB object.
	# A private connection keeps Kamra's remaining callbacks and realtime queue intact.
	outer_db = frappe.local.db
	outer_log = getattr(frappe.local, "_realtime_log", None)
	if outer_log is not None:
		del frappe.local._realtime_log
	try:
		frappe.connect(set_admin_as_user=False)
		frappe.db.multisql({
			"mariadb": "SET SESSION TRANSACTION ISOLATION LEVEL READ COMMITTED",
			"postgres": "SET SESSION CHARACTERISTICS AS TRANSACTION ISOLATION LEVEL READ COMMITTED",
		})
		yield
	finally:
		roll_db = frappe.local.db
		frappe.local.db = outer_db
		if outer_log is not None:
			frappe.local._realtime_log = outer_log
		elif hasattr(frappe.local, "_realtime_log"):
			del frappe.local._realtime_log
		if roll_db is not outer_db:
			roll_db.close()


def on_business_date_rolled(property, closed_date, business_date):
	frappe.db.after_commit.add(partial(_after_hotel_commit, property, closed_date, business_date))


def _after_hotel_commit(prop, closed_date, business_date):
	try:
		from ury.ury_pos.till_controls import _is_concurrent_row_change_error

		with _roll_connection():
			for attempt in range(3):
				try:
					if str(hotel_business_date(prop)) != str(business_date):
						return
					branches = _roll_property_shifts(prop, closed_date, business_date)
					frappe.db.commit()
				except Exception as exc:
					frappe.db.rollback()
					if attempt < 2 and _is_concurrent_row_change_error(exc):
						continue
					raise
				for branch in branches:
					publish_roll(branch, prop, business_date, after_commit=False)
				return
	except Exception:
		try:
			frappe.log_error(title="POS shift roll failed", message=frappe.get_traceback(), defer_insert=True)
		except Exception:
			logging.getLogger(__name__).exception("Could not record POS shift roll failure for %s", prop)


def _roll_property_shifts(property, closed_date, business_date):
	branches = set()
	if frappe.get_meta("Branch").has_field("custom_property"):
		branches.update(frappe.get_all("Branch", filters={"custom_property": property}, pluck="name"))
	company = frappe.db.get_value("Property", property, "company") if frappe.get_meta("Property").has_field("company") else None
	profiles = set()
	if branches:
		profiles.update(frappe.get_all("POS Profile", filters={"branch": ["in", list(branches)]}, pluck="name"))
	if company:
		for profile in frappe.get_all("POS Profile", filters={"company": company}, pluck="name"):
			if profile not in profiles and profile_property(profile) == property:
				profiles.add(profile)
				branches.add(frappe.db.get_value("POS Profile", profile, "branch"))
	if profiles and frappe.get_meta("POS Opening Entry").has_field("custom_business_date"):
		names = frappe.get_all("POS Opening Entry", filters={"pos_profile": ["in", sorted(profiles)],
			"docstatus": 1, "status": "Open", "custom_business_date": ["<=", closed_date]}, pluck="name", order_by="name")
		for name in names:
			opening = _locked_opening(name)
			if opening and opening.pos_profile in profiles:
				_roll(opening, closed_date, business_date)
	return branches


@frappe.whitelist(methods=["POST"])
def roll_forward_unposted_shift(pos_opening_entry: str):
	from ury.ury_pos.outlet_context import assert_outlet_access

	opening = frappe.db.get_value("POS Opening Entry", pos_opening_entry, ["pos_profile", "user"], as_dict=True)
	if not opening:
		frappe.throw(frappe._("Shift not found."), frappe.PermissionError)
	profile = opening.pos_profile
	assert_outlet_access(profile)
	user = (frappe.session.user or "").casefold()
	manager = (opening.user or "").casefold() != user and bool(
		{"POS Manager", "System Manager"}.intersection(frappe.get_roles())
	)
	if not manager and (opening.user or "").casefold() != user:
		frappe.throw(frappe._("You cannot roll this shift forward."), frappe.PermissionError)

	with _roll_connection():
		opening = _locked_opening(pos_opening_entry)
		if not opening or opening.pos_profile != profile or (not manager and (opening.user or "").casefold() != user):
			frappe.throw(frappe._("Shift assignment changed."), frappe.PermissionError)
		prop = profile_property(profile)
		day = hotel_business_date(prop)
		if not day or not _roll(opening, opening.custom_business_date, day):
			frappe.throw(frappe._("Only an open, unexpired shift without postings can advance to a later hotel date."))
		publish_roll(frappe.db.get_value("POS Profile", profile, "branch"), prop, day)
		frappe.db.commit()
	return {"pos_opening_entry": opening.name, "business_date": str(day)}
