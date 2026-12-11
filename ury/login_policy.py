"""Public staff sign-in policy for server-rendered app shells."""

import re
from urllib.parse import parse_qsl, unquote, urlencode, urlsplit

import frappe
from frappe import _


def central_login_policy():
    try:
        value = frappe.get_system_settings("disable_user_pass_login")
    except Exception:
        return None
    if value in (1, "1"):
        return True
    if value in (0, "0"):
        return False
    return None


DEFAULT_FLOOR_SSO_MAX_AGE = 300
GUEST_IDP_POST_LOGOUT_PATHS = frozenset({"/pos", "/login"})
_LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})


def _valid_post_logout_redirect_uri(uri, expected_path):
    """Validate Frappe's resolved site redirect URI before handing it to Keycloak."""
    if (
        not isinstance(uri, str)
        or not uri
        or "\\" in uri
        or "#" in uri
        or "?" in uri
        or any(c.isspace() or not c.isprintable() for c in uri)
    ):
        return False
    try:
        parts = urlsplit(uri)
    except ValueError:
        return False
    if parts.username is not None or parts.password is not None or not parts.hostname:
        return False
    if parts.scheme == "https":
        pass
    elif parts.scheme == "http" and parts.hostname in _LOOPBACK_HOSTS:
        pass
    else:
        return False
    return parts.path == expected_path and not parts.query and not parts.fragment


def build_guest_idp_logout_url(post_logout_path):
    """Build a validated Keycloak end-session URL for Guest walk-away device sign-out."""
    if not isinstance(post_logout_path, str) or post_logout_path not in GUEST_IDP_POST_LOGOUT_PATHS:
        return None
    if central_login_policy() is not True:
        return None

    from ury.ury_pos.floor_pin import CENTRAL_PROVIDER, floor_oauth_client_id, https_provider_url

    row = frappe.db.get_value(
        "Social Login Key",
        {"name": CENTRAL_PROVIDER, "enable_social_login": 1},
        ["base_url", "client_id"],
    )
    if not row or len(row) != 2:
        return None
    base_url, row_client_id = row
    base_parts = https_provider_url(base_url, allow_query=False)
    client_id = floor_oauth_client_id(CENTRAL_PROVIDER, row_client_id)
    if not base_parts or not client_id:
        return None

    post_logout_redirect_uri = frappe.utils.get_url(post_logout_path)
    if not _valid_post_logout_redirect_uri(post_logout_redirect_uri, post_logout_path):
        return None

    base_path = base_parts.path.rstrip("/")
    query = urlencode(
        {
            "client_id": client_id,
            "post_logout_redirect_uri": post_logout_redirect_uri,
        }
    )
    return base_parts._replace(
        path=f"{base_path}/protocol/openid-connect/logout",
        query=query,
    ).geturl()


def floor_sso_max_age(max_age=None):
    """Resolve max_age (seconds) for paired Phase 2 MAX\\MUS sign-in."""
    raw = max_age if max_age is not None else (getattr(frappe, "conf", None) or {}).get("ury_floor_sso_max_age")
    if raw is None or isinstance(raw, bool):
        return DEFAULT_FLOOR_SSO_MAX_AGE
    try:
        value = int(raw)
    except (TypeError, ValueError, OverflowError):
        return DEFAULT_FLOOR_SSO_MAX_AGE
    return value if value > 0 else DEFAULT_FLOOR_SSO_MAX_AGE


def central_authorize_url(provider, redirect_to, *, paired=False, max_age=None):
    """Create a fresh native OAuth authorization for a validated return target."""
    from frappe.utils.oauth import get_oauth2_authorize_url
    from ury.ury_pos.floor_pin import floor_oauth_client_id, https_provider_url

    key = frappe.db.get_value("Social Login Key", {"name": provider, "enable_social_login": 1},
        ["social_login_provider", "client_id"])
    client_id = floor_oauth_client_id(provider, key[1]) if key and key[0] else None
    if not client_id:
        raise frappe.ValidationError(_("This sign-in option is unavailable."))
    url = get_oauth2_authorize_url(provider, redirect_to=redirect_to)
    parts = https_provider_url(url)
    if not parts:
        raise frappe.ValidationError(_("Invalid sign-in provider URL."))
    params = parse_qsl(parts.query, keep_blank_values=True)
    states = [v for k, v in params if k == "state"]
    clients = [v for k, v in params if k == "client_id"]
    if len(states) != 1 or not states[0] or clients != [client_id]:
        raise frappe.ValidationError(_("Invalid sign-in provider URL."))
    if provider == "maximus":
        params = [(k, v) for k, v in params if k != "prompt"]
        params.append(("prompt", "login"))
        if paired:
            resolved_max_age = floor_sso_max_age(max_age)
            params = [(k, v) for k, v in params if k != "max_age"]
            params.append(("max_age", str(resolved_max_age)))
    return parts._replace(query=urlencode(params)).geturl()


def validate_app_redirect(target, prefix, error_message):
    """Validate an app-local post-login return destination (e.g. /mosaic or /ury/serve)."""
    if target is None:
        return prefix
    escaped = re.escape(prefix)
    if not isinstance(target, str) or not re.match(rf"^{escaped}(?:[/?#]|$)", target):
        raise frappe.ValidationError(_(error_message))

    decoded = unquote(target)
    # Reject ambiguous separators and traversal before the browser normalizes the URL.
    if (
        re.search(r"//|\\|[\x00-\x1f\x7f]|(?:https?|javascript):", decoded, re.I)
        or re.search(r"%(?:2f|5c|25)|%(?![0-9a-f]{2})", target, re.I)
        or any(segment in (".", "..") for segment in urlsplit(decoded).path.split("/"))
    ):
        raise frappe.ValidationError(_(error_message))
    return target
