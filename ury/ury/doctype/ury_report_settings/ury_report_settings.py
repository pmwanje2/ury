# Copyright (c) 2023, Tridz Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

import frappe
from frappe.model.document import Document

from ury.ury.report_api.day_close_guard import (
	DEFAULT_COOLDOWN_MINUTES,
	DEFAULT_EARLIEST_CLOSE_STR,
	DEFAULT_OVERRIDE_ROLES_PRESET,
	validate_cooldown_minutes,
	validate_earliest_close_time,
	validate_override_roles_preset,
)


class URYReportSettings(Document):
	def validate(self):
		if self.extended_hours == 1 and self.hours == 0:
			frappe.throw(
				msg=("Value cannot be zero for Report Settings: <strong>No Of Hours</strong>"),
				title=("Zero Value"),
			)

		raw_earliest = self.get("day_close_earliest_time")
		if raw_earliest is None:
			self.day_close_earliest_time = DEFAULT_EARLIEST_CLOSE_STR
		else:
			self.day_close_earliest_time = validate_earliest_close_time(raw_earliest)

		raw_cooldown = self.get("day_close_cooldown_minutes")
		if raw_cooldown is None:
			self.day_close_cooldown_minutes = DEFAULT_COOLDOWN_MINUTES
		else:
			self.day_close_cooldown_minutes = validate_cooldown_minutes(raw_cooldown)

		raw_preset = self.get("day_close_override_roles_preset")
		if raw_preset is None:
			self.day_close_override_roles_preset = DEFAULT_OVERRIDE_ROLES_PRESET
		else:
			self.day_close_override_roles_preset = validate_override_roles_preset(raw_preset)
