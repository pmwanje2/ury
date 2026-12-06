import frappe
import frappe.sessions

from ury.brand import get_brand_context
from ury.login_policy import central_login_policy

no_cache = 1


def get_context(context):
	context["central_login"] = central_login_policy()
	context["authenticated"] = bool(frappe.session.user and frappe.session.user != "Guest")
	context.update(get_brand_context(surface="staff"))
	csrf_token = frappe.sessions.get_csrf_token()
	# Persist a newly generated token before the page is returned.
	frappe.db.commit()  # nosemgrep
	context["csrf_token"] = csrf_token
	return context
