import sys

import frappe
from frappe.custom.doctype.custom_field.custom_field import create_custom_fields

DEFAULT_EARLIEST_CLOSE_STR = "22:00"
DEFAULT_COOLDOWN_MINUTES = 120
DEFAULT_OVERRIDE_ROLES_PRESET = "Finance & Admin"

BRANCH_DAY_CLOSE_FIELDS = {
	"Branch": [
		{
			"fieldname": "custom_current_business_date",
			"label": "Current Business Date",
			"fieldtype": "Date",
			"insert_after": "company",
			"read_only": 1,
			"permlevel": 1,
			"no_copy": 1,
			"description": "Operational business date for standalone branches. Advanced atomically when a branch day close completes.",
		},
	],
}


def _backfill_report_settings_day_close_defaults():
	frp = sys.modules.get("frappe", frappe)
	if not frp.db.exists("DocType", "URY Report Settings"):
		return

	target_fields = (
		"day_close_earliest_time",
		"day_close_cooldown_minutes",
		"day_close_override_roles_preset",
	)
	meta = frp.get_meta("URY Report Settings")
	if meta and not all(meta.has_field(f) for f in target_fields):
		return
	if hasattr(frp.db, "has_column") and not all(
		frp.db.has_column("URY Report Settings", f) for f in target_fields
	):
		return

	rows = frp.get_all(
		"URY Report Settings",
		fields=["name", *target_fields],
		limit_page_length=0,
	)
	for row in rows or []:
		name = row.get("name")
		if not name:
			continue
		updates = {}
		raw_earliest = row.get("day_close_earliest_time")
		if raw_earliest is None or str(raw_earliest).strip() == "":
			updates["day_close_earliest_time"] = DEFAULT_EARLIEST_CLOSE_STR

		raw_cooldown = row.get("day_close_cooldown_minutes")
		if raw_cooldown in (None, "", 0, "0"):
			updates["day_close_cooldown_minutes"] = DEFAULT_COOLDOWN_MINUTES
		else:
			try:
				if int(float(raw_cooldown)) == 0:
					updates["day_close_cooldown_minutes"] = DEFAULT_COOLDOWN_MINUTES
			except (TypeError, ValueError):
				pass

		raw_preset = row.get("day_close_override_roles_preset")
		if raw_preset is None or str(raw_preset).strip() == "":
			updates["day_close_override_roles_preset"] = DEFAULT_OVERRIDE_ROLES_PRESET

		if updates:
			frp.db.set_value("URY Report Settings", name, updates, update_modified=False)


def execute():
	create_custom_fields(BRANCH_DAY_CLOSE_FIELDS, update=True)
	_backfill_report_settings_day_close_defaults()
