import json
from hashlib import sha256
from urllib.parse import parse_qs, urlsplit

import frappe
import frappe.sessions
from frappe import _
from frappe.rate_limiter import rate_limit
from frappe.utils.telemetry import capture

from ury.brand import get_brand, get_brand_context, get_theme_context, json_for_script
from ury.login_policy import build_guest_idp_logout_url, central_authorize_url, central_login_policy
from ury.ury_pos.floor_pin import CENTRAL_MESSAGE, CENTRAL_PROVIDER, PAIRED_SSO_REFUSAL, _device, get_floor_pad

no_cache = 1

def _receipt_copy_session(csrf_token):
	return sha256(("receipt-copy:" + csrf_token).encode()).hexdigest()


@frappe.whitelist(allow_guest=True, methods=["POST"])
@rate_limit(limit=20, seconds=60)
def start_floor_sso(provider: str):
	"""Mint fresh OAuth state even when the sign-in screen has been idle for hours."""
	central = central_login_policy() is True
	paired = _device() is not None
	if central and provider != CENTRAL_PROVIDER:
		raise frappe.PermissionError(f"URY_FLOOR_PIN_CENTRAL: {_(CENTRAL_MESSAGE)}")
	if paired and not central:
		raise frappe.PermissionError("URY_FLOOR_SSO_PAIRED_FORBIDDEN: " + _(PAIRED_SSO_REFUSAL))
	url = central_authorize_url(provider, "/pos?sso_login=1", paired=paired)
	state = parse_qs(urlsplit(url).query)["state"][0]
	meta = {"provider": provider, "paired": True} if paired else {"provider": provider}
	frappe.cache.set_value(f"ury_floor_sso_state:{state}", meta, expires_in_sec=600)
	return {"auth_url": url, "previous_session": _receipt_copy_session(frappe.sessions.get_csrf_token())}


@frappe.whitelist(allow_guest=True, methods=["POST"])
@rate_limit(limit=20, seconds=60)
def start_device_idp_logout():
	"""Build a validated Keycloak end-session URL for Guest walk-away recovery on /pos."""
	return {"logout_url": build_guest_idp_logout_url("/pos")}


@frappe.whitelist(methods=["GET"])
def get_receipt_copy_session():
	"""Identify the current cookie session before choosing a pending copy on a shared till."""
	csrf_token = frappe.sessions.get_csrf_token()
	return {
		"user": frappe.session.user,
		"receipt_copy_session": _receipt_copy_session(csrf_token),
		"csrf_token": csrf_token,
	}


def get_context(context):
	context.update(get_brand_context(surface="staff"))
	context.update(get_theme_context())
	csrf_token = frappe.sessions.get_csrf_token()
	# Manually commit the CSRF token here
	frappe.db.commit()  # nosemgrep

	if frappe.session.user == "Guest":
		boot = frappe.website.utils.get_boot_data()
	else:
		try:
			boot = frappe.sessions.get()
		except Exception as e:
			raise frappe.SessionBootFailed from e

	# add server_script_enabled in boot
	if "server_script_enabled" in frappe.conf:
		enabled = frappe.conf.server_script_enabled
	else:
		enabled = True
	boot["server_script_enabled"] = enabled

	# Bind reloadable copy requests to this login without storing a session secret in the browser queue.
	boot["receipt_copy_session"] = _receipt_copy_session(csrf_token)
	boot["disable_user_pass_login"] = central_login_policy()
	boot["ury_brand"] = context["brand"]
	boot_json = json.dumps(json_for_script(boot))

	context.update(
		{"build_version": frappe.utils.get_build_version(), "boot": boot_json, "csrf_token": csrf_token}
	)
	try:
		context["floor_pad"] = get_floor_pad() if boot["disable_user_pass_login"] is not None else {"policy_error": True}
	except Exception:
		context["floor_pad"] = {"policy_error": True}
	return context


@frappe.whitelist(methods=["POST"])
def get_context_for_dev():
	if not frappe.conf.developer_mode:
		frappe.throw(_("This method is only meant for developer mode"))
	if "System Manager" not in frappe.get_roles():
		frappe.throw(_("Not permitted"), frappe.PermissionError)
	return json.loads(get_boot())


def get_boot():
	try:
		boot = frappe.sessions.get()
	except Exception as e:
		raise frappe.SessionBootFailed from e

	boot["receipt_copy_session"] = _receipt_copy_session(frappe.sessions.get_csrf_token())
	boot["push_relay_server_url"] = frappe.conf.get("push_relay_server_url")
	boot["ury_brand"] = get_brand(surface="staff")
	boot_json = json.dumps(json_for_script(boot))

	return boot_json
