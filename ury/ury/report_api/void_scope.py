"""Report-only authorization. Table reads must bind every returned scope filter."""
import frappe

from ury.ury_pos.void_events import AUDIT_ROLES


def report_scope(branch=None, profile=None, *, legacy_manager=False):
    from frappe.permissions import get_user_permissions

    roles = AUDIT_ROLES | ({"Manager"} if legacy_manager else set())
    if not roles.intersection(frappe.get_roles()):
        frappe.throw("Void audit access required", frappe.PermissionError)
    for value in (branch, profile):
        if value is not None and not isinstance(value, str):
            frappe.throw("Invalid outlet filter")

    permissions = get_user_permissions(frappe.session.user)
    scope = {}
    for doctype, field, requested in (("Branch", "branch", branch), ("Company", "company", None),
                                      ("POS Profile", "pos_profile", profile)):
        rules = permissions.get(doctype, [])
        # This projection joins several sources. Intersect their effective grants
        # so a restriction applying to one source survives the join.
        limits = []
        for target in ("Branch", "Company", "POS Profile", "POS Invoice", "POS Void Event", "URY KOT"):
            relevant = [r["doc"] for r in rules if not r.get("applicable_for") or r["applicable_for"] == target]
            if relevant:
                limits.append(set(relevant))
        allowed = set.intersection(*limits) if limits else None
        if allowed is not None and requested and requested not in allowed:
            frappe.throw("Outlet access required", frappe.PermissionError)
        if field == "company" and allowed == set():
            frappe.throw("Outlet access required", frappe.PermissionError)
        if requested:
            scope[field] = requested
        elif allowed is not None:
            scope[field] = ["in", sorted(allowed)]

    branch_filters = {}
    if "branch" in scope:
        branch_filters["name"] = scope["branch"]
    if "company" in scope:
        branch_filters["company"] = scope["company"]
    empty_scope = ["in", []] in scope.values()
    branches = []
    # An explicit branch must pass the company check even when no profiles overlap.
    if branch or not empty_scope:
        outlets = frappe.get_all("Branch", filters=branch_filters, fields=["name", "company"])
        outlets = [outlet for outlet in outlets if outlet.company]
        if branch and not outlets:
            frappe.throw("Branch access required", frappe.PermissionError)
        if not empty_scope:
            branches = outlets
    scope["branch"] = ["in", [b.name for b in branches]]
    scope["company"] = ["in", sorted({b.company for b in branches})]
    return scope
