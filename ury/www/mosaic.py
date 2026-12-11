import frappe
import frappe.sessions
from frappe.rate_limiter import rate_limit

from ury.brand import get_brand_context
from ury.login_policy import central_authorize_url, central_login_policy, validate_app_redirect
from ury.ury_pos.floor_pin import CENTRAL_PROVIDER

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


def _mosaic_redirect(target):
	return validate_app_redirect(target, "/mosaic", "Invalid Mosaic return destination.")


@frappe.whitelist(allow_guest=True, methods=["POST"])
@rate_limit(limit=20, seconds=60)
def start_central_sso(redirect_to=None):
	if central_login_policy() is not True:
		raise frappe.PermissionError(frappe._("Central sign-in is unavailable."))
	return {"auth_url": central_authorize_url(CENTRAL_PROVIDER, _mosaic_redirect(redirect_to))}
