"""Paired floor tablets use short PINs only while their till is open.

Refusal ids (closed, append-only):
- URY_FLOOR_PIN_NOT_PERMITTED (PermissionError): caller lacks POS Profile write permission.
- URY_FLOOR_TABLET_LABEL_INVALID (ValidationError): tablet label is blank, too long or has
  a reserved character.
- URY_FLOOR_PROFILE_NOT_PAIRABLE (ValidationError): the POS Profile name cannot be carried
  in the signed device cookie.
- URY_FLOOR_PIN_POLICY_CONFLICT (ValidationError): eligible profiles have disjoint PIN lengths.
- URY_FLOOR_PIN_ISSUE_EXHAUSTED (ValidationError): no free PIN was found after retries.
- URY_FLOOR_PIN_LOGIN_DISABLED (ValidationError): the POS Profile has floor PIN login off or is
  disabled, or no POS Profile has floor PIN login on.
- URY_FLOOR_PIN_TARGET_INELIGIBLE (ValidationError): the user cannot hold a floor PIN (disabled,
  off-branch, no floor role, System Manager or Administrator).
- URY_FLOOR_DEVICE_NOT_PAIRED, URY_FLOOR_TILL_CLOSED, URY_FLOOR_PIN_LOCKED,
  URY_FLOOR_PIN_REFUSED (AuthenticationError): PIN sign-in refusals, as native login.
"""

import hashlib
import hmac
import re
import secrets
from datetime import datetime, timedelta, timezone
from html import escape
from urllib.parse import parse_qsl, unquote, urlencode, urlsplit, urlunsplit

import frappe
import frappe.sessions
from frappe.auth import LoginAttemptTracker
from frappe.core.doctype.activity_log.activity_log import add_authentication_log
from frappe.rate_limiter import rate_limit
from frappe.utils import get_fullname
from frappe.utils.password import get_encryption_key

DEVICE_COOKIE = "ury_floor_device"
MAX_LABEL_LENGTH = 80
RESERVED_CHARACTERS = "|\r\n"


# Keep the existing daily brake and never allow a weaker short-window policy.
FLOOR_PIN_SETTINGS = {
	"min_length": (4, 4, 12),
	"max_length": (4, 4, 12),
	"max_attempts": (5, 1, 5),
	"lockout_minutes": (5, 5, 1440),
	"session_minutes": (20, 1, 1440),
}


def floor_pin_policy(profile):
	policy = {}
	for name, (default, minimum, maximum) in FLOOR_PIN_SETTINGS.items():
		try:
			value = int(profile.get(f"custom_floor_pin_{name}"))
		except (TypeError, ValueError, OverflowError):
			value = default
		policy[name] = max(minimum, min(maximum, value or default))
	policy["max_length"] = max(policy["min_length"], policy["max_length"])
	return policy


def _key(purpose):
	return hmac.digest(get_encryption_key().encode(), purpose.encode(), "sha256")


def _digest(purpose, value):
	return hmac.new(_key(purpose), value.encode(), hashlib.sha256).hexdigest()


def _refuse(code, message, exc):
	frappe.throw(f"{code}: {frappe._(message)}", exc)


def _not_permitted(message):
	_refuse("URY_FLOOR_PIN_NOT_PERMITTED", message, frappe.PermissionError)


def _login_disabled(message):
	_refuse("URY_FLOOR_PIN_LOGIN_DISABLED", message, frappe.ValidationError)


def _sign_in_refused(code, message):
	_refuse(code, message, frappe.AuthenticationError)


def _enabled(profile):
	return not profile.get("disabled") and profile.get("custom_floor_pin_login")


def _in_outlet_scope(user, profile):
	return (
		isinstance(user, str) and bool(user) and user not in ("Administrator", "Guest")
		and (not profile.get("applicable_for_users") or user in {row.user for row in profile.applicable_for_users})
		and frappe.db.exists("URY User", {"parent": profile.branch, "parenttype": "Branch", "user": user})
	)


def _eligible(user, profile):
	return _in_outlet_scope(user, profile) and _can_hold_pin(user, profile)


def _can_hold_pin(user, profile):
	roles = set(frappe.get_roles(user))
	return (
		user not in ("Administrator", "Guest")
		and "System Manager" not in roles
		and frappe.db.get_value("User", user, "enabled") == 1
		and bool(roles & {r.role for r in profile.get("custom_floor_pin_roles", [])})
	)


def _device():
	try:
		token = unquote((frappe.request.cookies if frappe.request else {}).get(DEVICE_COOKIE, ""))
		payload, signature = token.rsplit("|", 1)
		if not hmac.compare_digest(_digest("ury-floor-device-v1", payload), signature):
			return None
		version, name, device_id, epoch, label = payload.split("|")
		if version != "v1" or not re.fullmatch(r"[0-9a-f]{16}", device_id):
			return None
		if not frappe.db.exists("POS Profile", name):
			return None
		profile = frappe.get_doc("POS Profile", name)
		if _enabled(profile) and int(epoch) == int(profile.get("custom_floor_device_epoch") or 0):
			return profile, device_id, label
	except (ValueError, TypeError):
		pass
	return None


def _till_open(profile):
	return bool(frappe.db.exists("POS Opening Entry", {
		"pos_profile": profile.name, "status": "Open", "docstatus": 1,
	}))


def _social_logins(paired):
	try:
		from frappe.utils.oauth import get_oauth2_authorize_url

		keys = frappe.get_all("Social Login Key", filters={"enable_social_login": 1},
			fields=["name", "provider_name"], order_by="name asc")
	except Exception:
		return []

	logins = []
	for key in keys:
		try:
			url = get_oauth2_authorize_url(key.name, redirect_to="/pos?sso_login=1")
			parts = urlsplit(url)
			if parts.scheme not in ("https", "http") or not parts.hostname:
				continue
			if paired:
				params = parse_qsl(parts.query, keep_blank_values=True)
				prompts = {p for k, v in params if k == "prompt" for p in v.split()} - {"none"}
				prompts.add("login")
				query = [(k, v) for k, v in params if k != "prompt"]
				query.append(("prompt", " ".join(sorted(prompts))))
				url = urlunsplit(parts._replace(query=urlencode(query)))
			logins.append({"name": key.name, "provider_name": key.provider_name or key.name, "auth_url": url})
		except Exception:
			# One incomplete provider must not disable the other sign-in options.
			continue
	return logins


def get_floor_pad():
	"""Page context for /pos with optional keypad bounds."""
	device = _device()
	context = {"paired": bool(device), "till_open": bool(device and _till_open(device[0]))}
	context["social_logins"] = _social_logins(bool(device))
	if device:
		policy = floor_pin_policy(device[0])
		bounds = {key: policy[key] for key in ("min_length", "max_length")}
		if bounds != {"min_length": 4, "max_length": 4}:
			context.update(bounds)
	return context


@frappe.whitelist(methods=["POST"])
def pair_device(pos_profile, label):
	profile = frappe.get_doc("POS Profile", pos_profile)
	if not frappe.has_permission("POS Profile", "write", profile):
		_not_permitted("This tablet cannot be paired.")
	if not _enabled(profile):
		_login_disabled("Floor PIN sign-in is off for this POS Profile.")
	label = (label or "").strip()
	if not label or len(label) > MAX_LABEL_LENGTH or any(c in label for c in RESERVED_CHARACTERS):
		_refuse("URY_FLOOR_TABLET_LABEL_INVALID", "Enter a tablet label of up to 80 characters.", frappe.ValidationError)
	if any(c in profile.name for c in RESERVED_CHARACTERS):
		_refuse("URY_FLOOR_PROFILE_NOT_PAIRABLE", "This POS Profile name cannot be used for a floor tablet.", frappe.ValidationError)
	payload = f"v1|{profile.name}|{secrets.token_hex(8)}|{int(profile.get('custom_floor_device_epoch') or 0)}|{label}"
	# CookieManager uses Werkzeug's default Path=/; it does not accept a path argument.
	frappe.local.cookie_manager.set_cookie(
		DEVICE_COOKIE, f"{payload}|{_digest('ury-floor-device-v1', payload)}",
		httponly=True, secure=True, samesite="Strict", max_age=400 * 86400,
	)
	profile.add_comment("Info", f"Floor tablet '{escape(label)}' paired by {escape(frappe.session.user)}")


def _managed_profile(pos_profile):
	if not isinstance(pos_profile, str) or not pos_profile.strip():
		_not_permitted("Select a POS Profile you manage.")
	try:
		profile = frappe.get_doc("POS Profile", pos_profile)
	except frappe.DoesNotExistError:
		_not_permitted("Select a POS Profile you manage.")
	if not frappe.has_permission("POS Profile", "write", profile):
		_not_permitted("Select a POS Profile you manage.")
	if not _enabled(profile):
		_login_disabled("Floor PIN sign-in is off for this POS Profile.")
	return profile


def _require_eligible(user, profile):
	if not isinstance(user, str) or not user or not _eligible(user, profile):
		_refuse("URY_FLOOR_PIN_TARGET_INELIGIBLE", "This user cannot get a floor PIN.", frappe.ValidationError)


@frappe.whitelist(methods=["POST"])
def revoke_pin(user, pos_profile):
	profile = _managed_profile(pos_profile)
	# A disabled or promoted waiter may still hold a previously issued PIN.
	if not _in_outlet_scope(user, profile):
		_refuse("URY_FLOOR_PIN_TARGET_INELIGIBLE", "This user is outside this outlet.", frappe.ValidationError)
	frappe.db.set_value("User", user, "custom_floor_pin_hash", None, update_modified=False)
	add_authentication_log(f"Floor PIN revoked for {user} by {frappe.session.user}", frappe.session.user)
	return {"revoked": True, "user": user}


@frappe.whitelist(methods=["POST"])
def issue_pin(user, pos_profile):
	profile = _managed_profile(pos_profile)
	_require_eligible(user, profile)
	eligible = [profile]
	rows = frappe.get_all("POS Profile", filters={"custom_floor_pin_login": 1, "disabled": 0}, fields=["name"])
	for row in rows:
		if row.name != profile.name:
			other = frappe.get_doc("POS Profile", row.name)
			if _enabled(other) and _eligible(user, other):
				eligible.append(other)

	# One PIN hash is shared by all eligible tablets. Use the longest common length.
	policies = [floor_pin_policy(profile) for profile in eligible]
	length = min(policy["max_length"] for policy in policies)
	if length < max(policy["min_length"] for policy in policies):
		_refuse(
			"URY_FLOOR_PIN_POLICY_CONFLICT",
			"Align the floor PIN length settings for this staff member’s eligible POS profiles before issuing a PIN.",
			frappe.ValidationError,
		)
	previous = frappe.db.get_value("User", user, "custom_floor_pin_hash")
	for _ in range(20):
		pin = f"{secrets.randbelow(10 ** length):0{length}d}"
		pin_hash = _digest("ury-floor-pin-v1", pin)
		if pin_hash == previous:
			continue
		try:
			frappe.db.set_value("User", user, "custom_floor_pin_hash", pin_hash, update_modified=False)
		except Exception as error:
			# db.set_value raises the driver error; Document saves raise UniqueValidationError.
			if isinstance(error, frappe.UniqueValidationError) or frappe.db.is_unique_key_violation(error):
				continue
			raise
		add_authentication_log(f"Floor PIN issued for {user} by {frappe.session.user}", frappe.session.user)
		return {"pin": pin}
	_refuse("URY_FLOOR_PIN_ISSUE_EXHAUSTED", "A PIN could not be issued. Try again.", frappe.ValidationError)


@frappe.whitelist(methods=["GET"])
def pin_staff(pos_profile):
	profile = _managed_profile(pos_profile)
	roster = []
	candidates = frappe.get_all("User", or_filters={"enabled": 1, "custom_floor_pin_hash": ["is", "set"]}, pluck="name")
	for user in candidates:
		if not _in_outlet_scope(user, profile):
			continue
		can_issue = _can_hold_pin(user, profile)
		has_pin = bool(frappe.db.get_value("User", user, "custom_floor_pin_hash"))
		if can_issue or has_pin:
			roster.append({"user": user, "full_name": get_fullname(user), "has_pin": has_pin, "can_issue": can_issue})
	return roster


@frappe.whitelist(allow_guest=True, methods=["POST"])
def sign_in(pin, expected_user=None):
	# Scrub before rate_limit too: even a rate-limited request must not log its PIN.
	frappe.form_dict.pop("pin", None)
	return _sign_in(pin, expected_user)


@rate_limit(limit=60, seconds=60)
def _sign_in(pin, expected_user=None):
	device = _device()
	if not device:
		_sign_in_refused("URY_FLOOR_DEVICE_NOT_PAIRED", "Sign in with username to pair this tablet.")
	profile, device_id, label = device
	if not _till_open(profile):
		_sign_in_refused("URY_FLOOR_TILL_CLOSED", "Sign in with username while the till is closed.")
	policy = floor_pin_policy(profile)
	short = LoginAttemptTracker(
		f"ury-floor-short:{device_id}",
		max_consecutive_login_attempts=policy["max_attempts"] - 1,
		lock_interval=policy["lockout_minutes"] * 60,
	)
	day = LoginAttemptTracker(f"ury-floor-day:{device_id}", max_consecutive_login_attempts=19, lock_interval=86400)
	if not short.is_user_allowed() or not day.is_user_allowed():
		_sign_in_refused("URY_FLOOR_PIN_LOCKED", "PIN sign-in is paused on this tablet.")
	user = None
	if (isinstance(pin, str) and policy["min_length"] <= len(pin) <= policy["max_length"]
			and re.fullmatch(r"[0-9]+", pin)):
		user = frappe.db.get_value("User", {"custom_floor_pin_hash": _digest("ury-floor-pin-v1", pin), "enabled": 1}, "name")
	if not user or (expected_user is not None and user != expected_user) or not _eligible(user, profile):
		short.add_failure_attempt()
		day.add_failure_attempt()
		add_authentication_log(f"Floor PIN refused on tablet '{escape(label)}'", "Guest", status="Failed")
		frappe.db.commit()  # As LoginManager.fail: retain the audit across the refusal rollback.
		_sign_in_refused("URY_FLOOR_PIN_REFUSED", "That PIN didn't work.")
	short.add_success_attempt()
	frappe.local.login_manager.login_as(user, session_end=(datetime.now(timezone.utc) + timedelta(minutes=policy["session_minutes"])).isoformat())
	frappe.sessions.clear_sessions(user, keep_current=True)
	return {"user": user, "full_name": get_fullname(user), "csrf_token": frappe.sessions.get_csrf_token()}
