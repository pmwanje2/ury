"""Add another round to each half of a taxed split, then settle their combined balance."""
import json
import unittest
from unittest.mock import Mock, patch

import frappe

from ury.ury.doctype.ury_order import test_pos_pr9_r18 as r18, ury_order as order


class TestSplitCheckUpdates(unittest.TestCase):
    def test_add_to_both_siblings_then_merge(self):
        fx = r18.TestIssuedOwnership()
        fx.setUp()
        self.addCleanup(fx.doCleanups)
        root, _ = fx.fx.prepare("USD", 2)
        root.append("taxes", dict(name="floor-vat", account_head="VAT", charge_type="On Net Total", rate=18))
        root.taxes[-1].db_insert()
        root = fx.configure(root, 2, [dict(item_code="Fish"), dict(item_code="Bread", custom_seat_no=2)])
        root.db_set("custom_seat_names", '{"2":"Grace"}')
        child = frappe.get_doc(dict(doctype="POS Invoice", name="floor-child", disable_rounded_total=1,
                                    ignore_pricing_rule=1))
        for check in (root, child):
            check.set_missing_values = check.run_method = Mock()
            check.set_paid_amount = check.set_outstanding_amount = Mock()
        root.save = lambda: fx.fx.persist(root)
        child.insert = lambda: fx.fx.checks.reload(child)
        with patch.object(order, "_load_check_for_split", return_value=root), patch.object(
            order, "_authorize_check_split", return_value=root.company
        ), patch.object(frappe, "new_doc", return_value=child):
            order.split_bill(root.name, [{"name": root.items[1].name, "qty": 1}])
        self.assertEqual(child.custom_guest_label, "Grace")

        dayparts = Mock()
        dayparts.stamp_invoice_outlet_time.return_value = {"local_dt": None}
        dayparts.resolve_menu_and_price_list.return_value = {"menu": "Menu"}
        native_get_doc = frappe.get_doc
        def get_doc(doctype, *args, **kwargs):
            if doctype == "Customer":
                return frappe._dict(customer_name="Walk-in", mobile_number="")
            return native_get_doc(doctype, *args, **kwargs)

        for check in (child.reload(), root.reload()):
            self.assertTrue(check.custom_split_balance)
            check.set_paid_amount = check.set_outstanding_amount = Mock()

            def save(**kwargs):
                check.calculate_taxes_and_totals()
                fx.fx.persist(check)
            check.save = save
            check.set_missing_item_details = Mock()
            check.restaurant_table = None
            check.customer = "Walk-in"

            def price(items, *args, **kwargs):
                return [dict(item_code=row["item"], item_name=row["item"], qty=row["qty"],
                             rate=15 if row["item"] == "Tea" else 100, conversion_factor=1,
                             reservation_line_key=row.get("reservation_line_key")) for row in items]
            original = check.items[0]
            with patch.multiple(order, get_order_invoice=Mock(return_value=check),
                                price_items_for_invoice=price, _require_open_cashier_session=Mock(),
                                _validate_sync_items_against_menu=Mock(), kot_execute=Mock(),
                                _dayparts_mod=Mock(return_value=dayparts), _tax_mod=Mock(return_value=Mock()),
                                _sync_service_charge=Mock()), patch.object(
                frappe, "get_doc", get_doc
            ):
                payload = [dict(name=original.name, item=original.item_code, qty=1), dict(item="Tea", qty=1)]
                for quantity in (1, 2):
                    payload[-1]["qty"] = quantity
                    order.sync_order(
                        items=payload, seat_names={"1": " Jo ", "3": " "}, cashier=None, owner=None,
                        mode_of_payment="Cash", customer="Walk-in", no_of_pax=1, last_invoice=check.name,
                        last_modified_time=check.modified, waiter="Administrator", pos_profile=check.pos_profile,
                        order_type="Dine In", invoice=check.name,
                    )
                    payload[-1]["name"] = check.items[-1].name
                    self.assertEqual(check.grand_total, 135.70 if quantity == 1 else 153.40)
            self.assertEqual(json.loads(check.custom_seat_names), {"1": "Jo", "2": "Grace"})
            self.assertEqual([row.amount for row in check.items], [100, 30])
            self.assertEqual(check.total_taxes_and_charges, 23.40)
        self.assertEqual(fx.fx.merge(root.reload(), child.reload()).grand_total, 306.80)
