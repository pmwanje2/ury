import frappe

from ury.ury_pos.override import PRIVILEGES


def execute():
    """Add the new privileges to active installations without changing existing role choices."""
    roles = set(frappe.get_all("Role", pluck="name"))
    companies = set(frappe.get_all("POS Privilege Rule", pluck="company"))
    for company in companies:
        for code in ("staff_discount", "staff_discount_self"):
            if frappe.db.exists("POS Privilege Rule", {"company": company, "privilege": code}):
                continue
            spec = PRIVILEGES[code]
            for role in roles.intersection(spec.default_authorise_roles + spec.default_perform_roles):
                frappe.get_doc(dict(doctype="POS Privilege Rule", company=company, privilege=code, role=role,
                                    may_perform=int(role in spec.default_perform_roles),
                                    may_authorise=int(role in spec.default_authorise_roles),
                                    requires_reason=int(spec.reason_required))).insert(ignore_permissions=True)
