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
    from ury.ury.api.branch_ownership import branch_owners
    empty_scope = ["in", []] in scope.values()
    branches = []
    # An explicit branch must pass the company check even when no profiles overlap.
    if branch or not empty_scope:
        outlets = frappe.get_all("Branch", filters=branch_filters, fields=["name", "company"])
        owners = branch_owners(outlets, frappe.get_all)
        allowed = scope.get("company")
        outlets = [(name, owner) for name, owner in owners.items() if owner and (not allowed or owner in allowed[1])]
        if branch and not outlets:
            frappe.throw("Branch access required", frappe.PermissionError)
        if not empty_scope:
            branches = outlets
    scope["branch"] = ["in", [name for name, _ in branches]]
    scope["company"] = ["in", sorted({owner for _, owner in branches})]
    return scope
