from datetime import date, datetime, time, timedelta

import frappe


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
	row = frappe.db.get_value("Night Audit Run", {
		"property": property_name, "business_date": business_date,
		"status": ["in", ["Completed", "Completed with Warnings"]],
	}, ["name", "modified"], as_dict=True, order_by="modified asc")
	if row:
		return {"audit": row.name, "completed_at": row.modified}


def business_day(moment, cutoff):
	return moment.date() - timedelta(days=int(cutoff is not None and moment.time() < cutoff))


def shift_window(start, pinned, cutoff, hotel_date, audit_done=False):
	day = str(pinned or business_day(start, cutoff))
	cap = start + timedelta(days=1, microseconds=1)
	if hotel_date:
		closed = None
		if str(hotel_date) != day:
			closed = "night_audit"
		elif audit_done:
			closed = "audit_stuck"
		return {"day": day, "closed": closed, "deadline": None if closed else cap, "reason": closed or "max_duration"}
	end = datetime.combine(date.fromisoformat(day) + timedelta(days=1), cutoff or time.min)
	return {"day": day, "closed": None, "deadline": min(end, cap),
		"reason": "business_day_end" if end <= cap else "max_duration"}


def posting_deadline(start, pinned, cutoff, hotel_date):
	return shift_window(start, pinned, cutoff, hotel_date)["deadline"] or start


def shift_has_postings(profile, start, *, lock=False):
	# A roll that waited for a concurrent settlement must see its committed sale.
	query = """
		SELECT 1 FROM `tabPOS Invoice` WHERE pos_profile = %s AND docstatus = 1
		AND (posting_date > %s OR (posting_date = %s AND posting_time >= %s)) LIMIT 1
	"""
	if lock:
		query += " FOR UPDATE"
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


def publish_roll(branch, prop, day):
	if branch:
		frappe.publish_realtime(f"business_date_update_{branch}",
			{"branch": branch, "property": prop, "business_date": str(day) if day else None}, after_commit=True)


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
	if frappe.utils.now_datetime() >= start + timedelta(days=1) or shift_has_postings(opening.pos_profile, start, lock=True):
		return False
	values = {"custom_business_date": business_date}
	if frappe.get_meta("POS Opening Entry").has_field("custom_business_date_rolled_from"):
		values["custom_business_date_rolled_from"] = closed_date
	frappe.db.set_value("POS Opening Entry", opening.name, values)
	if frappe.get_meta("POS Invoice").has_field("custom_business_date"):
		frappe.db.set_value("POS Invoice", {"pos_profile": opening.pos_profile, "docstatus": 0},
			"custom_business_date", business_date)
	frappe.get_doc({"doctype": "Comment", "comment_type": "Info", "reference_doctype": "POS Opening Entry",
		"reference_name": opening.name, "content": f"Business date rolled from {pinned} to {business_date}."}
	).insert(ignore_permissions=True)
	return True


def on_business_date_rolled(property, closed_date, business_date):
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
	for branch in branches:
		publish_roll(branch, property, business_date)


@frappe.whitelist(methods=["POST"])
def roll_forward_unposted_shift(pos_opening_entry: str):
	opening = _locked_opening(pos_opening_entry)
	if not opening or (opening.user != frappe.session.user and
		not {"POS Manager", "System Manager"}.intersection(frappe.get_roles())):
		frappe.throw(frappe._("You cannot roll this shift forward."), frappe.PermissionError)
	prop = profile_property(opening.pos_profile)
	day = hotel_business_date(prop)
	if not day or not _roll(opening, opening.custom_business_date, day):
		frappe.throw(frappe._("Only an open, unexpired shift without postings can advance to a later hotel date."))
	publish_roll(frappe.db.get_value("POS Profile", opening.pos_profile, "branch"), prop, day)
	return {"pos_opening_entry": opening.name, "business_date": str(day)}
