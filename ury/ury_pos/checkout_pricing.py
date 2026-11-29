"""POS checkout policy for an item without a valid selling price."""

import frappe
from frappe import _
from frappe.utils import cint

from ury.brand import coded_message


def allows_zero_price(value):
    return isinstance(value, (int, float, str, bool)) and cint(value) == 1


def missing_item_price_rate(item_code, price_list, posting_date):
    try:
        allow_zero = frappe.db.get_value("Item", item_code, "custom_allow_zero_price")
    except KeyError:
        allow_zero = 0
    if allows_zero_price(allow_zero):
        return 0.0
    frappe.throw(
        coded_message(
            "PRICE-NOT-VALID",
            _("No released item price valid on {2} found for Item: {0} in Price List: {1}. Please check the price list settings.").format(
                item_code, price_list, posting_date
            ),
        ),
        frappe.ValidationError,
    )
