import frappe
import os
import click
from frappe import _

from frappe.custom.doctype.custom_field.custom_field import create_custom_fields

def after_install():
    create_custom_fields(get_custom_fields())
    from ury.ury_pos.kds_device_fields import ensure_kds_device_custom_fields
    from ury.ury_pos.modifier_combo_fields import ensure_modifier_combo_custom_fields

    ensure_kds_device_custom_fields()
    ensure_modifier_combo_custom_fields()
    from ury.ury_pos.privileged_fields import ensure_privileged_action_custom_fields
    ensure_privileged_action_custom_fields()
    add_roles_to_administrator()
    hide_setup_sidebar_options()
    setup_pos_invoice_print_fields()

def setup_pos_invoice_print_fields():
    """Ensure mode of payment and discount fields are visible in POS Invoice standard print format."""
    fields_to_unhide = [
        ("POS Invoice", "additional_discount_percentage", "print_hide", "0", "Check"),
        ("POS Invoice", "additional_discount_percentage", "print_hide_if_no_value", "1", "Check"),
        ("POS Invoice", "discount_amount", "print_hide", "0", "Check"),
        ("POS Invoice", "discount_amount", "print_hide_if_no_value", "1", "Check"),
        ("POS Invoice", "payments", "print_hide", "0", "Check"),
        ("POS Invoice", "paid_amount", "print_hide", "0", "Check"),
        ("POS Invoice", "change_amount", "print_hide", "0", "Check"),
        ("POS Invoice", "change_amount", "print_hide_if_no_value", "1", "Check"),
        ("Sales Invoice Payment", "type", "print_hide", "1", "Check"),
    ]

    for dt, fn, prop, val, ptype in fields_to_unhide:
        frappe.make_property_setter(
            {
                "doctype": dt,
                "doctype_or_field": "DocField",
                "fieldname": fn,
                "property": prop,
                "value": val,
                "property_type": ptype,
            }
        )


def hide_setup_sidebar_options():
	"""Hide Access, Email, Data, and Integrations options from the Setup sidebar."""
	if not frappe.db.table_exists("Sidebar Item"):
		return

	items_to_hide = (
		# Access
		"Access",
		"Role",
		"Role Permissions",
		"User Permissions",
		"Authorization Rule",
		# Email
		"Email",
		"Email Account",
		"Email Template",
		"Email Digest",
		# Data
		"Data",
		"Data Import",
		"Rename Tool",
		"Bulk Transaction Log",
		"Transaction Deletion Record",
		# Integrations
		"Integrations",
		"Incoming Call Settings",
		"Voice Call Settings",
		"Call Log",
		"Telephony Call Type",
		"Communication Medium",
		"Code List",
		"Common Code",
	)
	frappe.db.sql(
		"""
		UPDATE `tabSidebar Item`
		SET hidden = 1
		WHERE parent = 'Setup' AND label IN %s
		""",
		(items_to_hide,),
	)
	frappe.clear_cache()

def add_roles_to_administrator():
    try:
        user = frappe.get_doc("User", "Administrator")
        user.add_roles("URY Cashier", "URY Manager", "URY Captain")
    except Exception as e:
        frappe.log_error(f"Failed to add URY roles to Administrator: {e}", "URY Setup Error")
        
def before_uninstall():
	delete_custom_fields(get_custom_fields())
 
def get_custom_fields():
	"""URY specific custom fields that need to be added to the masters in ERPNext"""
	return _merge_extra_custom_fields({
     	"POS Invoice": [
				{
					"fieldname": "mobile_number",
					"fieldtype": "Data",
					"fetch_from": "customer.mobile_number",
					"label": "Mobile Number",
					"length": 64,
					"insert_after": "customer_name",
					"translatable": 0,
				},
				{
					"fieldname": "order_info",
					"fieldtype": "Section Break",
					"label": "Order Info",
					"insert_after": "return_against",
				},
				{
					"fieldname": "order_type",
					"fieldtype": "Select",
					"default": "Dine In",
					"label": "Order Type",
					"length": 64,
					"options": "\nDine In\nTake Away\nDelivery\nPhone In\nRoom Service\nAggregators",
					"insert_after": "order_info",
					"translatable": 0
				},
				{
					"fieldname": "custom_serving_period",
					"fieldtype": "Data",
					"length": 64,
					"label": "Serving Period",
					"read_only": 1,
					"no_copy": 1,
					"insert_after": "order_type",
					"translatable": 0,
				},
				{
					"fieldname": "custom_transaction_local_time",
					"fieldtype": "Data",
					"length": 64,
					"label": "Transaction Local Time",
					"description": "Zero-padded HH:MM:SS in outlet timezone for time-of-day Pricing Rules.",
					"read_only": 1,
					"no_copy": 1,
					"insert_after": "custom_serving_period",
					"translatable": 0,
				},
				{
					"fieldname": "custom_transaction_weekday",
					"fieldtype": "Select",
					"length": 64,
					"label": "Transaction Weekday",
					"options": "\nMon\nTue\nWed\nThu\nFri\nSat\nSun",
					"read_only": 1,
					"no_copy": 1,
					"insert_after": "custom_transaction_local_time",
					"translatable": 0,
				},
				{
					"fieldname": "custom_tax_exempt",
					"fieldtype": "Check",
					"label": "Tax Exempt",
					"default": "0",
					"read_only": 1,
					"no_copy": 1,
					"insert_after": "custom_transaction_weekday",
				},
				{
					"fieldname": "waiter",
					"fieldtype": "Data",
					"label": "Waiter",
					"read_only": 0,
					"insert_after": "order_type",
					"translatable": 0
				},
				{
					"fieldname": "column_break_rwbwf",
					"fieldtype": "Column Break",
					"insert_after": "waiter"
				},
				{
					"fieldname": "no_of_pax",
					"fieldtype": "Int",
					"label": "Pax",
					"default": "1",
					"insert_after": "column_break_rwbwf",
					"read_only": 0,
					"translatable": 0
				},
				{
					"fieldname": "cashier",
					"fieldtype": "Data",
					"label": "Cashier",
					"insert_after": "no_of_pax",
					"read_only": 0,
					"translatable": 0
				},
				{
					"fieldname": "invoice_printed",
					"fieldtype": "Check",
					"label": "Invoice Printed",
					"insert_after": "cashier",
					"read_only": 1,
				},
				{
					"fieldname": "invoice_created",
					"fieldtype": "Check",
					"label": "Invoice Created",
					"insert_after": "invoice_printed",
					"read_only": 0,
					"hidden": 1,
				},
				{
					"fieldname": "restaurant_info",
					"fieldtype": "Section Break",
					"label": "Restaurant Info",
					"insert_after": "invoice_created",
				},
				{
					"fieldname": "restaurant",
					"fieldtype": "Link",
					"insert_after": "restaurant_info",
					"label": "Restaurant",
					"options": "URY Restaurant",
					"read_only": 0,
				},
				{
					"fieldname": "branch",
					"fieldtype": "Link",
					"insert_after": "restaurant",
					"label": "Branch",
					"options": "Branch",
					"read_only": 0,
				},
				{
					"fieldname": "restaurant_table",
					"fieldtype": "Link",
					"insert_after": "branch",
					"label": "Restaurant Table",
					"options": "URY Table",
					"read_only": 0,
				},
				{
					"fieldname": "custom_merged_tables",
					"fieldtype": "Small Text",
					"insert_after": "restaurant_table",
					"label": "Merged Tables",
					"read_only": 1,
				},
				{
					"fieldname": "custom_split_from",
					"fieldtype": "Link",
					"insert_after": "custom_merged_tables",
					"label": "Split From",
					"length": 64,
					"options": "POS Invoice",
					"read_only": 1,
				},
				{
					"fieldname": "custom_split_group",
					"fieldtype": "Data",
					"insert_after": "custom_split_from",
					"label": "Split Group",
					"length": 64,
					"read_only": 1,
				},
				{
					"fieldname": "column_break_gd1mq",
					"fieldtype": "Column Break",
					"insert_after": "restaurant_table",
				},
				{
					"fieldname": "arrived_time",
					"fieldtype": "Data",
					"length": 64,
					"insert_after": "column_break_gd1mq",
					"label": "Arrived Time"
				},
				{
					"fieldname": "total_spend_time",
					"fieldtype": "Data",
					"length": 64,
					"insert_after": "arrived_time",
					"label": "Total Spend Time"
				},
				{
					"fieldname": "self_ordering_info",
					"fieldtype": "Section Break",
					"label": "Self Ordering Info",
					"insert_after": "total_spend_time",
					"collapsible": 1,
				},
				{
					"fieldname": "custom_order_source",
					"fieldtype": "Select",
					"default": "POS",
					"options": "\nPOS\nCaptain\nQR Table\nQR Pickup\nKiosk\nTable Tablet",
					"label": "Order Source",
					"length": 64,
					"insert_after": "self_ordering_info",
					"read_only": 1,
					"translatable": 0,
				},
				{
					"fieldname": "column_break_selford",
					"fieldtype": "Column Break",
					"insert_after": "custom_order_source",
				},
				{
					"fieldname": "custom_ordering_device",
					"fieldtype": "Link",
					"options": "URY Ordering Device",
					"label": "Ordering Device",
					"length": 64,
					"insert_after": "column_break_selford",
					"read_only": 1,
				},
				{
					"fieldname": "custom_ordering_session",
					"fieldtype": "Link",
					"options": "URY Ordering Session",
					"label": "Ordering Session",
					"length": 64,
					"insert_after": "custom_ordering_device",
					"read_only": 1,
				},
				{
					"fieldname": "custom_offline_fee_family",
					"set_only_once": 1,
					"length": 0,
					"fieldtype": "Small Text",
					"label": "Offline Service Fee Family",
					"insert_after": "custom_offline_conflict",
					"read_only": 1,
					"hidden": 1,
					"no_copy": 1,
					"print_hide": 1,
				},
				{
					"fieldname": "custom_offline_conflict",
					"fieldtype": "Check",
					"label": "Offline Collision Reconciled",
					"default": "0",
					"insert_after": "ury_offline_captured_at",
					"read_only": 1,
					"no_copy": 1,
				},
				{
					"fieldname": "custom_reopened_from",
					"fieldtype": "Link",
					"options": "POS Invoice",
					"length": 64,
					"label": "Reopened From",
					"description": "Original closed check that was reversed and reopened or adjusted into this check.",
					"insert_after": "return_against",
					"read_only": 1,
					"no_copy": 1,
					"print_hide": 1,
				},
				{
					"fieldname": "custom_return_approver",
					"fieldtype": "Link",
					"options": "User",
					"length": 80,
					"label": "Return / Reopen Approver",
					"description": "Manager who authorised this return, refund, or reopen.",
					"insert_after": "custom_reopened_from",
					"read_only": 1,
					"no_copy": 1,
					"print_hide": 1,
				},
				{
					"fieldname": "custom_waste_stock_entry",
					"fieldtype": "Link",
					"options": "Stock Entry",
					"length": 64,
					"label": "Waste Stock Entry",
					"description": "Stock Entry (Material Issue / Wastage) posted for wasted sent items.",
					"insert_after": "custom_return_approver",
					"read_only": 1,
					"no_copy": 1,
					"print_hide": 1,
				},
				{
					"fieldname": "custom_room_charge_stay",
					"fieldtype": "Data",
					"label": "Room Charge Stay",
					"length": 64,
					"description": "Verified stay identifier bound to a room-charge settlement.",
					"insert_after": "custom_comments",
					"read_only": 1,
					"no_copy": 1,
					"print_hide": 1,
					"translatable": 0,
				},
				{
					"fieldname": "custom_override_approver",
					"fieldtype": "Link",
					"options": "User",
					"label": "Override Approver",
					"description": "Manager who authorised an over-limit, No Post, or offline floor override on this check.",
					"insert_after": "custom_room_charge_stay",
					"read_only": 1,
					"no_copy": 1,
					"print_hide": 1,
				},
				{
					"fieldname": "custom_override_reason",
					"fieldtype": "Data",
					"length": 140,
					"label": "Override Reason",
					"description": "Recorded reason for the manager override on this check.",
					"insert_after": "custom_override_approver",
					"read_only": 1,
					"no_copy": 1,
					"print_hide": 1,
					"translatable": 0,
				},
				{
					"fieldname": "ury_discount_meta",
					"fieldtype": "Small Text",
					"label": "POS Discount Metadata",
					"description": "Server-only discount reason and approval metadata when siteops discount custom fields are absent.",
					"insert_after": "custom_ordering_session",
					"read_only": 1,
					"hidden": 1,
					"no_copy": 1,
					"print_hide": 1,
				}
				],

		"Sales Invoice": [
					{
					"fieldname": "mobile_number",
					"fieldtype": "Data",
					"length": 64,
					"fetch_from": "customer.mobile_number",
					"label": "Mobile Number",
					"insert_after": "customer_name",
					"translatable": 0,
				},
				{
					"fieldname": "order_info",
					"fieldtype": "Section Break",
					"label": "Order Info",
					"insert_after": "return_against",
				},
				{
					"fieldname": "order_type",
					"fieldtype": "Select",
					"default": "Dine In",
					"options": "URY Restaurant",
					"fetch_from": "customer.mobile_number",
					"label": "Order Type",
					"options": "\nDine In\nTake Away\nDelivery\nPhone In\nRoom Service\nAggregators",
					"insert_after": "order_info",
					"translatable": 0
				},
				{
					"fieldname": "custom_serving_period",
					"fieldtype": "Data",
					"length": 64,
					"label": "Serving Period",
					"read_only": 1,
					"no_copy": 1,
					"insert_after": "order_type",
					"translatable": 0,
				},
				{
					"fieldname": "custom_transaction_local_time",
					"fieldtype": "Data",
					"length": 64,
					"label": "Transaction Local Time",
					"read_only": 1,
					"no_copy": 1,
					"insert_after": "custom_serving_period",
					"translatable": 0,
				},
				{
					"fieldname": "custom_transaction_weekday",
					"fieldtype": "Select",
					"length": 64,
					"label": "Transaction Weekday",
					"options": "\nMon\nTue\nWed\nThu\nFri\nSat\nSun",
					"read_only": 1,
					"no_copy": 1,
					"insert_after": "custom_transaction_local_time",
					"translatable": 0,
				},
				{
					"fieldname": "waiter",
					"fieldtype": "Data",
					"label": "Waiter",
					"read_only": 0,
					"insert_after": "order_type",
					"translatable": 0
				},
				{
					"fieldname": "column_break_rwbwf",
					"fieldtype": "Column Break",
					"insert_after": "waiter"
				},
				{
					"fieldname": "no_of_pax",
					"fieldtype": "Int",
					"label": "Pax",
					"insert_after": "column_break_rwbwf",
					"read_only": 0,
					"translatable": 0
				},
				{
					"fieldname": "cashier",
					"fieldtype": "Data",
					"label": "Cashier",
					"insert_after": "no_of_pax",
					"read_only": 0,
					"translatable": 0
				},
				{
					"fieldname": "restaurant_info",
					"fieldtype": "Section Break",
					"label": "Restaurant Info",
					"insert_after": "invoice_created",
				},
				{
					"fieldname": "restaurant",
					"fieldtype": "Link",
					"insert_after": "restaurant_info",
					"label": "Restaurant",
					"options": "URY Restaurant",
					"read_only": 0,
				},
				{
					"fieldname": "branch",
					"fieldtype": "Link",
					"insert_after": "restaurant",
					"label": "Branch",
					"options": "Branch",
					"read_only": 0,
				},
				{
					"fieldname": "restaurant_table",
					"fieldtype": "Link",
					"insert_after": "branch",
					"label": "Restaurant Table",
					"options": "URY Table",
					"read_only": 0,
				},
				{
					"fieldname": "column_break_gd1mq",
					"fieldtype": "Column Break",
					"insert_after": "restaurant_table",
				},
				{
					"fieldname": "arrived_time",
					"fieldtype": "Time",
					"insert_after": "column_break_gd1mq",
					"label": "Arrived Time"
				},
				{
					"fieldname": "total_spend_time",
					"fieldtype": "Time",
					"insert_after": "arrived_time",
					"label": "Total Spend Time"
				}
				],

		"POS Profile": [
			{
				"fieldname": "restaurant_info",
				"fieldtype": "Section Break",
				"label": "Restaurant Info",
				"insert_after": "company_address",
			},
			{
				"fieldname": "ury_enable_hold_fire",
				"fieldtype": "Check",
				"label": "Enable Hold and Fire",
				"default": "0",
				"insert_after": "restaurant_info",
			},
			{
				"fieldname": "default_fire_delay_minutes",
				"fieldtype": "Int",
				"label": "Default Fire Delay (Minutes)",
				"default": "10",
				"insert_after": "ury_enable_hold_fire",
				"depends_on": "ury_enable_hold_fire",
			},
			{
				"fieldname": "auto_fire_next_course_on_bump",
				"fieldtype": "Check",
				"label": "Advance Course on Kitchen Bump",
				"default": "0",
				"insert_after": "default_fire_delay_minutes",
				"depends_on": "ury_enable_hold_fire",
			},
			{
				"fieldname": "require_course_fire_confirmation",
				"fieldtype": "Check",
				"label": "Require Expo Confirmation",
				"default": "0",
				"insert_after": "auto_fire_next_course_on_bump",
				"depends_on": "auto_fire_next_course_on_bump",
			},
			{
				"fieldname": "restaurant",
				"fieldtype": "Link",
				"insert_after": "restaurant_info",
				"label": "Restaurant",
				"options": "URY Restaurant",
			},
			{
				"fieldname": "column_break_c10ag",
				"fieldtype": "Column Break",
				"insert_after": "restaurant",
			},
			{
				"fetch_from": "restaurant.branch" ,
				"fieldname": "branch",
				"fieldtype": "Link",
				"insert_after": "column_break_c10ag",
				"label": "Branch",
				"options": "Branch"
			},
			{
				"fieldname": "printer_info",
				"fieldtype": "Section Break",
				"label": "Printer Info",
				"insert_after": "branch",
			},
			{
				"depends_on": "eval:doc.qz_print != 1" , 
				"fieldname": "printer_settings",
				"fieldtype": "Table",
				"insert_after": "printer_info",
				"label": "Printer Settings",
				"options": "URY Printer Settings"
			},
			{
				"fieldname": "qz_print",
				"fieldtype": "Check",
				"label": "QZ Print",
				"insert_after": "printer_settings"
			},
			{
				"depends_on": "qz_print",
				"fieldname": "qz_host",
				"fieldtype": "Data",
				"insert_after": "qz_print",
				"label": "QZ Host",
				"translatable": 0,
			},
			{
				"depends_on": "qz_print",
				"fieldname": "custom_qz_receipt_queue",
				"fieldtype": "Data",
				"label": "QZ Receipt Queue",
				"description": "Installed OS printer name. Leave blank to use the workstation default.",
				"insert_after": "qz_host",
			},
			{
				"fieldname": "custom_enable_payment_without_printing",
				"fieldtype": "Check",
				"label": "Enable Payment Without Printing",
				"description": "Allow payment without requiring prior invoice printing in POS",
				"insert_after": "show_image",
				"default": 0,
			},
			{
				"fieldname": "custom_disable_print_status_tracking",
				"fieldtype": "Check",
				"insert_after": "qz_host",
				"label": "Disable Print & Printer Status Tracking",
				"description": "When enabled, hides the printer status indicator in POS.",
			},
			{
				"fieldname": "ury_kds_display_window_hours",
				"fieldtype": "Int",
				"label": "Kitchen Display Window (Hours)",
				"default": "3",
				"non_negative": 1,
				"description": "Kitchen and bar screens show tickets created within this many hours (1-24). Empty or 0 uses 3.",
				"insert_after": "custom_kot_warning_time",
			},
			{
				"fieldname": "custom_override_max_attempts",
				"fieldtype": "Int",
				"label": "Approval PIN Max Attempts",
				"default": "5",
				"non_negative": 1,
				"description": "Wrong approval PIN attempts before lockout (default 5).",
				"insert_after": "custom_floor_device_epoch",
			},
			{
				"fieldname": "custom_override_lock_minutes",
				"fieldtype": "Int",
				"label": "Approval PIN Lockout (Minutes)",
				"default": "15",
				"non_negative": 1,
				"description": "Minutes an approver PIN stays locked after too many wrong attempts (default 15).",
				"insert_after": "custom_override_max_attempts",
			},
			{
				"fieldname": "custom_unreferenced_return_roles",
				"fieldtype": "Small Text",
				"label": "Unreferenced Return Roles",
				"default": "",
				"description": "Comma- or newline-separated Role names permitted to approve unreferenced (no-receipt) returns on this till. Leave blank to disable unreferenced returns (default deny).",
				"insert_after": "custom_override_lock_minutes",
				"translatable": 0,
			},
			{
				"fieldname": "custom_efris_print_wait_seconds",
				"fieldtype": "Int",
				"label": "Fiscal Receipt Wait Timeout (Seconds)",
				"default": "5",
				"non_negative": 1,
				"description": "Seconds the till waits for the EFRIS FDN before printing a pending receipt and queueing an automatic COPY reprint (default 5; 0 prints immediately; max 15).",
				"insert_after": "custom_disable_print_status_tracking",
			},
			{
				"fieldname": "custom_allow_fx_rate_override",
				"fieldtype": "Check",
				"label": "Allow Manager FX Rate Override",
				"default": "0",
				"insert_after": "custom_override_lock_minutes",
			},
			{
				"fieldname": "custom_max_fx_variance_pct",
				"fieldtype": "Percent",
				"label": "Max FX Override Variance (%)",
				"default": "0",
				"insert_after": "custom_allow_fx_rate_override",
			},
			{
				"fieldname": "custom_fx_clearing_loss_account",
				"fieldtype": "Link",
				"label": "FX Clearing Gain/Loss Account",
				"options": "Account",
				"insert_after": "custom_max_fx_variance_pct",
			},
			{
				"fieldname": "custom_offline_peer_relay_url",
				"fieldtype": "Data",
				"label": "Offline Peer Relay URL",
				"insert_after": "ury_offline_capture",
				"translatable": 0,
			},
			{
				"fieldname": "custom_offline_collision_policy",
				"fieldtype": "Select",
				"label": "Offline Table Collision Policy",
				"options": "Auto Split Check\nMerge Rounds",
				"default": "Auto Split Check",
				"insert_after": "custom_offline_peer_relay_url",
			},
			{
				"fieldname": "custom_offline_tender_limit",
				"fieldtype": "Currency",
				"label": "Offline Tender Limit",
				"default": "0",
				"non_negative": 1,
				"description": "Maximum total amount accepted offline on this till without online manager PIN approval (0 means no floor cap).",
				"insert_after": "ury_offline_capture",
			},
			{
				"fieldname": "custom_order_type_tax_categories",
				"fieldtype": "Table",
				"label": "Order Type Tax Categories",
				"options": "POS Order Type Tax Category",
				"description": "Map each order type (Dine In, Take Away, Delivery, Phone In, Aggregators) to a Tax Category so Tax Rules resolve the right tax template automatically.",
				"insert_after": "tax_category",
			},
		],
  
		"POS Opening Entry": [
			{
				"fieldname": "restaurant_info",
				"fieldtype": "Section Break",
				"label": "Restaurant Info",
				"insert_after": "user",
			},
			{
				"fieldname": "restaurant",
				"fieldtype": "Link",
				"insert_after": "restaurant_info",
				"label": "Restaurant",
				"options": "URY Restaurant",
				"reqd": 1
			},
			{
				"fieldname": "column_break_e3dky",
				"fieldtype": "Column Break",
				"insert_after": "restaurant",
			},
			{
				"fieldname": "branch",
				"fieldtype": "Link",
				"insert_after": "column_break_e3dky",
				"label": "Branch",
				"options": "Branch",
				"reqd": 1
			}
		],

		"POS Closing Entry": [
			{
				# Mirrors "POS Opening Entry-branch": stock_count_gate.py's
				# validate_pos_closing_entry() needs doc.branch to resolve the
				# per-branch "Stock Count Gate" Alert Rule. Standard POS Closing
				# Entry has no branch field, which used to raise an
				# AttributeError on any bench where this field was never
				# created (see v3_19.add_pos_closing_entry_branch_field patch).
				"fieldname": "branch",
				"fieldtype": "Link",
				"insert_after": "pos_opening_entry",
				"label": "Branch",
				"options": "Branch",
				"fetch_from": "pos_profile.branch",
				"fetch_if_empty": 1,
				"read_only": 1,
			},
			{
				"fieldname": "custom_fx_vault_journal_entry",
				"fieldtype": "Link",
				"insert_after": "branch",
				"label": "FX Vault Sweep Journal Entry",
				"options": "Journal Entry",
				"read_only": 1,
				"no_copy": 1,
				"allow_on_submit": 1,
			},
		],

		"POS Closing Entry Detail": [
			{
				"fieldname": "custom_tender_currency",
				"fieldtype": "Link",
				"label": "Tender Currency",
				"options": "Currency",
				"insert_after": "mode_of_payment",
				"read_only": 1,
			},
			{
				"fieldname": "custom_expected_foreign_amount",
				"fieldtype": "Float",
				"label": "Expected (Foreign)",
				"precision": "4",
				"insert_after": "custom_tender_currency",
				"read_only": 1,
			},
			{
				"fieldname": "custom_closing_foreign_amount",
				"fieldtype": "Float",
				"label": "Closing (Foreign)",
				"precision": "4",
				"insert_after": "custom_expected_foreign_amount",
			},
			{
				"fieldname": "custom_foreign_difference",
				"fieldtype": "Float",
				"label": "Difference (Foreign)",
				"precision": "4",
				"insert_after": "custom_closing_foreign_amount",
				"read_only": 1,
			},
		],

		"Mode of Payment": [
			{
				"fieldname": "custom_allow_offline",
				"fieldtype": "Check",
				"label": "Allow Offline Capture",
				"default": "0",
				"description": "Permit this payment method during offline till capture (Room Charge and Phone push are never permitted offline).",
				"insert_after": "enabled",
			},
			{
				"fieldname": "custom_offline_requires_reference",
				"fieldtype": "Check",
				"label": "Require Reference Offline",
				"default": "0",
				"description": "Require the cashier to type a payment reference (e.g. transaction code) when settling offline with this payment method.",
				"insert_after": "custom_allow_offline",
			},
			{
				"fieldname": "custom_reference_mode",
				"fieldtype": "Select",
				"label": "Payment Reference Mode",
				"options": "\nHidden\nOptional\nRequired",
				"default": "Hidden",
				"insert_after": "type",
			},
			{
				"fieldname": "custom_reference_label",
				"fieldtype": "Data",
				"label": "Payment Reference Label",
				"insert_after": "custom_reference_mode",
				"translatable": 0,
			},
			{
				"fieldname": "custom_reference_placeholder",
				"fieldtype": "Data",
				"label": "Payment Reference Placeholder",
				"insert_after": "custom_reference_label",
				"translatable": 0,
			},
			{
				"fieldname": "custom_reference_pattern",
				"fieldtype": "Data",
				"label": "Payment Reference Pattern (Regex)",
				"insert_after": "custom_reference_placeholder",
				"translatable": 0,
			},
			{
				"fieldname": "custom_reference_date_required",
				"fieldtype": "Check",
				"label": "Reference Date Required",
				"default": "0",
				"insert_after": "custom_reference_pattern",
			},
			{
				"fieldname": "custom_tender_currency",
				"fieldtype": "Link",
				"label": "Tender Currency",
				"options": "Currency",
				"insert_after": "custom_reference_date_required",
			},
			{
				"fieldname": "custom_fx_rate_type",
				"fieldtype": "Select",
				"label": "FX Rate Type",
				"options": "Buying\nMid/Selling",
				"default": "Buying",
				"insert_after": "custom_tender_currency",
			},
		],

		"Mode of Payment Account": [
			{
				"fieldname": "custom_fx_vault_account",
				"fieldtype": "Link",
				"label": "FX Vault Account",
				"options": "Account",
				"insert_after": "default_account",
				"in_list_view": 1,
			},
		],

		"Price List": [
			{
				"fieldname": "restaurant_menu",
				"fieldtype": "Link",
				"options": "URY Menu",
				"label": "Restaurant Menu",
				"insert_after": "currency",
			}
		],
  
		"Branch": [
			{
				"fieldname": "user",
				"fieldtype": "Table",
				"options": "URY User",
				"label": "User",
				"insert_after": "branch",
				"reqd": 1
			}
		],

		"Customer": [
			{
				"fieldname": "mobile_number",
				"fieldtype": "Data",
				"label": "Mobile Number",
				"insert_after": "customer_name",
				"translatable": 0,
				"reqd": 0
			},
		],

		"POS Invoice Item": [
			{
				"fieldname": "comment",
				"fieldtype": "Data",
				"label": "Comment",
				"insert_after": "description",
				"translatable": 0
			},
			{
				"fieldname": "ury_held",
				"fieldtype": "Check",
				"label": "Held",
				"default": "0",
				"read_only": 1,
				"no_copy": 1,
				"insert_after": "comment",
			},
			{
				"fieldname": "fire_at",
				"fieldtype": "Datetime",
				"label": "Fire At",
				"read_only": 1,
				"no_copy": 1,
				"search_index": 1,
				"insert_after": "ury_held",
			},
			{
				"fieldname": "fire_confirmation_pending",
				"fieldtype": "Check",
				"label": "Awaiting Expo Confirmation",
				"read_only": 1,
				"no_copy": 1,
				"insert_after": "fire_at",
			},
			{
				"fieldname": "custom_tax_exempt",
				"fieldtype": "Check",
				"label": "Tax Exempt",
				"default": "0",
				"read_only": 1,
				"no_copy": 1,
				"insert_after": "ury_held",
			}
		],

		"Network Printer Settings": [
			{
				"fieldname": "custom_printer_queue_name",
				"fieldtype": "Data",
				"insert_after": "printer_name",
				"label": "Printer Queue Name",
				"description": "CUPS queue name for this printer. Used by URY Print Job and printer health matching.",
				"translatable": 0,
			}
		],

		"URY KOT": [
			{
				"fieldname": "custom_merged_tables",
				"fieldtype": "Data",
				"insert_after": "restaurant_table",
				"label": "Merged Tables",
				"read_only": 1,
			},
			{
				"fieldname": "custom_void_reason_code",
				"fieldtype": "Data",
				"label": "Void Reason Code",
				"description": "POS Reason code linked when this kitchen ticket was cancelled or partially cancelled.",
				"insert_after": "comments",
				"read_only": 1,
				"no_copy": 1,
				"translatable": 0,
			},
			{
				"fieldname": "custom_waste_stock_entry",
				"fieldtype": "Link",
				"options": "Stock Entry",
				"label": "Waste Stock Entry",
				"description": "Material Issue / Wastage Stock Entry linked to this cancel ticket.",
				"insert_after": "custom_void_reason_code",
				"read_only": 1,
				"no_copy": 1,
			},
		],
		"Stock Entry": [
			{
				"fieldname": "branch",
				"fieldtype": "Link",
				"label": "Branch",
				"options": "Branch",
				"insert_after": "company",
			},
			{
				"fieldname": "custom_ury_posting_intent",
				"fieldtype": "Data",
				"label": "URY Posting Intent",
				"insert_after": "remarks",
				"read_only": 1,
				"search_index": 1,
				"translatable": 0,
			},
			{
				"fieldname": "custom_ury_batch_request",
				"fieldtype": "Data",
				"label": "URY Batch Request",
				"description": "Idempotency key for a Start Batch/Receive Batch request posted by ury_batch_manufacture_service.py. Indexed for exact-match FOR UPDATE dedupe lookups, same pattern as custom_ury_posting_intent.",
				"insert_after": "custom_ury_posting_intent",
				"read_only": 1,
				"search_index": 1,
				"translatable": 0,
			},
		],

		"Production Plan": [
			# Main tab -- compact 2-column URY identity section after company.
			# Do NOT put a Tab Break here: that would pull po_items / mr_items
			# onto the URY tab. The URY tab is appended after amended_from.
			{
				"fieldname": "custom_ury_section",
				"fieldtype": "Section Break",
				"label": "URY",
				"insert_after": "company",
				"collapsible": 1,
			},
			{
				"fieldname": "custom_ury_sales_plan",
				"fieldtype": "Link",
				"options": "URY Sales Plan",
				"label": "URY Sales Plan",
				"description": "Reverse link to the URY Sales Plan this Production Plan was created from. Source of truth for open-or-create.",
				"insert_after": "custom_ury_section",
				"read_only": 1,
				"allow_on_submit": 1,
				"search_index": 1,
			},
			{
				"fieldname": "custom_ury_department",
				"fieldtype": "Link",
				"options": "URY Production Department",
				"label": "URY Production Department",
				"description": "The plan's one department (Wave 0 / one-Production-Plan-per-department).",
				"insert_after": "custom_ury_sales_plan",
				"read_only": 1,
			},
			{
				"fieldname": "custom_ury_column_break",
				"fieldtype": "Column Break",
				"insert_after": "custom_ury_department",
			},
			{
				"fieldname": "custom_ury_department_warehouse",
				"fieldtype": "Link",
				"options": "Warehouse",
				"label": "URY Department Warehouse",
				"description": "The plan's one Department Warehouse. Source and target for the Store-to-Department transfer, and the fg_warehouse for this plan's Work Orders (D13).",
				"insert_after": "custom_ury_column_break",
				"read_only": 1,
			},
			{
				"fieldname": "custom_ury_production_state",
				"fieldtype": "Select",
				"options": "\nAwaiting Materials\nReady for Production\nProcessing\nProduction Completed\nProduction Failed",
				"label": "URY Production State",
				"description": "How far this department's execution has got. Distinct from whether the plan is still current against its Sales Plan snapshot (D12).",
				"insert_after": "custom_ury_department_warehouse",
				"read_only": 1,
			},
			{
				"fieldname": "custom_ury_production_started_at",
				"fieldtype": "Datetime",
				"label": "URY Production Started At",
				"description": "When the current or most recent Prepare Production attempt started.",
				"insert_after": "custom_ury_production_state",
				"read_only": 1,
			},
			# URY tab -- after the last ERPNext field so assembly / MR tables stay
			# on the main tab. Sections + columns instead of a single stack.
			{
				"fieldname": "custom_ury_tab",
				"fieldtype": "Tab Break",
				"label": "URY",
				"insert_after": "amended_from",
			},
			{
				"fieldname": "custom_ury_snapshot_section",
				"fieldtype": "Section Break",
				"label": "Sales Plan Snapshot",
				"insert_after": "custom_ury_tab",
			},
			{
				"fieldname": "custom_ury_snapshot_hash",
				"fieldtype": "Data",
				"label": "Sales Plan Snapshot Hash",
				"description": "Approval snapshot hash of the Sales Plan at creation; a mismatch means the Sales Plan changed since.",
				"insert_after": "custom_ury_snapshot_section",
				"read_only": 1,
				"allow_on_submit": 1,
			},
			{
				"fieldname": "custom_ury_result_section",
				"fieldtype": "Section Break",
				"label": "Prepare Result",
				"insert_after": "custom_ury_snapshot_hash",
			},
			{
				"fieldname": "custom_ury_production_result",
				"fieldtype": "Long Text",
				"label": "URY Production Result",
				"description": "JSON: blockers, generated documents, and timings from the most recent Prepare Production attempt.",
				"insert_after": "custom_ury_result_section",
				"read_only": 1,
			},
			{
				"fieldname": "custom_ury_execution_section",
				"fieldtype": "Section Break",
				"label": "Job Execution",
				"insert_after": "custom_ury_production_result",
			},
			{
				"fieldname": "custom_ury_execution_job_id",
				"fieldtype": "Data",
				"label": "URY Execution Job ID",
				"description": "The background (RQ) job handle for the current or most recent execution attempt (D17).",
				"insert_after": "custom_ury_execution_section",
				"read_only": 1,
			},
			{
				"fieldname": "custom_ury_execution_attempt",
				"fieldtype": "Int",
				"label": "URY Execution Attempt",
				"description": "Incremented per execution attempt; written onto the documents that attempt generates (D17).",
				"insert_after": "custom_ury_execution_job_id",
				"read_only": 1,
			},
			{
				"fieldname": "custom_ury_execution_column",
				"fieldtype": "Column Break",
				"insert_after": "custom_ury_execution_attempt",
			},
			{
				"fieldname": "custom_ury_execution_heartbeat",
				"fieldtype": "Datetime",
				"label": "URY Execution Heartbeat",
				"description": "Updated by the running job as it progresses. Used with production_job_stale_minutes to decide whether an attempt is recoverable (D17).",
				"insert_after": "custom_ury_execution_column",
				"read_only": 1,
			},
			{
				"fieldname": "custom_ury_execution_step",
				"fieldtype": "Data",
				"label": "URY Execution Step",
				"description": "The current step of the running or most recent execution attempt, for the UI and for diagnosis (D17).",
				"insert_after": "custom_ury_execution_heartbeat",
				"read_only": 1,
			},
		],

		"Production Plan Item": [
			{
				"fieldname": "custom_ury_no_work_order",
				"fieldtype": "Check",
				"label": "URY No Work Order",
				"description": (
					"Advisory marker for a MADE_TO_ORDER row's own target: this row exists so "
					"ERPNext's mandatory po_items constraint is satisfied, but must never get a "
					"Work Order -- an MTO item is produced only from the actual order, never in "
					"advance. The executor already skips it; ury_work_order_hooks is the actual "
					"server-side guard, refusing any Work Order linked to a Production Plan Item "
					"row with this flag set, regardless of who tries to create one."
				),
				"insert_after": "warehouse",
				"read_only": 1,
			},
		],

		"Sales Invoice Payment": [
			{
				"fieldname": "custom_tender_received",
				"fieldtype": "Check",
				"label": "Tender Received",
				"description": "Set only by confirmed server payment flows when money was genuinely received on an open check.",
				"default": "0",
				"no_copy": 1,
				"read_only": 1,
				"print_hide": 1,
				"insert_after": "reference_no",
			},
			{
				"fieldname": "custom_tender_currency",
				"fieldtype": "Link",
				"label": "Tender Currency",
				"options": "Currency",
				"insert_after": "amount",
				"read_only": 1,
				"no_copy": 1,
			},
			{
				"fieldname": "custom_tender_amount",
				"fieldtype": "Float",
				"label": "Tender Amount (Foreign)",
				"precision": "4",
				"insert_after": "custom_tender_currency",
				"no_copy": 1,
			},
			{
				"fieldname": "custom_exchange_rate",
				"fieldtype": "Float",
				"label": "Tender Exchange Rate",
				"precision": "9",
				"insert_after": "custom_tender_amount",
				"read_only": 1,
				"no_copy": 1,
			},
			{
				"fieldname": "custom_exchange_rate_date",
				"fieldtype": "Date",
				"label": "Tender Exchange Rate Date",
				"insert_after": "custom_exchange_rate",
				"read_only": 1,
				"no_copy": 1,
			},
		],

		"URY Sales Plan": [
			{
				"fieldname": "custom_ury_production_plan",
				"fieldtype": "Link",
				"options": "Production Plan",
				"label": "Production Plan",
				"description": "Deprecated (D11): a Sales Plan now creates one Production Plan per department, so this single-value link can no longer be the source of truth. Hidden; kept for compatibility rather than deleted. Was populated by ury.ury.api.ury_sales_plan_auto_production_plan.",
				"insert_after": "status",
				"read_only": 1,
				"no_copy": 1,
				"hidden": 1,
			},
		],
    })


def _merge_extra_custom_fields(base_fields):
    from ury.ury_pos.timeclock_tips_fields import get_timeclock_tips_custom_fields

    for dt, extras in get_timeclock_tips_custom_fields().items():
        existing = base_fields.setdefault(dt, [])
        existing_names = {f["fieldname"] for f in existing}
        for field in extras:
            if field["fieldname"] not in existing_names:
                existing.append(field)
    return base_fields
 
def delete_custom_fields(custom_fields):
    for doctype, fields in custom_fields.items():
        frappe.db.delete(
			"Custom Field",
			{
				"fieldname": ("in", [field["fieldname"] for field in fields]),
				"dt": doctype,
			},
		)
        
        frappe.clear_cache(doctype=doctype)
 
 
    
