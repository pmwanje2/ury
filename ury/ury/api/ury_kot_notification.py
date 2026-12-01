import frappe
from frappe.utils import add_to_date, now_datetime


def get_users_with_role(role_name, branch=None):
    """
    Get users holding a specific role, optionally scoped to a branch.

    When branch is provided, returns only users who are both:
    - Assigned to that branch (via URY User child table on Branch)
    - Hold the specified role

    Args:
        role_name: Name of the role to look up
        branch: Optional branch name to scope results (system-wide if None)

    Returns:
        List of dicts with keys: name, full_name, email
    """
    users_with_role = frappe.get_all(
        "Has Role", filters={"role": role_name}, fields=["parent as user"]
    )

    user_ids = [user["user"] for user in users_with_role]

    if branch and user_ids:
        # Filter to users assigned to the specified branch
        branch_users = frappe.db.sql(
            """
            SELECT DISTINCT user
            FROM `tabURY User`
            WHERE parent = %s AND parenttype = 'Branch' AND user IN ({})
            """.format(",".join(["%s"] * len(user_ids))),
            [branch] + user_ids,
            as_dict=False
        )
        user_ids = [user[0] for user in branch_users]

    if not user_ids:
        return []

    user_details = frappe.get_all(
        "User",
        filters={"name": ("in", user_ids)},
        fields=["name", "full_name", "email"],
    )

    return user_details


@frappe.whitelist()
def order_delay_notification(id):
    kot_doc = frappe.get_doc("URY KOT", id)
    if not frappe.has_permission("URY KOT", "write", doc=kot_doc):
        frappe.throw(frappe._("Not permitted to send notifications for this KOT"), frappe.PermissionError)

    table = kot_doc.restaurant_table
    tableOrTakeaway = "Take Away"
    if table:
        tableOrTakeaway = table
    order_status = frappe.db.get_value("URY KOT", id, "order_status")
    from ury.ury.api.kitchen_ticket_history import current_ticket_owner

    invoice_id = current_ticket_owner(frappe, id, kot_doc.invoice).name
    order_id = invoice_id[-5:]
    kot_type = frappe.db.get_value("URY KOT", id, "type")
    pos_profile = frappe.db.get_value("URY KOT", id, "pos_profile")
    items = frappe.get_all(
        "URY KOT Items",
        fields=["item_name", "quantity"],
        filters={"parent": id, "parenttype": "KOT"},
        order_by="idx",
    )

    # the check's short name, typed at the till, so escaped
    guest_label = (kot_doc.get("custom_guest_label") or "").strip()
    guest = frappe.utils.escape_html(guest_label) if guest_label else ""

    subject = f"""Order # {order_id} Delayed"""
    if guest:
        subject += f" · {guest}"

    message = f"""
            <ul>
                <li><b> Table : </b> {tableOrTakeaway}</li>
                {f"<li><b> Guest : </b> {guest}</li>" if guest else ""}
                <li><b> Order Type : </b> {kot_type}</li>
                
            
            <ul>
    """

    message += """
            </ul></li>
            </ul>
    """

    receipients = frappe.get_all(
        "URY Notification Recipient",
        fields=["receiver_by_role"],
        filters={"parent": pos_profile, "parenttype": "POS Profile"},
        order_by="idx",
    )
    if order_status == "Ready For Prepare":
        for receipient in receipients:
            users = get_users_with_role(receipient.receiver_by_role)
            for user in users:
                create_system_notification(message, user.name, subject, kot=id)


def create_system_notification(message, user, subject, *, kot=None, document_type=None, document_name=None):
    recent_duplicate = frappe.db.exists(
        "Notification Log",
        {
            "for_user": user,
            "subject": subject,
            "creation": [">", add_to_date(now_datetime(), minutes=-5)],
        },
    )
    if recent_duplicate:
        return

    communication = frappe.get_doc(
        {
            "doctype": "Notification Log",
            "email_content": message,
            "for_user": user,
            "subject": subject,
            "type": "Alert",
            "document_type": "URY KOT" if kot else document_type,
            "document_name": kot or document_name,
        }
    )

    communication.insert(ignore_permissions=True)
