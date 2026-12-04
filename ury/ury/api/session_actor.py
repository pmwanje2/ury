"""Session identity for wastage and related stock actions."""

import frappe
from frappe import _


def resolve_actor(actor):
    session_user = frappe.session.user
    if actor is None or actor == session_user:
        return session_user
    if isinstance(actor, str) and actor and (
        session_user == "Administrator" or "System Manager" in frappe.get_roles(session_user)
    ):
        return actor
    frappe.throw(
        _("Wastage actions run as the signed-in user. Remove the actor parameter, "
          "or ask a System Manager to act on someone's behalf."),
        frappe.PermissionError,
    )


def delegation_audit(actor):
    return {"session_user": frappe.session.user} if actor != frappe.session.user else {}
