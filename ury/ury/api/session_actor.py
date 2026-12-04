"""Session identity for wastage and related stock actions."""

import frappe
from frappe import _


def resolve_actor(actor):
    session_user = frappe.session.user
    if actor in (None, "") or actor == session_user:
        return session_user
    if isinstance(actor, str) and actor and (
        session_user == "Administrator" or "System Manager" in frappe.get_roles(session_user)
    ):
        canonical = frappe.db.get_value("User", {"name": actor, "enabled": 1}, "name")
        if canonical:
            return canonical
        frappe.throw(_("Choose an enabled user for this action."), frappe.PermissionError)
    frappe.throw(
        _("This action runs as the signed-in user. Remove the actor parameter, "
          "or ask a System Manager to act on someone's behalf."),
        frappe.PermissionError,
    )


def delegation_audit(actor):
    return {"session_user": frappe.session.user} if actor != frappe.session.user else {}


def require_distinct_wastage_checker(doc):
    session_user = frappe.session.user.casefold()
    makers = (doc.get("captured_by"), doc.get("owner"))
    if any(maker and maker.casefold() == session_user for maker in makers):
        frappe.throw(
            _("You captured this wastage, so another authorised approver must approve it."),
            frappe.PermissionError,
        )
