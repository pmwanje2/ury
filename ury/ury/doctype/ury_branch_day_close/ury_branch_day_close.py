from frappe import _
from frappe.model.document import Document

from ury.ury.report_api.day_close_guard import (
	_cint,
	_frappe,
	_validate_override_rationale,
	throw_refusal,
	user_can_override_early_close,
)


def _assert_trusted_server_write(doc) -> None:
	flags = getattr(doc, "flags", None)
	trusted = (
		flags.get("ury_day_close_document")
		if isinstance(flags, dict)
		else getattr(flags, "ury_day_close_document", None)
	)
	if trusted is not doc:
		throw_refusal(
			"FIN-DAYCLOSE-004",
			"FIN-DAYCLOSE-OVERRIDE-DENIED",
			_("Branch Day Close records are server-managed and can only be created through Branch Day Close."),
			exc=_frappe().PermissionError,
			stage="permission_doctype",
			recoverable=False,
			retryable=False,
			title=_("Day close record protected"),
		)


class URYBranchDayClose(Document):
	def before_insert(self):
		_assert_trusted_server_write(self)

	def validate(self):
		_assert_trusted_server_write(self)
		if _cint(self.get("early_close_override")) == 1:
			frp = _frappe()
			branch = self.get("branch")
			session_user = frp.session.user
			closed_by = self.get("closed_by")
			if not user_can_override_early_close(branch, user=session_user) or (
				closed_by and closed_by != session_user and not user_can_override_early_close(branch, user=closed_by)
			):
				throw_refusal(
					"FIN-DAYCLOSE-004",
					"FIN-DAYCLOSE-OVERRIDE-DENIED",
					_("Your role is not authorized to override an early business-date close."),
					exc=frp.PermissionError,
					stage="permission_doctype",
					recoverable=False,
					retryable=False,
					title=_("Early close override denied"),
				)
			code, rationale = _validate_override_rationale(
				self.get("early_close_reason_code"),
				self.get("early_close_rationale"),
			)
			self.early_close_reason_code = code
			self.early_close_rationale = rationale

	def on_trash(self):
		throw_refusal(
			"FIN-DAYCLOSE-004",
			"FIN-DAYCLOSE-OVERRIDE-DENIED",
			_("Branch Day Close audit records cannot be deleted."),
			exc=_frappe().PermissionError,
			stage="permission_doctype",
			recoverable=False,
			retryable=False,
			title=_("Day close record protected"),
		)
