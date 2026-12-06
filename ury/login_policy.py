"""Public staff sign-in policy for server-rendered app shells."""

import frappe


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
