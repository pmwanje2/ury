import json

import frappe
import frappe.sessions
from frappe.rate_limiter import rate_limit

from ury.brand import get_brand_context, json_for_script
from ury.login_policy import (
	build_guest_idp_logout_url,
	central_authorize_url,
	central_login_policy,
	validate_app_redirect,
)
from ury.ury_pos.floor_pin import CENTRAL_PROVIDER, PAIRED_SSO_REFUSAL, _device, _social_logins

no_cache = 1


def _serve_redirect(target):
	return validate_app_redirect(target, "/ury/serve", "Invalid Serve return destination.")


@frappe.whitelist(allow_guest=True, methods=["POST"])
@rate_limit(limit=20, seconds=60)
def start_central_sso(redirect_to=None):
	"""Mint fresh MAX\\MUS OAuth authorization for /ury/serve (central or mixed mode)."""
	central = central_login_policy()
	if central is None:
		raise frappe.PermissionError(frappe._("Central sign-in is unavailable."))
	paired = _device() is not None
	if paired and not central:
		raise frappe.PermissionError("URY_FLOOR_SSO_PAIRED_FORBIDDEN: " + frappe._(PAIRED_SSO_REFUSAL))
	return {
		"auth_url": central_authorize_url(
			CENTRAL_PROVIDER,
			_serve_redirect(redirect_to),
			paired=bool(central and paired),
		)
	}


@frappe.whitelist(allow_guest=True, methods=["POST"])
@rate_limit(limit=20, seconds=60)
def start_device_idp_logout():
	"""Build a validated Keycloak end-session URL for Guest walk-away recovery on /ury/serve."""
	return {"logout_url": build_guest_idp_logout_url("/login")}


def get_context(context):
	"""Boot context for the staff Serve PWA (/ury/serve/*).

	Same pattern as POS www/pos.py: Guest gets website boot; staff get session
	boot. The HTML document embeds CSRF and must never be cached by the SW.
	"""
	context.update(get_brand_context(surface="staff"))
	csrf_token = frappe.sessions.get_csrf_token()
	frappe.db.commit()  # nosemgrep

	if frappe.session.user == "Guest":
		boot = frappe.website.utils.get_boot_data()
	else:
		try:
			boot = frappe.sessions.get()
		except Exception as e:
			raise frappe.SessionBootFailed from e

	if "server_script_enabled" in frappe.conf:
		enabled = frappe.conf.server_script_enabled
	else:
		enabled = True
	boot["server_script_enabled"] = enabled

	central = central_login_policy()
	boot["central_login"] = central
	boot["disable_user_pass_login"] = central
	if central is None:
		boot["social_logins"] = []
	else:
		try:
			paired = _device() is not None
		except Exception:
			paired = True
		boot["social_logins"] = [] if (paired and not central) else _social_logins(central=True)

	boot["ury_brand"] = context["brand"]
	boot_json = json.dumps(json_for_script(boot))

	context.update(
		{"build_version": frappe.utils.get_build_version(), "boot": boot_json, "csrf_token": csrf_token}
	)
	return context
