import re
from urllib.parse import unquote, urlsplit

import frappe
import frappe.sessions
from frappe.rate_limiter import rate_limit

from ury.brand import get_brand_context
from ury.login_policy import central_authorize_url, central_login_policy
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
	if target is None:
		return "/mosaic"
	if not isinstance(target, str) or not re.match(r"^/mosaic(?:[/?#]|$)", target):
		raise frappe.ValidationError(frappe._("Invalid Mosaic return destination."))

	decoded = unquote(target)
	# Reject ambiguous separators and traversal before the browser normalizes the URL.
	if (re.search(r"//|\\|[\x00-\x1f\x7f]|(?:https?|javascript):", decoded, re.I)
			or re.search(r"%(?:2f|5c|25)|%(?![0-9a-f]{2})", target, re.I)
			or any(segment in (".", "..") for segment in urlsplit(decoded).path.split("/"))):
		raise frappe.ValidationError(frappe._("Invalid Mosaic return destination."))
	return target


@frappe.whitelist(allow_guest=True, methods=["POST"])
@rate_limit(limit=20, seconds=60)
def start_central_sso(redirect_to=None):
	if central_login_policy() is not True:
		raise frappe.PermissionError(frappe._("Central sign-in is unavailable."))
	return {"auth_url": central_authorize_url(CENTRAL_PROVIDER, _mosaic_redirect(redirect_to))}
