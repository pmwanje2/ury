from frappe.model.document import Document
from frappe.utils import cint

from ury.ury.report_api.day_close_guard import _validate_override_rationale


class URYBranchDayClose(Document):
	def validate(self):
		if cint(self.get("early_close_override")) == 1:
			code, rationale = _validate_override_rationale(
				self.get("early_close_reason_code"),
				self.get("early_close_rationale"),
			)
			self.early_close_reason_code = code
			self.early_close_rationale = rationale
