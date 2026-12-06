import json
from hashlib import sha256
from urllib.parse import parse_qsl, urlencode

import frappe
import frappe.sessions
from frappe import _
from frappe.rate_limiter import rate_limit
from frappe.utils.telemetry import capture

from ury.brand import get_brand, get_brand_context, get_theme_context, json_for_script
from ury.login_policy import central_login_policy
from ury.ury_pos.floor_pin import PAIRED_SSO_REFUSAL, _device, floor_oauth_client_id, get_floor_pad, https_provider_url

no_cache = 1

def _receipt_copy_session(csrf_token):
	return sha256(("receipt-copy:" + csrf_token).encode()).hexdigest()


@frappe.whitelist(allow_guest=True, methods=["POST"])
@rate_limit(limit=20, seconds=60)
def start_floor_sso(provider: str):
	"""Mint fresh OAuth state even when the sign-in screen has been idle for hours."""
	from frappe.utils.oauth import get_oauth2_authorize_url

	if _device() is not None:
		raise frappe.PermissionError("URY_FLOOR_SSO_PAIRED_FORBIDDEN: " + _(PAIRED_SSO_REFUSAL))
	key = frappe.db.get_value("Social Login Key", {"name": provider, "enable_social_login": 1},
		["social_login_provider", "client_id"])
	client_id = floor_oauth_client_id(provider, key[1]) if key and key[0] else None
	if not client_id:
		raise frappe.ValidationError(_("This sign-in option is unavailable."))
	url = get_oauth2_authorize_url(provider, redirect_to="/pos?sso_login=1")
	parts = https_provider_url(url)
	if not parts:
		raise frappe.ValidationError(_("Invalid sign-in provider URL."))
	params = parse_qsl(parts.query, keep_blank_values=True)
	states = [v for k, v in params if k == "state"]
	clients = [v for k, v in params if k == "client_id"]
	if len(states) != 1 or not states[0] or clients != [client_id]:
		raise frappe.ValidationError(_("Invalid sign-in provider URL."))
	frappe.cache.set_value(f"ury_floor_sso_state:{states[0]}",
		{"provider": provider}, expires_in_sec=600)
	if provider == "maximus":
		params = [(k, v) for k, v in params if k != "prompt"]
		params.append(("prompt", "login"))
	return {"auth_url": parts._replace(query=urlencode(params)).geturl(), "previous_session": _receipt_copy_session(frappe.sessions.get_csrf_token())}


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
