"""Paired floor tablets use short PINs only while their till is open.

Refusal ids (closed, append-only):
- URY_FLOOR_PIN_CENTRAL: the site requires MAX\\MUS sign-in.
- URY_FLOOR_ADMIN_REQUIRES_FULL_SIGNIN (PermissionError): PIN sessions cannot administer floor access.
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
- URY_FLOOR_PAIR_NO_MANAGER_PIN (ValidationError): no active manager-eligible user has an enrolled
  Floor PIN for this profile to unpair the tablet.
- URY_FLOOR_DEVICE_NOT_PAIRED, URY_FLOOR_TILL_CLOSED, URY_FLOOR_PIN_LOCKED,
  URY_FLOOR_PIN_REFUSED (AuthenticationError): PIN sign-in refusals, as native login.
- URY_FLOOR_SSO_PAIRED_FORBIDDEN, URY_FLOOR_SSO_AUTH_TIME_INVALID, URY_FLOOR_SSO_AUTH_TIME_STALE,
  URY_FLOOR_SSO_PRIVILEGED_FORBIDDEN (AuthenticationError): paired-tablet SSO admission refusals.
"""

import hashlib
import hmac
import ipaddress
import json
import math
import re
import secrets
import time
from datetime import datetime, timedelta, timezone
from html import escape
from urllib.parse import unquote, urlencode, urlsplit

import frappe
import frappe.sessions
from frappe.auth import LoginAttemptTracker
from frappe.core.doctype.activity_log.activity_log import add_authentication_log
from frappe.rate_limiter import rate_limit
from frappe.utils import get_fullname
from frappe.utils.password import get_encryption_key

CENTRAL_PROVIDER = "maximus"
CENTRAL_MESSAGE = "Sign in with MAX\\MUS."
DEVICE_COOKIE = "ury_floor_device"
MAX_LABEL_LENGTH = 80
RESERVED_CHARACTERS = "|\r\n"
DEFAULT_FLOOR_SSO_MAX_AGE = 300
FLOOR_SSO_CLOCK_SKEW_SECONDS = 60
NO_MANAGER_PIN_MESSAGE = (
	"At least one active manager must enroll a Floor PIN for this outlet before pairing a tablet."
)
AUTH_TIME_INVALID_MESSAGE = "Sign in again with MAX\\MUS to confirm your identity on this tablet."
AUTH_TIME_STALE_MESSAGE = "Your MAX\\MUS sign-in is too old for this floor tablet. Sign in again."
PRIVILEGED_SSO_MESSAGE = (
	"System Manager and Administrator accounts cannot sign in on a paired floor tablet. "
	"Use an unpaired workstation."
)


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


def _is_pin_session() -> bool:
	data = getattr(frappe.session, "data", None) or {}
	return data.get("floor_auth_method") == "pin"


def _require_non_pin_session():
	if _is_pin_session():
		_refuse(
			"URY_FLOOR_ADMIN_REQUIRES_FULL_SIGNIN",
			"Sign in with your full account to manage floor PINs or pair a tablet.",
			frappe.PermissionError,
		)


def _not_permitted(message):
	_refuse("URY_FLOOR_PIN_NOT_PERMITTED", message, frappe.PermissionError)


def _login_disabled(message):
	_refuse("URY_FLOOR_PIN_LOGIN_DISABLED", message, frappe.ValidationError)


class FloorPinAuthenticationError(frappe.AuthenticationError):
	"""A rejected floor credential leaves the current Frappe session untouched."""


def _sign_in_refused(code, message):
	_refuse(code, message, FloorPinAuthenticationError)


def _central_login_enabled():
	getter = getattr(frappe, "get_system_settings", None)
	value = getter("disable_user_pass_login") if callable(getter) else 0
	if isinstance(value, bool):
		return value
	if not isinstance(value, (int, str)):
		return False
	try:
		return int(value) == 1
	except (ValueError, TypeError, OverflowError):
		return False


def floor_pin_available(profile, *, central_login: bool = False) -> bool:
	del central_login
	return not profile.get("disabled") and bool(profile.get("custom_floor_pin_login"))


def _enabled(profile):
	return floor_pin_available(profile)


def _in_outlet_scope(user, profile):
	return (
		isinstance(user, str) and bool(user) and user not in ("Administrator", "Guest")
		and (not profile.get("applicable_for_users") or user in {row.user for row in profile.applicable_for_users})
		and frappe.db.exists("URY User", {"parent": profile.branch, "parenttype": "Branch", "user": user})
	)


def _eligible(user, profile):
	return _in_outlet_scope(user, profile) and _can_hold_pin(user, profile)


def _can_unpair_with_pin(user, profile):
	return _eligible(user, profile) and _is_profile_manager(user, profile)


def _is_profile_manager(user, profile):
	return (
		"URY Manager" in frappe.get_roles(user)
		and bool(frappe.has_permission("POS Profile", "write", profile, user=user))
	)


def _pin_roles(profile):
	return {row.role for row in profile.get("custom_floor_pin_roles") or [] if row.role}


def _profile_pairable(profile):
	return not any(c in profile.name for c in RESERVED_CHARACTERS)


def _active_pin_holders():
	return frappe.get_all(
		"User",
		filters={"enabled": 1, "custom_floor_pin_hash": ["is", "set"]},
		pluck="name",
		limit_page_length=0,
	)


def _has_manager_pin_holder(profile):
	return "URY Manager" in _pin_roles(profile) and any(
		_can_unpair_with_pin(user, profile) for user in _active_pin_holders()
	)


def floor_pairing_readiness(profile, *, user=None) -> dict:
	"""Summarize outlet readiness for a profile writer without exposing the roster."""
	user = user or frappe.session.user
	enabled = _enabled(profile)
	pairable = _profile_pairable(profile)
	roles = _pin_roles(profile)
	manager_role_eligible = "URY Manager" in roles
	reasons = []
	if not enabled:
		reasons.append("POLICY_DISABLED")
	if not pairable:
		reasons.append("PROFILE_NOT_PAIRABLE")
	if not roles:
		reasons.append("NO_FLOOR_ROLES")
	elif not manager_role_eligible:
		reasons.append("MANAGER_ROLE_NOT_ELIGIBLE")

	manager_count = staff_count = 0
	if roles:
		for holder in _active_pin_holders():
			if "URY Manager" in frappe.get_roles(holder):
				if _can_unpair_with_pin(holder, profile):
					manager_count += 1
			elif _eligible(holder, profile):
				staff_count += 1
	if not reasons and not manager_count:
		reasons.append("NO_MANAGER_PIN")

	return {
		"ready": not reasons,
		"policy_enabled": enabled,
		"profile_pairable": pairable,
		"floor_roles_configured": bool(roles),
		"manager_role_eligible": manager_role_eligible,
		"manager_pin_count": manager_count,
		"staff_pin_count": staff_count,
		"caller_is_manager": "URY Manager" in frappe.get_roles(user),
		"caller_can_enroll_self": bool(enabled and not _is_pin_session() and _can_unpair_with_pin(user, profile)),
		"caller_has_floor_pin": bool(frappe.db.get_value("User", user, "custom_floor_pin_hash")),
		"blocking_reasons": reasons,
	}


def _can_hold_pin(user, profile):
	roles = set(frappe.get_roles(user))
	pin_roles = _pin_roles(profile)
	privileged_roles = roles & ({"URY Manager"} | {r.role for r in profile.get("custom_floor_stay_signed_in_roles", [])})
	return (
		user not in ("Administrator", "Guest")
		and "System Manager" not in roles
		and frappe.db.get_value("User", user, "enabled") == 1
		and bool(roles & pin_roles)
		and privileged_roles <= pin_roles
		and (bool(privileged_roles) or not frappe.has_permission("POS Profile", "write", profile, user=user))
	)


def _issuer_allowed(user, profile):
	if user == frappe.session.user:
		return True
	stay_roles = {row.role for row in profile.get("custom_floor_stay_signed_in_roles", [])}
	if not stay_roles.isdisjoint(frappe.get_roles(user)) or frappe.has_permission("POS Profile", "write", profile, user=user):
		return "System Manager" in frappe.get_roles()
	return True


def _signed_pairing():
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
		return (profile, device_id, label), int(epoch) == int(profile.get("custom_floor_device_epoch") or 0)
	except (ValueError, TypeError):
		pass
	return None


def _device():
	pairing = _signed_pairing()
	if pairing:
		device, current_epoch = pairing
		if current_epoch and _enabled(device[0]):
			return device
	return None


def _till_open(profile):
	return bool(frappe.db.exists("POS Opening Entry", {
		"pos_profile": profile.name, "status": "Open", "docstatus": 1,
	}))


def _social_logins(central=False):
	try:
		filters = {"enable_social_login": 1}
		if central:
			filters["name"] = CENTRAL_PROVIDER
		keys = frappe.get_all("Social Login Key", filters=filters,
			fields=["name", "provider_name"], order_by="name asc")
		return [{"name": k.name, "provider_name": k.provider_name or k.name} for k in keys]
	except Exception:
		return []


PAIRED_SSO_REFUSAL = (
	"This browser is paired as a POS floor device. Sign in with your local POS PIN or password, "
	"or ask a POS manager to unpair this browser from /pos."
)


def restrict_floor_login_context(context):
	"""Hide native SSO entry points on paired tablets before an IdP session can start."""
	providers = context.get("provider_logins")
	if not providers:
		return
	if _central_login_enabled():
		providers = [p for p in providers if p.get("name") == CENTRAL_PROVIDER]
		context.update(provider_logins=providers, social_login=bool(providers))
	elif _device() is not None:
		context.update(provider_logins=[], social_login=False)


def _reject_paired_social_callback(request):
	from werkzeug.exceptions import Forbidden
	from werkzeug.wrappers import Response

	message = frappe._(PAIRED_SSO_REFUSAL)
	if (request.headers.get("X-Requested-With") == "XMLHttpRequest"
		or request.accept_mimetypes.best_match(["text/html", "application/json"]) == "application/json"):
		content = json.dumps({"message": f"URY_FLOOR_SSO_PAIRED_FORBIDDEN: {message}"})
		mimetype = "application/json"
	else:
		title = escape(frappe._("Sign-in unavailable"))
		link = escape(frappe._("Back to Sign In"))
		content = (f'<!doctype html><meta charset="utf-8"><title>{title}</title>'
			f'<main><h1>{title}</h1><p>{escape(message)}</p><a href="/login">{link}</a></main>')
		mimetype = "text/html"

	raise Forbidden(response=Response(content, status=403, mimetype=mimetype, headers={
		"Cache-Control": "no-store",
		"Referrer-Policy": "no-referrer",
		"Content-Security-Policy": "default-src 'none'; base-uri 'none'; frame-ancestors 'none'",
	}))


def _floor_sso_max_age(max_age=None):
	raw = max_age if max_age is not None else (getattr(frappe, "conf", None) or {}).get("ury_floor_sso_max_age")
	if raw is None or isinstance(raw, bool):
		return DEFAULT_FLOOR_SSO_MAX_AGE
	try:
		value = int(raw)
	except (TypeError, ValueError, OverflowError):
		return DEFAULT_FLOOR_SSO_MAX_AGE
	return value if value > 0 else DEFAULT_FLOOR_SSO_MAX_AGE


def _validate_floor_sso_auth_time(claims, *, max_age, now=None):
	if not isinstance(claims, dict):
		_refuse("URY_FLOOR_SSO_AUTH_TIME_INVALID", AUTH_TIME_INVALID_MESSAGE, frappe.AuthenticationError)
	raw = claims.get("auth_time")
	if isinstance(raw, bool) or not isinstance(raw, (int, float)):
		_refuse("URY_FLOOR_SSO_AUTH_TIME_INVALID", AUTH_TIME_INVALID_MESSAGE, frappe.AuthenticationError)
	try:
		auth_time = float(raw)
	except OverflowError:
		_refuse("URY_FLOOR_SSO_AUTH_TIME_INVALID", AUTH_TIME_INVALID_MESSAGE, frappe.AuthenticationError)
	if not math.isfinite(auth_time) or auth_time <= 0:
		_refuse("URY_FLOOR_SSO_AUTH_TIME_INVALID", AUTH_TIME_INVALID_MESSAGE, frappe.AuthenticationError)
	current = time.time() if now is None else float(now)
	if auth_time > current + FLOOR_SSO_CLOCK_SKEW_SECONDS:
		_refuse("URY_FLOOR_SSO_AUTH_TIME_INVALID", AUTH_TIME_INVALID_MESSAGE, frappe.AuthenticationError)
	if current - auth_time > max_age:
		_refuse("URY_FLOOR_SSO_AUTH_TIME_STALE", AUTH_TIME_STALE_MESSAGE, frappe.AuthenticationError)
	return auth_time


def check_social_callback_context():
	"""Check pairing in a first-party context before a browser exchanges its OAuth code."""
	request = frappe.request
	path = request.path.rstrip("/")
	# Frappe also accepts its native OAuth callbacks through the legacy cmd dispatcher.
	path_method = path.split("/method/", 1)[1] if "/method/" in path else None
	method = path_method if path_method is not None else frappe.form_dict.get("cmd")
	callback = isinstance(method, str) and method.startswith("frappe.integrations.oauth2_logins.")
	if not callback:
		if path != "/login" or request.method != "GET":
			return
		# Fetch metadata is sufficient for displaying /login. After an IdP redirect
		# the same headers can accompany a callback with Strict cookies withheld.
		if request.headers.get("Sec-Fetch-Dest") == "document" and request.headers.get("Sec-Fetch-Site") in (
			"same-site", "same-origin", "none",
		):
			return
	central = _central_login_enabled()
	if _device() is not None:
		if callback:
			if not central or method != f"frappe.integrations.oauth2_logins.custom/{CENTRAL_PROVIDER}":
				_reject_paired_social_callback(request)
		return
	if not callback and central:
		return
	probe = "__Host-ury-social-cookie-check"
	if request.cookies.get(probe) == "1":
		return  # This Strict cookie arrived, so the Strict pairing cookie could arrive too.
	if request.method != "GET" or "_ury_cookie_check" in request.args:
		raise frappe.AuthenticationError(frappe._("Open sign-in in this browser with cookies enabled."))

	# A 302 stays in the IdP's redirect chain. A new HTML document starts a
	# same-origin navigation, including on already-paired tablets after an upgrade.
	from werkzeug.exceptions import HTTPException
	from werkzeug.wrappers import Response

	query = urlencode([*request.args.items(multi=True), ("_ury_cookie_check", "1")])
	response = Response(
		f'<!doctype html><meta http-equiv="refresh" content="0;url=?{escape(query)}">',
		content_type="text/html; charset=utf-8",
		headers={
			"Cache-Control": "no-store",
			"Referrer-Policy": "no-referrer",
			"Content-Security-Policy": "default-src 'none'; base-uri 'none'; frame-ancestors 'none'",
		},
	)
	response.set_cookie(probe, "1", secure=True, httponly=True, samesite="Strict", max_age=120)
	raise HTTPException(response=response)


def validate_floor_sso_login(user=None, provider=None, claims=None):
	"""Runs after native OAuth validation, before Frappe creates the login session."""
	frappe.flags.floor_social_provider = None
	frappe.flags.floor_social_method = None
	frappe.flags.floor_sso_state = None
	central = _central_login_enabled()
	device = _device()
	if central and provider != CENTRAL_PROVIDER:
		_refuse("URY_FLOOR_PIN_CENTRAL", CENTRAL_MESSAGE, frappe.AuthenticationError)
	if not central and device is not None:
		_refuse("URY_FLOOR_SSO_PAIRED_FORBIDDEN", PAIRED_SSO_REFUSAL, frappe.AuthenticationError)
	state = frappe.form_dict.get("state")
	key = f"ury_floor_sso_state:{state}"
	meta = frappe.cache.get_value(key, use_local_cache=False) if state else None
	paired_meta = bool(meta and meta.get("paired"))
	paired = device is not None or paired_meta
	verified_state = None
	if meta is not None:
		# Only the winner of the Redis deletion can certify this login attempt.
		if frappe.cache.delete(frappe.cache.make_key(key)) != 1 or meta["provider"] != provider:
			if central and not paired:
				pass  # Native OAuth succeeded on an unpaired workstation; omit unverified floor state.
			else:
				raise frappe.AuthenticationError(frappe._("Invalid sign-in attempt."))
		else:
			# Reject a still-live authorization issued to a tablet when central login is off.
			if paired_meta and not central:
				_refuse("URY_FLOOR_SSO_PAIRED_FORBIDDEN", PAIRED_SSO_REFUSAL, frappe.AuthenticationError)
			verified_state = state
	if paired:
		_validate_floor_sso_auth_time(claims, max_age=_floor_sso_max_age())
		if (
			not isinstance(user, str)
			or not user
			or user in ("Administrator", "Guest")
			or "System Manager" in set(frappe.get_roles(user))
		):
			_refuse("URY_FLOOR_SSO_PRIVILEGED_FORBIDDEN", PRIVILEGED_SSO_MESSAGE, frappe.AuthenticationError)
		frappe.flags.floor_social_provider = provider
		frappe.flags.floor_social_method = "floor_sso"
		frappe.flags.floor_sso_state = verified_state
		return
	# Native social logins on unpaired workstations have no floor proof.
	frappe.flags.floor_social_provider = provider
	frappe.flags.floor_social_method = "social_unverified"
	frappe.flags.floor_sso_state = verified_state


def record_floor_social_session(login_manager=None):
	method = frappe.flags.floor_social_method
	if method:
		frappe.session.data.floor_social_provider = frappe.flags.floor_social_provider
		frappe.session.data.floor_auth_method = method
		frappe.session.data.floor_sso_state = frappe.flags.floor_sso_state
		frappe.local.session_obj.update(force=True)


# Fetch port blocking: https://fetch.spec.whatwg.org/#port-blocking
FETCH_BAD_PORTS = frozenset({
	0, 1, 7, 9, 11, 13, 15, 17, 19, 20, 21, 22, 23, 25, 37, 42, 43, 53, 69, 77, 79, 87, 95,
	101, 102, 103, 104, 109, 110, 111, 113, 115, 117, 119, 123, 135, 137, 139, 143, 161, 179,
	389, 427, 465, 512, 513, 514, 515, 526, 530, 531, 532, 540, 548, 554, 556, 563, 587, 601,
	636, 989, 990, 993, 995, 1719, 1720, 1723, 2049, 3659, 4045, 4190, 5060, 5061, 6000, 6566,
	6665, 6666, 6667, 6668, 6669, 6679, 6697, 10080,
})


def _valid_provider_host(host):
	try:
		ipaddress.ip_address(host)
		return "%" not in host  # Browser URLs do not support IPv6 zone identifiers.
	except ValueError:
		pass
	try:
		name = host.encode("idna").decode("ascii").lower().removesuffix(".")
	except UnicodeError:
		return False
	labels = name.split(".")
	# Browsers interpret a numeric final label as the end of an IPv4 address.
	return (len(name) <= 253 and not re.fullmatch(r"[0-9]+|0x[0-9a-f]*", labels[-1])
		and all(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label) for label in labels))


def https_provider_url(url, *, allow_query=True):
	"""Validate provider URLs before constructing browser redirects."""
	if (not isinstance(url, str) or "\\" in url or "#" in url or ("?" in url and not allow_query)
			or any(c.isspace() or not c.isprintable() for c in url)):
		return None
	try:
		parts = urlsplit(url)
		if (parts.scheme != "https" or not parts.hostname or parts.username is not None
				or parts.password is not None or not _valid_provider_host(parts.hostname)):
			return None
		if "[" in parts.netloc and not re.fullmatch(r"\[[0-9a-fA-F:.]+\](?::[0-9]+)?", parts.netloc):
			return None
		port = parts.port
		if port is not None and port in FETCH_BAD_PORTS:
			return None
		return parts
	except ValueError:
		return None


def floor_oauth_client_id(provider, row_client_id):
	# Match Frappe's get_oauth_keys without reading the client secret for the guest pad.
	config = frappe.conf.get(f"{provider}_login")
	client_id = config.get("client_id") if config else row_client_id
	return client_id if isinstance(client_id, str) and client_id.strip() else None


def get_floor_pad():
	"""Page context for /pos with optional keypad bounds."""
	central = _central_login_enabled()
	device = _device()
	request = getattr(frappe, "request", None)
	context = {"paired": bool(device), "till_open": bool(device and _till_open(device[0]))}
	# _device only returns a pairing for a currently enabled profile.
	context["floor_pin_login"] = bool(device)
	context["has_paired_cookie"] = bool(request and request.cookies.get(DEVICE_COOKIE))
	if central:
		context["central_login"] = True
	context["social_logins"] = [] if (device is not None and not central) else _social_logins(central)
	method = frappe.session.data.get("floor_auth_method")
	if method in ("pin", "floor_sso", "social_unverified"):
		context["auth_method"] = method
		if method != "pin":
			context["social_provider"] = frappe.session.data.get("floor_social_provider")
		if state := frappe.session.data.get("floor_sso_state"):
			context["sso_state"] = state
			context["sso_user"] = frappe.session.user
	if device:
		policy = floor_pin_policy(device[0])
		bounds = {key: policy[key] for key in ("min_length", "max_length")}
		if bounds != {"min_length": 4, "max_length": 4}:
			context.update(bounds)
	return context


@frappe.whitelist(methods=["POST"])
def pair_device(pos_profile, label):
	_require_non_pin_session()
	profile = frappe.get_doc("POS Profile", pos_profile)
	if not frappe.has_permission("POS Profile", "write", profile):
		_not_permitted("This tablet cannot be paired.")
	if not _enabled(profile):
		_login_disabled("Floor PIN sign-in is off for this POS Profile.")
	label = (label or "").strip()
	if not label or len(label) > MAX_LABEL_LENGTH or any(c in label for c in RESERVED_CHARACTERS):
		_refuse("URY_FLOOR_TABLET_LABEL_INVALID", "Enter a tablet label of up to 80 characters.", frappe.ValidationError)
	if not _profile_pairable(profile):
		_refuse("URY_FLOOR_PROFILE_NOT_PAIRABLE", "This POS Profile name cannot be used for a floor tablet.", frappe.ValidationError)
	if not _has_manager_pin_holder(profile):
		_refuse("URY_FLOOR_PAIR_NO_MANAGER_PIN", NO_MANAGER_PIN_MESSAGE, frappe.ValidationError)
	payload = f"v1|{profile.name}|{secrets.token_hex(8)}|{int(profile.get('custom_floor_device_epoch') or 0)}|{label}"
	# CookieManager uses Werkzeug's default Path=/; it does not accept a path argument.
	frappe.local.cookie_manager.set_cookie(
		DEVICE_COOKIE, f"{payload}|{_digest('ury-floor-device-v1', payload)}",
		httponly=True, secure=True, samesite="Strict", max_age=400 * 86400,
	)
	profile.add_comment("Info", f"Floor tablet '{escape(label)}' paired by {escape(frappe.session.user)}")


@frappe.whitelist(allow_guest=True, methods=["GET"])
def is_guest_session():
	return frappe.session.user == "Guest"


@frappe.whitelist(allow_guest=True, methods=["POST"])
def unpair_device(expected_user=None, pin=None):
	frappe.form_dict.pop("pin", None)
	return _unpair_device(expected_user, pin)


@rate_limit(limit=10, seconds=60)
def _unpair_device(expected_user, pin):
	cookies = frappe.request.cookies
	user = frappe.session.user
	if expected_user is not None and expected_user != user:
		_not_permitted("The active session changed. Reload this browser.")
	if not cookies.get(DEVICE_COOKIE):
		return
	pairing = _signed_pairing()
	device = None
	if pairing:
		paired_device, current_epoch = pairing
		if not _enabled(paired_device[0]):
			if user == "Guest" or not frappe.has_permission("POS Profile", "write", paired_device[0]):
				_not_permitted("This tablet cannot be unpaired.")
			return _finish_unpair(cookies, user)
		if current_epoch:
			device = paired_device
	actor = user
	detail = ""
	if device:
		profile, _, label = device
		if user == "Guest":
			actor = _verify_floor_pin(pin, device, floor_pin_policy(profile), require_manager=True)
		elif not frappe.has_permission("POS Profile", "write", profile):
			_not_permitted("This tablet cannot be unpaired.")
		detail = f" ({escape(label)})"
		profile.add_comment("Info", f"Floor tablet '{escape(label)}' unpaired by {escape(actor)}")
	elif user == "Guest" or not any(
		frappe.has_permission("POS Profile", "write", name)
		for name in frappe.get_list("POS Profile", pluck="name", limit_page_length=0)
	):
		_not_permitted("This tablet cannot be unpaired.")
	_finish_unpair(cookies, actor, detail)


def _finish_unpair(cookies, actor, detail=""):
	if actor != "Guest":
		add_authentication_log(f"Floor tablet unpaired{detail} by {escape(actor)}", actor, operation="Logout")
	if frappe.session.user != "Guest":
		frappe.local.login_manager.logout()
	for key in (DEVICE_COOKIE, "__Host-ury-social-cookie-check"):
		if key in cookies:
			frappe.local.cookie_manager.set_cookie(
				key, "", max_age=0, httponly=True, secure=True, samesite="Strict",
			)


def _managed_profile(pos_profile, *, require_enabled=True):
	if not isinstance(pos_profile, str) or not pos_profile.strip():
		_not_permitted("Select a POS Profile you manage.")
	try:
		profile = frappe.get_doc("POS Profile", pos_profile)
	except frappe.DoesNotExistError:
		_not_permitted("Select a POS Profile you manage.")
	if not frappe.has_permission("POS Profile", "write", profile):
		_not_permitted("Select a POS Profile you manage.")
	if require_enabled and not _enabled(profile):
		_login_disabled("Floor PIN sign-in is off for this POS Profile.")
	return profile


def _require_eligible(user, profile):
	if not isinstance(user, str) or not user or not _eligible(user, profile):
		_refuse("URY_FLOOR_PIN_TARGET_INELIGIBLE", "This user cannot get a floor PIN.", frappe.ValidationError)


@frappe.whitelist(methods=["POST"])
def revoke_pin(user, pos_profile):
	_require_non_pin_session()
	profile = _managed_profile(pos_profile, require_enabled=not _central_login_enabled())
	# A disabled or promoted waiter may still hold a previously issued PIN.
	if not _in_outlet_scope(user, profile):
		_refuse("URY_FLOOR_PIN_TARGET_INELIGIBLE", "This user is outside this outlet.", frappe.ValidationError)
	frappe.db.set_value("User", user, "custom_floor_pin_hash", None, update_modified=False)
	add_authentication_log(f"Floor PIN revoked for {user} by {frappe.session.user}", frappe.session.user)
	return {"revoked": True, "user": user}


@frappe.whitelist(methods=["POST"])
def issue_pin(user, pos_profile):
	_require_non_pin_session()
	profile = _managed_profile(pos_profile)
	_require_eligible(user, profile)
	eligible = [profile]
	rows = frappe.get_all("POS Profile", filters={"custom_floor_pin_login": 1, "disabled": 0}, fields=["name"])
	for row in rows:
		if row.name != profile.name:
			other = frappe.get_doc("POS Profile", row.name)
			if _enabled(other) and _eligible(user, other):
				eligible.append(other)

	if not all(_issuer_allowed(user, outlet) for outlet in eligible):
		_refuse("URY_FLOOR_PIN_TARGET_INELIGIBLE", "Only this manager or a System Manager may issue their PIN.", frappe.PermissionError)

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
	_require_non_pin_session()
	profile = _managed_profile(pos_profile)
	roster = []
	candidates = frappe.get_all("User", or_filters={"enabled": 1, "custom_floor_pin_hash": ["is", "set"]}, pluck="name")
	for user in candidates:
		if not _in_outlet_scope(user, profile):
			continue
		can_hold = _can_hold_pin(user, profile)
		can_issue = can_hold and _issuer_allowed(user, profile)
		has_pin = bool(frappe.db.get_value("User", user, "custom_floor_pin_hash"))
		if can_issue or has_pin:
			roster.append({
				"user": user, "full_name": get_fullname(user), "has_pin": has_pin, "can_issue": can_issue,
				"is_self": user == frappe.session.user,
				"is_manager": can_hold and _is_profile_manager(user, profile),
			})
	roster.sort(key=lambda row: (
		not row["is_self"], not row["is_manager"],
		(row["full_name"] or row["user"]).casefold(), row["user"].casefold(),
	))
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
	profile = device[0]
	if not _till_open(profile):
		_sign_in_refused("URY_FLOOR_TILL_CLOSED", "Sign in with username while the till is closed.")
	policy = floor_pin_policy(profile)
	user = _verify_floor_pin(pin, device, policy, expected_user=expected_user)
	frappe.local.login_manager.login_as(user, session_end=(datetime.now(timezone.utc) + timedelta(minutes=policy["session_minutes"])).isoformat())
	frappe.session.data.floor_auth_method = "pin"
	frappe.local.session_obj.update(force=True)
	frappe.sessions.clear_sessions(user, keep_current=True)
	return {"user": user, "full_name": get_fullname(user), "csrf_token": frappe.sessions.get_csrf_token()}


def _verify_floor_pin(pin, device, policy, expected_user=None, require_manager=False):
	profile, device_id, label = device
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
	if (not user or (expected_user is not None and user != expected_user) or not _eligible(user, profile)
			or (require_manager and not _can_unpair_with_pin(user, profile))):
		short.add_failure_attempt()
		day.add_failure_attempt()
		add_authentication_log(f"Floor PIN refused on tablet '{escape(label)}'", "Guest", status="Failed")
		frappe.db.commit()  # As LoginManager.fail: retain the audit across the refusal rollback.
		_sign_in_refused("URY_FLOOR_PIN_REFUSED", "That PIN didn't work.")
	short.add_success_attempt()
	return user
