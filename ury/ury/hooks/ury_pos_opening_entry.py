import frappe
from frappe.utils import today
from frappe.utils import  get_datetime,today,now


def reset_item_availability_on_open(doc, method=None):
    from ury.ury.api.ury_availability import reset_branch_availability

    reset_branch_availability(doc.get("branch"), doc.get("posting_date"), opening=doc.name)

def validate(doc,method):
    set_cashier_room(doc,method)
    
def before_save(doc, method):
    main_pos_open_check(doc, method)
    set_current_time(doc,method)
    
    
def set_cashier_room(doc,method):
    room =  frappe.db.sql("""
                SELECT room , parent
                FROM `tabURY User`
                WHERE parent=%s AND user=%s         
            """,(doc.branch,doc.user),as_dict=True)
    
    if room:
        doc.custom_room = room[0]['room']
        multiple_cashier = frappe.db.get_value("POS Profile",doc.pos_profile,"custom_enable_multiple_cashier")
        if multiple_cashier:
            doc.custom_rooms = []
            for room in room:
                doc.append('custom_rooms', {
                    'room': room['room']
                })

def set_current_time(doc,method):
    multiple_cashier = frappe.db.get_value("POS Profile",doc.pos_profile,"custom_enable_multiple_cashier")
    if multiple_cashier:
        date_time = now()
        doc.period_start_date = date_time
    else:
        pass

def main_pos_open_check(doc,method):
    owner = None
    multiple_cashier = frappe.db.get_value("POS Profile",doc.pos_profile,"custom_enable_multiple_cashier")
    if multiple_cashier:
        get_cashier = frappe.get_doc("POS Profile", doc.pos_profile)
        for user_details in get_cashier.applicable_for_users:
            if user_details.custom_main_cashier:
                owner = user_details.user

        if frappe.session.user != owner:
            from ury.ury_pos.outlet_context import main_cashier_shift_open

            flag = 0 if main_cashier_shift_open(doc.branch, owner) else 1
            if flag == 1:
                frappe.throw(("Main Cashier POS must be open"), title=("Main Cashier POS Required"))
                
            return flag
    else:
        pass
