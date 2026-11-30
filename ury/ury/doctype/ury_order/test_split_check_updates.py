"""Add another round to each half of a taxed split, then settle their combined balance."""
import json
import unittest
from unittest.mock import Mock, patch

import frappe

from ury.ury.doctype.ury_order import test_pos_pr9_r18 as r18, ury_order as order


class TestSplitCheckUpdates(unittest.TestCase):
    def split(self, rate=100, names='{"2":"Grace"}', service_mode=None):
        fx = r18.TestIssuedOwnership()
        fx.setUp()
        self.addCleanup(fx.doCleanups)
        root, _ = fx.fx.prepare("USD", 2)
        root.append("taxes", dict(name="floor-vat", account_head="VAT", charge_type="On Net Total", rate=18))
        root.taxes[-1].db_insert()
        if service_mode:
            from ury.ury_pos import pricing_actions
            rule = dict(charge_mode=service_mode, rate=10, fixed_amount=10, min_amount_floor=0,
                        taxable=1, calculation_basis="Pre-Discount Subtotal",
                        account_head="Service", description="Service")
            self.enterContext(patch.object(pricing_actions, "match_service_charge_rule", return_value=rule))
            for idx, tax in enumerate((
                dict(charge_type="Actual", account_head="Service", tax_amount=20 if service_mode == "Percentage" else 10,
                     custom_pos_charge_kind="Service Charge"),
                dict(charge_type="On Previous Row Amount", row_id=2, account_head="VAT", rate=18,
                     custom_pos_charge_kind="Service Charge Tax"),
            )):
                root.append("taxes", dict(name=f"sc-{idx}", **tax)).db_insert()
        root = fx.configure(root, 2, [dict(item_code="Fish", rate=rate, price_list_rate=rate), dict(item_code="Bread", custom_seat_no=2)])
        root.db_set("custom_seat_names", names)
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
        self.fx = fx
        return root.reload(), child.reload()

    def sync(self, check, payload, expected=None, tea_rate=15, **options):

        dayparts = Mock()
        dayparts.stamp_invoice_outlet_time.return_value = {"local_dt": None}
        dayparts.resolve_menu_and_price_list.return_value = {"menu": "Menu"}
        native_get_doc = frappe.get_doc
        def get_doc(doctype, *args, **kwargs):
            if doctype == "Customer":
                return frappe._dict(customer_name="Walk-in", mobile_number="")
            return native_get_doc(doctype, *args, **kwargs)

        self.assertTrue(check.custom_split_balance)
        check.set_paid_amount = check.set_outstanding_amount = Mock()

        def save(**kwargs):
            check.calculate_taxes_and_totals()
            self.fx.fx.persist(check)
        check.save = save
        check.set_missing_item_details = Mock()
        check.restaurant_table = None
        check.customer = "Walk-in"

        def price(items, *args, **kwargs):
            return [dict(item_code=row["item"], item_name=row["item"], qty=row["qty"],
                         rate=tea_rate if row["item"] == "Tea" else 100, conversion_factor=1,
                         reservation_line_key=row.get("reservation_line_key")) for row in items]
        check.set_missing_values = Mock()
        with patch.multiple(order, get_order_invoice=Mock(return_value=check),
                            price_items_for_invoice=price, _require_open_cashier_session=Mock(),
                            _validate_sync_items_against_menu=Mock(), kot_execute=Mock(),
                            _dayparts_mod=Mock(return_value=dayparts), _tax_mod=Mock(return_value=Mock()),
                            _sync_service_charge=Mock()), patch.object(
            frappe, "get_doc", get_doc
        ):
            order.sync_order(items=payload, cashier=None, owner=None, mode_of_payment="Cash",
                             customer="Walk-in", no_of_pax=1, last_invoice=check.name,
                             last_modified_time=check.modified, waiter="Administrator", pos_profile=check.pos_profile,
                             order_type="Dine In", invoice=check.name, expected_total=expected, **options)

    def payload(self, check):
        row = check.items[0]
        return [dict(name=row.name, item=row.item_code, qty=1), dict(item="Tea", qty=1)]

    def test_add_to_both_siblings_then_merge(self):
        root, child = self.split()
        self.assertEqual(child.custom_guest_label, "Grace")
        for check in (child, root):
            payload = self.payload(check)
            for quantity in (1, 2):
                payload[-1]["qty"] = quantity
                self.sync(check, payload, seat_names={"1": " Jo ", "3": " "})
                payload[-1]["name"] = check.items[-1].name
                self.assertEqual(check.grand_total, 135.70 if quantity == 1 else 153.40)
            self.assertEqual(json.loads(check.custom_seat_names), {"1": "Jo", "2": "Grace"})
            self.assertEqual([row.amount for row in check.items], [100, 30])
            self.assertEqual(check.total_taxes_and_charges, 23.40)
        self.assertEqual(self.fx.fx.merge(root.reload(), child.reload()).grand_total, 306.80)

    def test_reprice_increased_quantity(self):
        check, _ = self.split()
        payload = self.payload(check)
        self.sync(check, payload)
        payload[-1].update(name=check.items[-1].name, qty=2)
        self.sync(check, payload)
        for percent, tax, total in ((0, 23.40, 153.40), (10, 21.06, 138.06)):
            with order._split_discount_pricing(check, None):
                check.apply_discount_on = "Net Total"
                check.additional_discount_percentage = percent
                check.discount_amount = 0
            self.assertEqual((check.total_taxes_and_charges, check.grand_total), (tax, total))

    def discounted_round(self, basis, percent, fixed, expected):
        for check, replay in zip(self.split(), (False, True), strict=True):
            with self.subTest(replay=replay):
                with order._split_discount_pricing(check, None):
                    check.apply_discount_on = basis
                    check.additional_discount_percentage = percent
                    check.discount_amount = fixed
                    check.custom_is_complimentary = int(percent == 100)
                check.calculate_taxes_and_totals()
                self.fx.fx.persist(check)
                self.sync(check, self.payload(check), expected=expected if replay else None)
                self.assertEqual(check.grand_total, expected)

    def test_net_discount_round(self):
        self.discounted_round("Net Total", 10, 0, 122.13)

    def test_grand_discount_round(self):
        self.discounted_round("Grand Total", 10, 0, 122.13)

    def test_fixed_discount_round(self):
        self.discounted_round("Grand Total", 0, 10, 125.70)

    def test_complimentary_round(self):
        self.discounted_round("Grand Total", 100, 0, 0)

    def service_round(self, mode, increment):
        check, _ = self.split(service_mode=mode)
        before = check.grand_total
        self.sync(check, self.payload(check), tea_rate=100)
        self.assertAlmostEqual(check.grand_total - before, increment)

    def test_pre_discount_percentage_service(self):
        self.service_round("Percentage", 129.80)

    def test_fixed_service(self):
        self.service_round("Fixed Amount", 118)

    def test_retained_menu_price(self):
        check, _ = self.split(rate=80)
        self.sync(check, self.payload(check))
        row = check.items[0]
        self.assertEqual((row.rate, row.amount), (80, 80))

    def test_invalid_seat_request(self):
        check, _ = self.split()
        with self.assertRaises(frappe.ValidationError):
            self.sync(check, self.payload(check), seat_names="{")

    def test_invalid_stored_seats(self):
        check, child = self.split(names="{")
        self.assertNotEqual(child.custom_guest_label, "Grace")
        self.sync(check, self.payload(check), seat_names={"1": "Grace"})
        self.assertEqual(json.loads(check.custom_seat_names), {"1": "Grace"})
