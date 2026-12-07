"""Public staff sign-in policy for server-rendered app shells."""

from urllib.parse import parse_qsl, urlencode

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


def central_authorize_url(provider, redirect_to):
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
    return parts._replace(query=urlencode(params)).geturl()
