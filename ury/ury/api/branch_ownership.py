"""Resolve branch ownership using the configured branch, restaurant, then enabled tills."""
import frappe


def branch_owners(outlets, get_all, consulted_sources=None):
    owners = {row.name: row.company for row in outlets}
    missing = {name for name, owner in owners.items() if not owner}
    for doctype in ("URY Restaurant", "POS Profile"):
        if not missing:
            break
        if consulted_sources is not None:
            consulted_sources.add(doctype)
        filters = {"branch": ["in", sorted(missing)]}
        if doctype == "POS Profile":
            filters["disabled"] = 0
        candidates = {}
        for row in get_all(doctype, filters=filters, fields=["branch", "company"]):
            if row.company:
                candidates.setdefault(row.branch, set()).add(row.company)
        for name, companies in candidates.items():
            missing.discard(name)
            if len(companies) == 1:
                owners[name] = next(iter(companies))
    return owners


def branch_owner(branch, consulted_sources=None):
    owner = frappe.db.get_value("Branch", branch, "company")
    if owner:
        return owner
    outlets = frappe.db.get_all("Branch", filters={"name": branch}, fields=["name", "company"])
    return branch_owners(outlets, frappe.db.get_all, consulted_sources).get(branch)


def all_branch_companies():
    branches = frappe.db.get_all("Branch", filters={}, fields=["name", "company"])
    return tuple(sorted((branch, owner) for branch, owner in branch_owners(branches, frappe.db.get_all).items()
                        if owner))
