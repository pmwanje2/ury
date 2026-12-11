import frappe
from frappe.utils import today
from ury.ury_pos.api import getBranch


@frappe.whitelist()
def checklist():
    today_date = today()
    employee = frappe.session.user
    date = ""
    branchName = getBranch()
    has_business_date = False
    get_meta = getattr(frappe, "get_meta", None)
    if callable(get_meta):
        try:
            meta = get_meta("POS Opening Entry")
            has_business_date = bool(meta and meta.has_field("custom_business_date"))
        except Exception:
            has_business_date = False
    fields = ["posting_date"]
    if has_business_date:
        fields.append("custom_business_date")
    pos_opening_list = frappe.get_all(
        "POS Opening Entry",
        filters={"branch": branchName, "docstatus": 1, "status": "Open"},
        fields=fields,
    )

    # if pos is not open
    if not pos_opening_list:
        return {
            "pos_open": 0,
        }

    pos_open = 1
    opening = pos_opening_list[0]
    business_date = (
        (opening.get("custom_business_date") if hasattr(opening, "get") else getattr(opening, "custom_business_date", None))
        if has_business_date
        else None
    )
    posting_date = opening.get("posting_date") if hasattr(opening, "get") else getattr(opening, "posting_date", None)
    pos_posting_date = business_date or posting_date
    user = frappe.get_doc("User", employee)
    user_roles = user.roles

    pos_profile_name = frappe.get_value("POS Profile", {"branch": branchName}, "name")
    pos_profile = frappe.get_doc("POS Profile", pos_profile_name)
    dependent_checklist = pos_profile.dependent_checklist

    # if no checklist in pos profile then return completed
    if not dependent_checklist:
        return {
            "pos_open": pos_open,
            "checklist": 1,
        }

    to_submit_checklists = []
    for checklist in dependent_checklist:
        for user_role in user_roles:
            if checklist.role == user_role.role:
                to_submit_checklists.append(checklist)

    # if no checklist is provided for the user, then return
    if not to_submit_checklists:
        return {
            "pos_open": pos_open,
            "checklist": 1,
        }

    # check if checklist is submitted
    is_checklist_submitted = frappe.db.exists(
        {
            "doctype": "Quality Review",
            "date": pos_posting_date,
            "status": ["in", ["Open", "Passed"]],
            "owner": employee,
        }
    )

    return {
        "pos_open": pos_open,
        "checklist": 1 if is_checklist_submitted else 0,
        "checklist_doc": to_submit_checklists,
        "pos_posting_date": pos_posting_date,
    }
