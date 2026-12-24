"""Add another round to each half of a taxed split, then settle their combined balance."""
import json
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import frappe

from ury.ury.doctype.ury_order import test_pos_pr9_r18 as r18, ury_order as order


class TestSplitCheckUpdates(unittest.TestCase):
    def test_offline_fee_family_row_budget(self):
        from ury.setup_customizations import get_custom_fields

        fixture = Path(frappe.get_app_path("ury", "fixtures", "custom_field.json"))
        field, = (row for row in json.loads(fixture.read_text()) if row["name"] == "POS Invoice-custom_offline_fee_family")
        setup_field, = (row for row in get_custom_fields()["POS Invoice"] if row["fieldname"] == field["fieldname"])
        # The row-size budget keeps 59,938 bytes for the other columns. Small Text costs
        # 10 bytes here, while utf8mb4 VARCHAR(64) reserves 258.
        for source, row in (("fixture", field), ("setup", setup_field)):
            with self.subTest(source=source):
                self.assertEqual((row["fieldtype"], row["length"]), ("Small Text", 0))
                for flag in ("set_only_once", "hidden", "read_only", "no_copy"):
                    self.assertEqual(row[flag], 1)
                for flag in ("search_index", "unique"):
                    self.assertEqual(row.get(flag, 0), 0)

    def split(self, rate=100, names='{"2":"Grace"}', service_mode=None, service_rate=10, minimum=0,
              basis="Pre-Discount Subtotal", fixed_amount=10, two_items_each=False, item_rates=None, initial_fee=None,
              override_amount=None):
        fx = r18.TestIssuedOwnership()
        fx.setUp()
        self.addCleanup(fx.doCleanups)
        root, self.other_check = fx.fx.prepare("USD", 2)
        root.append("taxes", dict(name="floor-vat", account_head="VAT", charge_type="On Net Total", rate=18))
        root.taxes[-1].db_insert()
        if service_mode:
            from ury.ury_pos import pricing_actions
            rule = dict(charge_mode=service_mode, rate=service_rate, fixed_amount=fixed_amount, min_amount_floor=minimum,
                        taxable=1, calculation_basis=basis,
                        account_head="Service", description="Service")
            self.service_rule = rule
            self.enterContext(patch.object(pricing_actions, "match_service_charge_rule", return_value=rule))
            for idx, tax in enumerate((
                dict(charge_type="Actual", account_head="Service", tax_amount=initial_fee if initial_fee is not None else (
                         (minimum or 20) if service_mode == "Percentage" else fixed_amount),
                     custom_pos_charge_kind="Service Charge"),
                dict(charge_type="On Previous Row Amount", row_id=2, account_head="VAT", rate=18,
                     custom_pos_charge_kind="Service Charge Tax"),
            )):
                root.append("taxes", dict(name=f"sc-{idx}", **tax)).db_insert()
        rows = [dict(item_code="Fish", rate=rate, price_list_rate=rate), dict(item_code="Bread", custom_seat_no=2)]
        if two_items_each:
            rows.extend([dict(item_code="Rice"), dict(item_code="Soup", custom_seat_no=2)])
        if item_rates is not None:
            for row, price in zip(rows, item_rates, strict=True):
                row.update(rate=price, price_list_rate=price)
        root = fx.configure(root, 2, rows)
        if override_amount is not None:
            root.db_set(dict(custom_service_charge_override_amount=override_amount,
                             custom_service_charge_reason="Guest recovery", custom_service_charge_approver="Administrator"))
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
            order.split_bill(root.name, [{"name": row.name, "qty": 1} for row in root.items[1::2]])
        self.fx = fx
        return root.reload(), child.reload()

    def sync(self, check, payload, expected=None, tea_rate=15, native_service=False, **options):

        dayparts = Mock()
        dayparts.stamp_invoice_outlet_time.return_value = {"local_dt": None}
        dayparts.resolve_menu_and_price_list.return_value = {"menu": "Menu"}
        native_get_doc = frappe.get_doc
        def get_doc(doctype, *args, **kwargs):
            if doctype == "Customer":
                return frappe._dict(customer_name="Walk-in", mobile_number="")
            return native_get_doc(doctype, *args, **kwargs)

        check.set_paid_amount = check.set_outstanding_amount = Mock()

        def save(**kwargs):
            check.calculate_taxes_and_totals()
            if check.is_new():
                check.name = "offline-collision"
                check.set_parent_in_children()
                self.fx.fx.checks.reload(check)
            else:
                self.fx.fx.persist(check)
        check.save = save
        check.set_missing_item_details = Mock()
        check.restaurant_table = None
        check.customer = "Walk-in"

        def price(items, *args, **kwargs):
            return [dict(item_code=row["item"], item_name=row["item"], qty=row["qty"],
                         rate=tea_rate if row["item"] in ("Tea", "Juice") else 100, conversion_factor=1,
                         custom_seat_no=row.get("custom_seat_no"),
                         reservation_line_key=row.get("reservation_line_key")) for row in items]
        check.set_missing_values = Mock()
        with patch.multiple(order, get_order_invoice=Mock(return_value=check),
                            price_items_for_invoice=price, _require_open_cashier_session=Mock(),
                            _validate_sync_items_against_menu=Mock(), kot_execute=Mock(),
                            _dayparts_mod=Mock(return_value=dayparts), _tax_mod=Mock(return_value=Mock()),
                            _sync_service_charge=order._sync_service_charge if native_service else Mock()), patch.object(
            frappe, "get_doc", get_doc
        ):
            order.sync_order(items=payload, cashier=None, owner=None, mode_of_payment="Cash",
                             customer="Walk-in", no_of_pax=options.pop("no_of_pax", 1), last_invoice=check.name,
                             last_modified_time=check.modified, waiter="Administrator", pos_profile=check.pos_profile,
                             order_type="Dine In", invoice=options.pop("invoice", check.name), expected_total=expected, **options)

    def native_total(self, check, *, service_hook=False):
        """Run the invoice controller on a fresh DB read with the fixture's missing POS masters."""
        doc = frappe.get_doc("POS Invoice", check.name)
        doc.customer, doc.is_pos = "Walk-in", 1
        if not frappe.db.exists("Customer", "Walk-in"):
            frappe.get_doc(dict(doctype="Customer", name="Walk-in", customer_name="Walk-in")).db_insert()
        for item in doc.items:
            if not frappe.db.exists("Item", item.item_code):
                frappe.get_doc(dict(doctype="Item", name=item.item_code, item_code=item.item_code)).db_insert()
            frappe.db.set_value("Item", item.item_code, "is_sales_item", 1)
        if not frappe.db.exists("Mode of Payment", "Cash"):
            frappe.get_doc(dict(doctype="Mode of Payment", name="Cash", enabled=1)).db_insert()
        doc.append("payments", dict(mode_of_payment="Cash", amount=doc.grand_total, account="Cash"))
        doc.validate_pos_opening_entry = doc.validate_item_cost_centers = doc.validate_warehouse = Mock()
        doc.validate_tax_account_company = doc.validate_debit_to_acc = Mock()
        doc.validate_party = doc.validate_currency = Mock()
        if service_hook:
            from ury.ury_pos.pricing_actions import sync_service_charge_on_before_validate

            sync_service_charge_on_before_validate(doc)
        doc.validate()
        self.assertEqual(doc.grand_total, check.grand_total)
        return doc

    def payload(self, check):
        row = check.items[0]
        return [dict(name=row.name, item=row.item_code, qty=1), dict(item="Tea", qty=1)]

    def test_edit_then_merge_legacy_four_cover_pair(self):
        from ury.ury_pos import pricing_actions

        root, child = self.split()
        for check in (root, child):
            self.omit_snapshot_fields(check, "covers_conserved")
            check.db_set("no_of_pax", 4)
        self.sync(child.reload(), self.payload(child), no_of_pax=4)
        edited = frappe.get_doc("POS Invoice", child.name)
        with self.subTest("snapshot"):
            self.assertNotIn("covers_conserved", json.loads(edited.custom_split_balance))
        with patch.object(pricing_actions, "resolve_service_charge_rules", return_value=[dict(min_pax=8, order_type="*")]):
            with self.subTest("service"):
                self.assertIsNone(pricing_actions.match_service_charge_rule(edited, None))
        self.assertEqual(self.fx.fx.merge(root.reload(), edited).no_of_pax, 4)

    def test_add_to_both_siblings_then_merge(self):
        root, child = self.split()
        self.assertEqual(child.custom_guest_label, "Grace")
        for check in (child, root):
            payload = self.payload(check)
            for quantity in (1, 2):
                payload[-1]["qty"] = quantity
                self.sync(check, payload, seat_names={"1": " Jo ", "3": " "})
                self.native_total(check)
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
            self.fx.fx.persist(check)
            self.native_total(check)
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
                self.assertEqual(self.native_total(check).grand_total, expected)

    def test_net_discount_round(self):
        self.discounted_round("Net Total", 10, 0, 122.13)

    def test_grand_discount_round(self):
        self.discounted_round("Grand Total", 10, 0, 122.13)

    def test_fixed_discount_round(self):
        self.discounted_round("Grand Total", 0, 10, 125.70)

    def comp_round(self, split, basis="Grand Total", percent=100, fixed=0, marked=True):
        check, _ = self.split()
        self.assertEqual(check.grand_total, 118)
        with order._split_discount_pricing(check, None):
            check.apply_discount_on = basis
            check.additional_discount_percentage = percent
            check.discount_amount = fixed
            check.custom_is_complimentary = int(marked)
        if not split:
            check.custom_split_balance = check.custom_split_group = None
        approval = json.dumps({"approver": "Manager", "approved_percent": 100})
        check.ury_discount_meta = approval
        self.fx.fx.persist(check)
        check.reload()
        self.assertEqual(bool(check.custom_split_balance), split)
        before_modified = check.modified
        with self.assertRaisesRegex(frappe.ValidationError, "COMP-CHECK-LOCKED"):
            self.sync(check, self.payload(check))
        check = self.native_total(check.reload())
        self.assertEqual((check.grand_total, len(check.items)), (0, 1))
        self.assertEqual((check.ury_discount_meta, check.modified), (approval, before_modified))

    def test_complimentary_round(self):
        self.comp_round(split=True)

    def test_unsplit_complimentary_round(self):
        self.comp_round(split=False)

    def minimum_service_round(self, tea_rate, fee, vat, *, merge=True, basis="Pre-Discount Subtotal", percent=0):
        root, child = self.split(service_mode="Percentage", service_rate=5, minimum=20, basis=basis)
        check = self.fx.fx.merge(root, child) if merge else child
        if percent:
            with order._split_discount_pricing(check, None):
                check.apply_discount_on = "Net Total"
                check.additional_discount_percentage = percent
            self.fx.fx.persist(check)
        payload = [dict(name=row.name, item=row.item_code, qty=row.qty) for row in check.items]
        expected = round(((200 if merge else 100) + tea_rate) * (1 - percent / 100) * 1.18 + fee + vat, 2)
        self.sync(check, [*payload, dict(item="Tea", qty=1)], tea_rate=tea_rate, expected=expected)
        check = self.native_total(check.reload())

        def charge(kind):
            return round(sum(row.tax_amount for row in check.taxes if row.custom_pos_charge_kind == kind), 2)

        self.assertEqual((charge("Service Charge"), charge("Service Charge Tax")), (fee, vat))

    def test_service_below_minimum(self):
        self.minimum_service_round(100, 20, 3.60)

    def test_service_crosses_minimum(self):
        self.minimum_service_round(300, 25, 4.50)

    def test_sibling_allocated_minimum(self):
        self.minimum_service_round(50, 10, 1.80, merge=False)

    def test_post_discount_service_below_minimum(self):
        self.minimum_service_round(100, 20, 3.60, basis="Post-Discount Subtotal")

    def test_post_discount_service_crosses_minimum(self):
        self.minimum_service_round(300, 22.50, 4.05, basis="Post-Discount Subtotal", percent=10)

    def service_round(self, mode, increment):
        check, _ = self.split(service_mode=mode)
        before = check.grand_total
        self.sync(check, self.payload(check), tea_rate=100)
        self.assertAlmostEqual(self.native_total(check).grand_total - before, increment)

    def test_pre_discount_percentage_service(self):
        self.service_round("Percentage", 129.80)

    def test_fixed_service(self):
        self.service_round("Fixed Amount", 118)

    def test_retained_menu_price(self):
        check, _ = self.split(rate=80)
        self.sync(check, self.payload(check))
        row = check.items[0]
        self.assertEqual((row.rate, row.amount), (80, 80))
        payload = [dict(name=item.name, item=item.item_code, qty=item.qty) for item in check.items]
        payload[0]["qty"] = 2
        self.sync(check, payload)
        row = self.native_total(check).items[0]
        self.assertEqual((row.qty, row.rate, row.amount), (2, 90, 180))

    def test_invalid_seat_request(self):
        check, _ = self.split()
        with self.assertRaises(frappe.ValidationError):
            self.sync(check, self.payload(check), seat_names="{")

    def test_invalid_stored_seats(self):
        check, child = self.split(names="{")
        self.assertNotEqual(child.custom_guest_label, "Grace")
        frappe.db.set_value("POS Profile", check.pos_profile, "ury_offline_capture", 1)
        self.sync(check, [dict(item="Tea", qty=1)], append=1, seat_names='{"1":"Grace"}', expected=135.70)
        doc = self.native_total(check)
        self.assertEqual(json.loads(doc.custom_seat_names), {"1": "Grace"})

    def test_split_net_full_discount(self):
        self.comp_round(True, basis="Net Total", marked=False)

    def test_unsplit_grand_full_discount(self):
        self.comp_round(False, marked=False)

    def test_split_fixed_full_discount(self):
        self.comp_round(True, percent=0, fixed=118, marked=False)

    def test_comped_check_labels(self):
        check, _ = self.split()
        with order._split_discount_pricing(check, None):
            check.apply_discount_on = "Grand Total"
            check.additional_discount_percentage = 100
            check.custom_is_complimentary = 1
        self.fx.fx.persist(check)
        self.sync(check, self.payload(check)[:1], guest_label="Pat", seat_names={"2": "Jo"})
        check.reload()
        self.assertEqual((check.custom_guest_label, json.loads(check.custom_seat_names)), ("Pat", {"2": "Jo"}))
        self.assertEqual(check.grand_total, 0)

    def removal_round(self, index, remaining, *, extra=0, merge=True, basis="Pre-Discount Subtotal", percent=0, mode="Percentage", fee=20, legacy=False, legacy_root=False):
        root, child = self.split(service_mode=mode, service_rate=5, minimum=20, basis=basis)
        check = self.fx.fx.merge(root, child) if merge else child
        if percent:
            with order._split_discount_pricing(check, None):
                check.apply_discount_on = "Net Total"
                check.additional_discount_percentage = percent
            self.fx.fx.persist(check)
        def rows():
            return [dict(name=r.name, item=r.item_code, qty=r.qty) for r in check.items]
        self.sync(check, [*rows(), dict(item="Tea", qty=1)], tea_rate=200 if legacy else 300, native_service=True)
        if legacy:
            check.reload()
            self.assertEqual(check.net_total, 300)
            self.assertEqual(sum(t.tax_amount for t in check.taxes if t.custom_pos_charge_kind == "Service Charge"), 15)
            snapshot = json.loads(check.custom_split_balance)
            self.assertEqual(snapshot.pop("service_share"), 0.5)
            check.db_set("custom_split_balance", json.dumps(snapshot))
            if legacy_root:
                sibling = json.loads(root.custom_split_balance)
                sibling.pop("service_share")
                root.db_set("custom_split_balance", json.dumps(sibling))
        payload = rows()
        if index is None:
            payload.clear()
        else:
            payload.pop(index)
        if extra:
            payload.append(dict(item="Juice", qty=1))
        with patch.object(order._void_ops, "resolve_pos_reason", return_value=dict(code="Guest", note="", is_waste=0)), patch.object(
            order._void_ops, "require_pos_override", return_value="Administrator"
        ):
            self.sync(check, payload, tea_rate=extra or 300, expected=round((remaining * (1 - percent / 100) + fee) * 1.18, 2),
                      native_service=True, approval_token="token", void_reason="Guest")
        check.reload()
        for doc in (check, self.native_total(check, service_hook=True)) if remaining else (check,):
            self.assertEqual(doc.grand_total, round((remaining * (1 - percent / 100) + fee) * 1.18, 2))
            for kind, amount in (("Service Charge", fee), ("Service Charge Tax", round(fee * 0.18, 2))):
                self.assertAlmostEqual(sum(t.tax_amount for t in doc.taxes if t.custom_pos_charge_kind == kind), amount)

    def test_remove_original_item(self):
        self.removal_round(0, 400)

    def test_remove_later_item(self):
        self.removal_round(-1, 200)

    def test_mixed_removal_and_addition(self):
        self.removal_round(-1, 350, extra=150)

    def test_sibling_removal(self):
        self.removal_round(-1, 100, merge=False, fee=10)

    def test_legacy_sibling_removal(self):
        self.removal_round(-1, 100, merge=False, fee=10, legacy=True)

    def test_legacy_removal_with_floor_bound_legacy_sibling(self):
        self.removal_round(-1, 100, merge=False, fee=10, legacy=True, legacy_root=True)

    def test_post_discount_removal(self):
        self.removal_round(0, 400, basis="Post-Discount Subtotal", percent=10)

    def test_flat_service_removal(self):
        self.removal_round(0, 400, mode="Fixed Amount", fee=10)

    def test_sibling_crosses_minimum(self):
        self.minimum_service_round(200, 15, 2.70, merge=False)

    def test_successive_service_rounds(self):
        root, child = self.split(service_mode="Percentage", service_rate=5, minimum=20)
        check = self.fx.fx.merge(root, child)
        for code, rate, expected in (("Tea", 100, 377.60), ("Juice", 150, 557.55)):
            rows = [dict(item=r.item_code, name=r.name, qty=r.qty) for r in check.items]
            self.sync(check, [*rows, dict(item=code, qty=1)], tea_rate=rate, expected=expected, native_service=True)
            self.native_total(check.reload())

    def test_removing_last_item_clears_service(self):
        self.removal_round(None, 0, fee=0)

    def test_comped_removal_requires_void_authorization(self):
        check, _ = self.split()
        check.custom_is_complimentary = 1
        self.fx.fx.persist(check)
        with patch.object(order._void_ops, "can_perform_pos_privilege", return_value=False), self.assertRaisesRegex(
            frappe.PermissionError, order._void_ops.CODE_AUTH_REQUIRED
        ):
            self.sync(check, [])

    def test_free_menu_item_does_not_lock_the_check(self):
        check, _ = self.split(rate=0)
        self.sync(check, self.payload(check), expected=17.70)
        self.assertEqual(self.native_total(check.reload()).grand_total, 17.70)

    def test_comped_quantity_increase(self):
        check, _ = self.split()
        check.custom_is_complimentary = 1
        self.fx.fx.persist(check)
        row = self.payload(check)[0]
        with self.assertRaisesRegex(frappe.ValidationError, "COMP-CHECK-LOCKED"):
            self.sync(check, [dict(row, qty=2)])

    def test_comped_rate_increase(self):
        check, _ = self.split(rate=80)
        check.custom_is_complimentary = 1
        self.fx.fx.persist(check)
        with self.assertRaisesRegex(frappe.ValidationError, "COMP-CHECK-LOCKED"):
            self.sync(check, self.payload(check)[:1])

    def legacy_round(self, check, added):
        self.sync(check, self.payload(check), tea_rate=added, native_service=True)
        check.reload()
        self.assertEqual(check.net_total, 100 + added)
        snapshot = json.loads(check.custom_split_balance)
        self.assertEqual(snapshot.pop("service_share"), 0.5)
        check.db_set("custom_split_balance", json.dumps(snapshot))

    def keep_line(self, check, index, expected=None):
        row = check.items[index]
        # Mock the ledger alongside approval for these synthetic item codes.
        with patch("ury.ury_pos.void_events.record_void_events"), patch.object(order._void_ops, "resolve_pos_reason", return_value=dict(code="Guest", note="", is_waste=0)), patch.object(
            order._void_ops, "require_pos_override", return_value="Administrator"
        ):
            self.sync(check, [dict(name=row.name, item=row.item_code, qty=row.qty)], expected=expected,
                      native_service=True, approval_token="token", void_reason="Guest")

    def assert_native_service(self, check, fee, vat):
        doc = self.native_total(check.reload(), service_hook=True)
        self.assertEqual({t.custom_pos_charge_kind: t.tax_amount for t in doc.taxes if t.custom_pos_charge_kind},
                         {"Service Charge": fee, "Service Charge Tax": vat})

    def test_legacy_fixed_charge_change_locks_removal(self):
        root, child = self.split(service_mode="Fixed Amount")
        for check in (root, child):
            self.legacy_round(check, 10)
            self.assertEqual(sum(t.tax_amount for t in check.taxes
                                 if t.custom_pos_charge_kind == "Service Charge"), 5)
        self.service_rule["fixed_amount"] = 20
        with self.assertRaisesRegex(frappe.ValidationError, "POS-SPLIT-ALLOCATION-LOCKED"):
            self.keep_line(child, 0)

    def check_residual_after_removals(self, mode):
        checks = self.split(service_mode=mode, service_rate=1, minimum=20.01, fixed_amount=20.01, two_items_each=True)

        def fees():
            return [sum(t.tax_amount for t in check.reload().taxes
                        if t.custom_pos_charge_kind == "Service Charge") for check in checks]

        allocated = fees()
        self.assertEqual(sorted(allocated), [10, 10.01])
        for check in checks:
            self.assertEqual(len(check.items), 2)
            self.keep_line(check, 0)
        self.assertEqual(fees(), allocated)

    def test_fixed_charge_residual_after_removals(self):
        self.check_residual_after_removals("Fixed Amount")

    def test_binding_minimum_residual_after_removals(self):
        self.check_residual_after_removals("Percentage")

    def service_fee(self, check):
        return sum(t.tax_amount for t in check.reload().taxes if t.custom_pos_charge_kind == "Service Charge")

    def test_minimum_first_binds_after_removals(self):
        settings = frappe.get_system_settings
        with patch.object(frappe, "get_system_settings", side_effect=lambda key: (
            "Commercial Rounding" if key == "rounding_method" else settings(key)
        )):
            checks = self.split(service_mode="Percentage", minimum=20.01, initial_fee=40,
                                two_items_each=True, item_rates=(150, 150, 50, 50))
            self.assertEqual([self.service_fee(check) for check in checks], [20, 20])
            for check in checks:
                self.keep_line(check, 1)
            self.assertEqual(sorted(self.service_fee(check) for check in checks), [10, 10.01])

    def omit_snapshot_fields(self, check, *fields):
        snapshot = json.loads(check.custom_split_balance)
        for field in fields:
            snapshot.pop(field, None)
        check.db_set("custom_split_balance", json.dumps(snapshot))

    def legacy_minimum_partition(self):
        settings = frappe.get_system_settings
        self.enterContext(patch.object(frappe, "get_system_settings", side_effect=lambda key: (
            "Commercial Rounding" if key == "rounding_method" else settings(key)
        )))
        checks = self.split(service_mode="Percentage", minimum=20.01, initial_fee=40,
                            two_items_each=True, item_rates=(150, 150, 50, 50))
        for check in checks:
            self.assertEqual(self.service_fee(check), 20)
            self.omit_snapshot_fields(check, "service_ranges", "service_allocation")
        return sorted(checks, key=lambda check: check.name)

    def test_legacy_fractional_minimum(self):
        checks = self.legacy_minimum_partition()
        for check in reversed(checks):
            self.keep_line(check, 1)
        self.assertEqual([self.service_fee(check) for check in checks], [10.01, 10])

    def test_legacy_fractional_minimum_missing_partition(self):
        check, sibling = self.legacy_minimum_partition()
        self.omit_snapshot_fields(sibling, "service_share")
        with self.assertRaisesRegex(frappe.ValidationError, "POS-SPLIT-ALLOCATION-LOCKED"):
            self.keep_line(check, 1)

    def unknown_ownership_after_free_line(self, mode):
        checks = self.split(service_mode=mode, minimum=20, fixed_amount=20,
                            two_items_each=True, item_rates=(100, 100, 0, 0))
        for check in checks:
            self.omit_snapshot_fields(check, "service_share", "service_ranges", "service_allocation")
        self.service_rule.update(fixed_amount=40, min_amount_floor=40)
        self.keep_line(check, 1)
        self.assertEqual(self.service_fee(check), 0)
        with self.assertRaisesRegex(frappe.ValidationError, "POS-SPLIT-ALLOCATION-LOCKED"):
            self.sync(check, self.payload(check), tea_rate=50, native_service=True)

    def test_legacy_free_line_unknown_fixed(self):
        self.unknown_ownership_after_free_line("Fixed Amount")

    def test_legacy_free_line_unknown_minimum(self):
        self.unknown_ownership_after_free_line("Percentage")

    def test_legacy_comp_label_with_client_key(self):
        check, _ = self.split()
        with order._split_discount_pricing(check, None):
            check.apply_discount_on = "Grand Total"
            check.additional_discount_percentage = 100
            check.custom_is_complimentary = 1
        row = check.items[0]
        row.reservation_line_key = None
        self.fx.fx.persist(check)
        item = dict(item=row.item_code, qty=row.qty, reservation_line_key="client-key")
        for payload in ([dict(item, qty=row.qty + 1)], [item, dict(item="Tea", qty=1)]):
            with self.assertRaisesRegex(frappe.ValidationError, "COMP-CHECK-LOCKED"):
                self.sync(check.reload(), payload)
        self.sync(check.reload(), [item], guest_label="Pat")
        check.reload()
        self.assertEqual((check.custom_guest_label, check.grand_total), ("Pat", 0))

    def test_resplit_legacy_half_without_snapshot(self):
        from ury.ury_pos.split_balances import allocate_split_balances

        check, sibling = self.split(service_mode="Fixed Amount", fixed_amount=20)
        self.assertEqual(self.service_fee(sibling), 10)
        check.db_set("custom_split_balance", None)
        try:
            parts = allocate_split_balances(check, {check.items[0].name: 0.5}, 2, 2)
        except frappe.ValidationError as error:
            self.assertIn("POS-SPLIT-ALLOCATION-LOCKED", str(error))
        else:
            self.assertEqual([part["service_share"] for part in parts], [0.25, 0.25])

    def resplit_without_group(self, *, child):
        from ury.ury_pos.split_balances import allocate_split_balances

        root, split_child = self.split(service_mode="Fixed Amount", fixed_amount=20)
        for doc in (root, split_child):
            doc.db_set({"custom_split_balance": None, "custom_split_group": None})
        self.assertEqual(split_child.custom_split_from, root.name)
        check, sibling = (split_child, root) if child else (root, split_child)
        with self.assertRaisesRegex(frappe.ValidationError, "POS-SPLIT-ALLOCATION-LOCKED"):
            allocate_split_balances(check.reload(), {check.items[0].name: 0.5}, 2, 2)
        self.assertEqual(self.service_fee(sibling), 10)

    def test_resplit_legacy_child_with_only_parent_link(self):
        self.resplit_without_group(child=True)

    def test_resplit_legacy_root_with_only_child_link(self):
        self.resplit_without_group(child=False)

    def test_repeating_shares_preserve_saved_fixed_fees(self):
        root, child = self.split(service_mode="Fixed Amount", fixed_amount=30, two_items_each=True,
                                 item_rates=(100, 50, 100, 50))
        for check, share in ((root, 2 / 3), (child, 1 / 3)):
            self.omit_snapshot_fields(check, "service_ranges", "service_allocation")
            self.assertEqual(json.loads(check.custom_split_balance)["service_share"], share)
        for check in (child, root):
            self.keep_line(check, 0)
            self.assertEqual([self.service_fee(doc) for doc in (child, root)], [10, 20])

    def test_legacy_fixed_fees_without_saved_shares(self):
        root, child = self.split(service_mode="Fixed Amount", fixed_amount=30, two_items_each=True,
                                 item_rates=(100, 50, 100, 50))
        for check in (root, child):
            self.omit_snapshot_fields(check, "service_share", "service_ranges", "service_allocation")
        self.assertEqual([self.service_fee(doc) for doc in (child, root)], [10, 20])
        self.keep_line(child, 0)
        self.assertEqual([self.service_fee(doc) for doc in (child, root)], [10, 20])

    def test_resplit_saved_check_without_resolvable_fee(self):
        from ury.ury_pos.split_balances import allocate_split_balances

        check, sibling = self.split(service_mode="Fixed Amount", fixed_amount=60)
        row = check.items[0]
        self.sync(check, [dict(name=row.name, item=row.item_code, qty=2)], native_service=True)
        self.omit_snapshot_fields(check.reload(), "service_share", "service_ranges", "service_allocation")
        sibling.db_set("custom_split_balance", None)
        with self.assertRaisesRegex(frappe.ValidationError, "POS-SPLIT-ALLOCATION-LOCKED"):
            allocate_split_balances(frappe.get_doc("POS Invoice", check.name), {row.name: 1}, 2, 2)

    def test_resplit_recovers_zero_fee_from_saved_sibling(self):
        from ury.ury_pos import pricing_actions

        with patch.object(pricing_actions, "match_service_charge_rule", return_value=None):
            root, sibling = self.split(two_items_each=True)
            self.omit_snapshot_fields(root, "service_share", "service_ranges", "service_allocation")
            root = frappe.get_doc("POS Invoice", root.name)
            self.assertEqual(json.loads(sibling.custom_split_balance)["service_share"], 0.5)
            self.assertEqual(pricing_actions.recover_legacy_service_share(root, json.loads(root.custom_split_balance)), 0.5)
            child = self.fx.split(root, [root.items[0]])
            for check in (root, child):
                self.assertEqual(json.loads(check.reload().custom_split_balance)["service_share"], 0.25)
                self.assertEqual(self.service_fee(check), 0)

    def assert_service_merge_rejected(self, target, source, *siblings):
        checks = (target, source, *siblings)
        before = [doc.as_dict() for doc in checks]
        persisted = [frappe.get_doc("POS Invoice", doc.name).as_dict() for doc in checks]
        with self.assertRaisesRegex(frappe.ValidationError, "POS-MERGE-SERVICE-TERMS"):
            self.fx.fx.merge(target, source)
        self.assertEqual([doc.as_dict() for doc in checks], before)
        self.assertEqual([doc.reload().as_dict() for doc in checks], persisted)

    def test_add_check_split_waiver_conflict(self):
        root, half = self.split(service_mode="Fixed Amount", fixed_amount=20)
        other = self.fx.configure(self.other_check, 2, [dict(item_code="Tea"), dict(item_code="Mint")])
        other.db_set(dict(custom_split_balance=None, custom_service_charge_waived=1))
        waived = self.fx.split(other, [other.items[0]])
        self.assertEqual([self.service_fee(doc) for doc in (half, waived)], [10, 0])
        self.omit_snapshot_fields(root, "service_share", "service_ranges", "service_allocation")
        self.assert_service_merge_rejected(half, waived, root, other)

    def unsplit_pair(self):
        self.fx = r18.TestIssuedOwnership()
        self.fx.setUp()
        self.addCleanup(self.fx.doCleanups)
        checks = self.fx.fx.prepare("USD", 2)
        for check in checks:
            check.db_set("custom_split_balance", None)
        return [frappe.get_doc("POS Invoice", doc.name) for doc in checks]

    def test_add_check_unsplit_waiver_conflict(self):
        target, source = self.unsplit_pair()
        source.db_set("custom_service_charge_waived", 1)
        self.assert_service_merge_rejected(target, source)

    def test_add_check_manager_override_conflict(self):
        target, source = self.unsplit_pair()
        target.db_set("custom_service_charge_override_amount", 20)
        source.db_set("custom_service_charge_override_rate", 20)
        self.assert_service_merge_rejected(target, source)

    def test_add_check_identical_waivers(self):
        target, source = self.unsplit_pair()
        for doc in (target, source):
            doc.db_set("custom_service_charge_waived", 1)
        merged = self.fx.fx.merge(target, source)
        self.assertEqual(merged.custom_service_charge_waived, 1)
        self.assertEqual(merged.grand_total, 200)

    def test_add_check_preserves_legacy_sibling_share(self):
        from ury.ury_pos import pricing_actions

        with patch.object(pricing_actions, "match_service_charge_rule", return_value=None):
            root, sibling = self.split(two_items_each=True)
            self.omit_snapshot_fields(root, "service_share", "service_ranges", "service_allocation")
            self.other_check.db_set("custom_split_balance", None)
            merged = self.fx.fx.merge(sibling, self.other_check)
            self.assertEqual(json.loads(merged.custom_split_balance)["service_share"], 1.5)
            root = frappe.get_doc("POS Invoice", root.name)
            child = self.fx.split(root, [root.items[0]])
            self.assertEqual([json.loads(doc.reload().custom_split_balance)["service_share"]
                              for doc in (root, child)], [0.25, 0.25])

    def test_add_check_preserves_unknown_legacy_sibling_lock(self):
        from ury.ury_pos import pricing_actions

        with patch.object(pricing_actions, "match_service_charge_rule", return_value=None):
            root, sibling = self.split(two_items_each=True)
            for doc in (root, sibling):
                self.omit_snapshot_fields(doc, "service_share", "service_ranges", "service_allocation")
            self.other_check.db_set("custom_split_balance", None)
            self.fx.fx.merge(sibling, self.other_check)
            root = frappe.get_doc("POS Invoice", root.name)
            self.assertNotIn("service_share", json.loads(root.custom_split_balance))
            with self.assertRaisesRegex(frappe.ValidationError, "POS-SPLIT-ALLOCATION-LOCKED"):
                self.fx.split(root, [root.items[0]])

    def independent_fixed_fee_check(self, root, fee):
        independent = self.other_check
        independent.db_set("custom_split_balance", None)
        independent = frappe.get_doc("POS Invoice", independent.name)
        independent.set_paid_amount = independent.set_outstanding_amount = Mock()
        independent.items[0].item_code = "Tea"
        for tax in root.taxes:
            independent.append("taxes", {field: tax.get(field) for field in (
                "charge_type", "row_id", "account_head", "rate", "custom_pos_charge_kind")})
        independent.items[0].price_list_rate = independent.items[0].rate = 100
        service = next(t for t in independent.taxes if t.custom_pos_charge_kind == "Service Charge")
        service.tax_amount = fee
        independent.calculate_taxes_and_totals()
        self.fx.fx.persist(independent)
        self.assertEqual(self.service_fee(independent), fee)
        return independent

    def independent_check_merge(self, grouped_destination):
        root, half = self.split(service_mode="Fixed Amount", fixed_amount=20)
        independent = self.independent_fixed_fee_check(root, 20)
        target, source = (half, independent) if grouped_destination else (independent, half)
        merged = self.fx.fx.merge(target, source)
        self.assertEqual(merged.custom_split_group, root.custom_split_group)
        self.assertEqual(self.service_fee(merged), 30)
        self.assertEqual(json.loads(merged.custom_split_balance).get("service_share"), 1.5)
        child = self.fx.split(merged, [next(row for row in merged.items if row.item_code == "Tea")])
        self.assertEqual([json.loads(doc.reload().custom_split_balance)["service_share"]
                          for doc in (root, merged, child)], [0.5, 0.75, 0.75])
        self.assertEqual([self.service_fee(doc) for doc in (root, merged, child)], [10, 10, 20])
        self.sync(root, self.payload(root), native_service=True)
        self.assertEqual(self.service_fee(root), 10)

    def test_add_split_child_to_independent_check(self):
        self.independent_check_merge(grouped_destination=False)

    def test_add_independent_check_to_split_child(self):
        self.independent_check_merge(grouped_destination=True)

    def test_resplit_locks_unresolved_zero_fee_with_disabled_rule(self):
        from ury.ury_pos import pricing_actions
        from ury.ury_pos.split_balances import allocate_split_balances

        check, sibling = self.split()
        row = check.items[0]
        with patch.object(pricing_actions, "match_service_charge_rule", return_value=None):
            self.sync(check, [dict(name=row.name, item=row.item_code, qty=2)], native_service=True)
            self.omit_snapshot_fields(check.reload(), "service_share", "service_ranges", "service_allocation")
            sibling.db_set("custom_split_balance", None)
            self.assertEqual(self.service_fee(check), 0)
            persisted = frappe.get_doc("POS Invoice", check.name)
            self.assertEqual(persisted.items[0].qty, 2)
            with self.assertRaisesRegex(frappe.ValidationError, "POS-SPLIT-ALLOCATION-LOCKED"):
                allocate_split_balances(persisted, {persisted.items[0].name: 1}, 2, 2)

    def test_orders_void_keeps_fixed_fee_ownership(self):
        root, child = self.split(service_mode="Fixed Amount", fixed_amount=20, two_items_each=True)
        before = json.loads(root.custom_split_balance)
        self.fx.issue(root, root.items)
        self.fx.void(root, root.items[0])
        after = json.loads(root.custom_split_balance)
        for field in ("service_share", "service_ranges", "service_allocation"):
            self.assertEqual(after[field], before[field])
        self.assertEqual(self.service_fee(root), 10)
        self.sync(root, self.payload(root), native_service=True)
        self.assertEqual([self.service_fee(doc) for doc in (root, child)], [10, 10])

    def test_disabled_rule_locks_unresolved_saved_fee(self):
        from ury.ury_pos import pricing_actions
        from ury.ury_pos.split_balances import allocate_split_balances

        root, child = self.split(service_mode="Fixed Amount", fixed_amount=20)
        self.omit_snapshot_fields(child, "service_share", "service_ranges", "service_allocation")
        root.db_set("custom_split_balance", None)
        self.assertEqual(self.service_fee(child), 10)
        with patch.object(pricing_actions, "match_service_charge_rule", return_value=None):
            with self.assertRaisesRegex(frappe.ValidationError, "POS-SPLIT-ALLOCATION-LOCKED"):
                persisted = frappe.get_doc("POS Invoice", child.name)
                allocate_split_balances(persisted, {persisted.items[0].name: 0.5}, 2, 2)

    def test_legacy_binding_minimum_without_saved_shares(self):
        root, child = self.split(service_mode="Percentage", service_rate=1, minimum=30,
                                 two_items_each=True, item_rates=(100, 50, 100, 50))
        for check in (root, child):
            self.omit_snapshot_fields(check, "service_share", "service_ranges", "service_allocation")
        self.assertEqual([self.service_fee(doc) for doc in (child, root)], [10, 20])
        self.keep_line(child, 0)
        self.assertEqual([self.service_fee(doc) for doc in (child, root)], [10, 20])

    def test_manager_override_survives_child_round(self):
        root, child = self.split(service_mode="Fixed Amount", fixed_amount=20, initial_fee=10, override_amount=10)
        self.assertEqual([self.service_fee(doc) for doc in (root, child)], [5, 5])
        self.sync(child, self.payload(child), native_service=True)
        self.assertEqual([self.service_fee(doc) for doc in (root, child)], [5, 5])
        self.assertEqual(child.custom_service_charge_reason, "Guest recovery")
        self.assertEqual(child.custom_service_charge_approver, "Administrator")

    def offline_collision(self):
        from ury.ury_pos import pricing_actions

        self.fx = r18.TestIssuedOwnership()
        self.fx.setUp()
        self.addCleanup(self.fx.doCleanups)
        online, _ = self.fx.fx.prepare("USD", 2)
        online.db_set("custom_split_balance", None)
        online.items[0].db_set("ury_held", 0)
        online = frappe.get_doc("POS Invoice", online.name)
        frappe.get_doc(dict(doctype="URY Table", name="T-1", branch=online.branch)).db_insert()
        frappe.db.set_value("POS Profile", online.pos_profile, {
            "custom_offline_collision_policy": "Auto Split Check", "ury_offline_capture": 1,
        })
        rule = dict(charge_mode="Fixed Amount", fixed_amount=20, account_head="Service", description="Service")
        self.enterContext(patch.object(pricing_actions, "match_service_charge_rule", return_value=rule))
        self.sync(online, self.payload(online), native_service=True)
        online.db_set("restaurant_table", "T-1")
        replay = frappe.copy_doc(online)
        replay.name = None
        replay.set("items", [])
        replay.set("taxes", [])
        captured = frappe.utils.now_datetime()
        with patch.object(order, "_offline_capture_time", return_value=captured):
            self.sync(replay, [dict(item="Tea", qty=1)], native_service=True, invoice=None, table="T-1",
                      client_order_id="f9c2dead-beef-4444-8888-111122223333", captured_at=captured)
        self.assertEqual(replay.reload().custom_split_from, online.name)
        self.assertEqual(self.service_fee(replay), 20)
        return online, replay

    def test_pre_upgrade_collision_allows_independent_rounds(self):
        online, replay = self.offline_collision()
        replay.db_set("custom_offline_fee_family", None)
        self.assertTrue(replay.ury_client_order_id and replay.custom_offline_conflict and replay.custom_split_group)
        for check in (online, replay):
            with self.subTest(check=check.name):
                rows = [dict(name=row.name, item=row.item_code, qty=row.qty) for row in check.items]
                self.sync(check, [*rows, dict(item="Juice", qty=1)], native_service=True)
                self.assertEqual(self.service_fee(check), 20)
                self.assertEqual(check.reload().items[-1].item_code, "Juice")

    def test_manual_split_preserves_pre_upgrade_collision_family(self):
        from ury.ury_pos.split_balances import allocate_split_balances, service_fee_family_members

        online, source = self.offline_collision()
        source.db_set("custom_offline_fee_family", None)
        self.sync(source, [dict(item="Tea", qty=1), dict(item="Juice", qty=1)], native_service=True)
        source.reload()
        persist = self.fx.fx.persist

        def validated_save(doc):
            doc._doc_before_save = frappe.get_doc("POS Invoice", doc.name)
            doc.validate_set_only_once()
            persist(doc)

        with patch.object(self.fx.fx, "persist", validated_save):
            child = self.fx.split(source, [source.items[-1]])
        self.assertIsNone(source.reload().custom_offline_fee_family)
        self.assertEqual(child.custom_offline_fee_family, source.ury_client_order_id)
        for check in (source, child):
            members = service_fee_family_members(check, {"custom_split_group": source.custom_split_group}, ["name"])
            self.assertEqual({member.name for member in members}, {source.name, child.name})
            self.sync(check, [dict(name=row.name, item=row.item_code, qty=2) for row in check.items],
                      native_service=True)
            check.reload()
            balances = allocate_split_balances(check, {check.items[0].name: 1}, 2, 2)
            self.assertEqual([part["service_share"] for part in balances], [0.25, 0.25])
        self.assertEqual([self.service_fee(doc) for doc in (online, source, child)], [20, 10, 10])

    def test_offline_collision_preserves_independent_fixed_fees(self):
        online, _ = self.offline_collision()
        self.sync(online, [dict(name=row.name, item=row.item_code, qty=row.qty + 1) for row in online.items],
                  native_service=True)
        self.assertEqual(self.service_fee(online), 20)

    def test_legacy_penny_after_sibling_goes_to_zero(self):
        a, b = self.split(service_mode="Fixed Amount", fixed_amount=20.01, two_items_each=True,
                          item_rates=(200, 100, 0, 100))
        self.assertLess(a.name, b.name)
        self.assertEqual([self.service_fee(doc) for doc in (a, b)], [10, 10.01])
        for doc in (a, b):
            self.omit_snapshot_fields(doc, "service_allocation", "service_ranges")
        self.keep_line(a, 1)
        self.assertEqual(self.service_fee(a), 0)
        self.keep_line(b, 0)
        self.sync(a, self.payload(a), tea_rate=50, native_service=True)
        self.assertEqual([self.service_fee(doc) for doc in (a, b)], [10, 10.01])

    def test_legacy_nonbinding_fractional_minimum(self):
        check, sibling = self.split(service_mode="Percentage", minimum=20.01)
        self.omit_snapshot_fields(check, "service_allocation", "service_ranges")
        self.omit_snapshot_fields(sibling, "service_share")
        self.sync(check, self.payload(check), tea_rate=900, native_service=True)
        self.assertEqual(check.net_total, 1000)
        self.assertEqual(self.service_fee(check), 100)

    def test_legacy_line_comp_label_with_client_key(self):
        check, _ = self.split(rate=0)
        row = check.items[0]
        row.update(dict(reservation_line_key=None, custom_is_complimentary=1, price_list_rate=100))
        self.fx.fx.persist(check)
        item = dict(item=row.item_code, qty=row.qty, reservation_line_key="client-key")
        for payload in ([dict(item, qty=row.qty + 1)], [item, dict(item="Tea", qty=1)]):
            with self.assertRaisesRegex(frappe.ValidationError, "COMP-CHECK-LOCKED"):
                self.sync(check.reload(), payload)
        self.sync(check.reload(), [item], guest_label="Pat")
        check.reload()
        self.assertEqual((check.custom_guest_label, check.items[0].rate), ("Pat", 0))

    def restore_service_after_free_line(self, mode):
        checks = self.split(service_mode=mode, minimum=20.01, fixed_amount=20.01,
                            two_items_each=True, item_rates=(100, 100, 0, 0))
        check = next(check for check in checks if self.service_fee(check) == 10.01)
        self.keep_line(check, 1)
        self.assertEqual(self.service_fee(check), 0)
        self.sync(check, self.payload(check), tea_rate=50, native_service=True)
        self.assertEqual(self.service_fee(check), 10.01)

    def test_restore_fixed_charge_after_free_line(self):
        self.restore_service_after_free_line("Fixed Amount")

    def test_restore_minimum_after_free_line(self):
        self.restore_service_after_free_line("Percentage")

    def test_rate_change_with_explicit_sibling_share(self):
        root, child = self.split(service_mode="Percentage", service_rate=5, minimum=20)
        self.legacy_round(child, 200)
        self.assertEqual(sum(t.tax_amount for t in child.taxes if t.custom_pos_charge_kind == "Service Charge"), 15)
        self.assertEqual(json.loads(root.custom_split_balance)["service_share"], 0.5)
        self.service_rule["rate"] = 2
        self.keep_line(child, 0, 129.80)
        self.assert_native_service(child, 10, 1.80)
        self.assertEqual(json.loads(child.custom_split_balance)["service_share"], 0.5)

    def test_rate_change_without_proven_share_locks_removal(self):
        root, child = self.split(service_mode="Percentage", service_rate=5, minimum=20)
        self.legacy_round(child, 200)
        self.legacy_round(root, 200)
        self.service_rule["rate"] = 2
        with self.assertRaisesRegex(frappe.ValidationError, "POS-SPLIT-ALLOCATION-LOCKED"):
            self.keep_line(child, 0)

    def test_legacy_discarded_sibling(self):
        root, child = self.split(service_mode="Percentage", service_rate=5, minimum=20)
        self.legacy_round(child, 10)
        # Model a sibling already discarded on a legacy site.
        root.db_set('docstatus', 2)
        self.keep_line(child, 0, 129.80)
        self.assert_native_service(child, 10, 1.80)
        self.assertEqual(json.loads(child.custom_split_balance)["service_share"], 0.5)

    def test_legacy_unknown_floor_blocks_removal(self):
        root, child = self.split(service_mode="Percentage", service_rate=5, minimum=20)
        self.legacy_round(child, 500)
        self.legacy_round(root, 200)
        with self.assertRaisesRegex(frappe.ValidationError, "POS-SPLIT-ALLOCATION-LOCKED"):
            self.keep_line(child, 0)

    def test_legacy_unknown_floor_above_minimum(self):
        root, child = self.split(service_mode="Percentage", service_rate=5, minimum=20)
        self.legacy_round(child, 500)
        self.legacy_round(root, 200)
        self.keep_line(child, 1, 619.50)
        self.assert_native_service(child, 25, 4.50)
        self.assertNotIn("service_share", json.loads(child.custom_split_balance))

    def merge_seat_name(self, label):
        root, child = self.split(names='{"1":"Jo","2":"Grace"}')
        row = child.items[0]
        self.sync(child, [dict(name=row.name, item=row.item_code, qty=1, custom_seat_no=2)],
                  seat_names={"2": label, "3": "Sam"})
        self.assertEqual(child.reload().items[0].custom_seat_no, 2)
        merged = self.fx.fx.merge(root.reload(), child)
        self.assertEqual(json.loads(merged.custom_seat_names),
                         {"1": "Jo", "3": "Sam", **({"2": label} if label else {})})

    def test_merge_unnamed_overlapping_seat(self):
        root, child = self.split(names='{"1":"Jo"}')
        for check in (root, child):
            check.items[0].db_set("custom_seat_no", 1)
        child.db_set("custom_seat_names", "{}")
        merged = self.fx.fx.merge(root.reload(), child.reload())
        self.assertEqual(json.loads(merged.custom_seat_names), {"1": "Jo"})

    def test_merge_named_overlapping_seat(self):
        root, child = self.split(names='{"1":"Jo"}')
        for check in (root, child):
            check.items[0].db_set("custom_seat_no", 1)
        child.db_set("custom_seat_names", '{"1":"Ada"}')
        merged = self.fx.fx.merge(root.reload(), child.reload())
        self.assertEqual(json.loads(merged.custom_seat_names), {"1": "Jo"})

    def test_merge_renamed_seat(self):
        self.merge_seat_name("Ada")

    def test_merge_cleared_seat(self):
        self.merge_seat_name("")

    def test_legacy_submitted_zero_net_sibling(self):
        root, child = self.split(service_mode="Percentage", service_rate=5, minimum=20)
        self.legacy_round(child, 200)
        with order._split_discount_pricing(root, None):
            root.apply_discount_on = "Net Total"
            root.additional_discount_percentage = 100
            root.calculate_taxes_and_totals()
        self.fx.fx.persist(root)
        self.assertEqual(root.reload().net_total, 0)
        root.db_set("docstatus", 1)
        self.keep_line(child, 0, 129.80)
        self.assert_native_service(child, 10, 1.80)

    def test_legacy_three_check_complement(self):
        root, child = self.split(service_mode="Percentage", service_rate=5, minimum=20)
        self.legacy_round(child, 200)
        self.sync(root, self.payload(root), tea_rate=100, native_service=True)
        root.reload()
        third = self.fx.split(root, [root.items[1]])
        for sibling in (root, third):
            self.assertEqual(json.loads(sibling.custom_split_balance)["service_share"], 0.25)
        self.keep_line(child, 0, 129.80)
        self.assert_native_service(child, 10, 1.80)

    def test_add_check_preserves_zero_residual(self):
        from ury.ury_pos import pricing_actions

        with patch.object(pricing_actions, "match_service_charge_rule", return_value=None):
            root, paid = self.split(two_items_each=True, item_rates=(0, 100, 0, 100))
            self.assertEqual([json.loads(doc.custom_split_balance)["service_share"]
                              for doc in (root, paid)], [0, 1])
            self.omit_snapshot_fields(root, "service_share", "service_ranges", "service_allocation")
            self.other_check.db_set("custom_split_balance", None)
            merged = self.fx.fx.merge(paid, self.other_check)
            self.assertEqual(json.loads(merged.custom_split_balance)["service_share"], 2)
            root = frappe.get_doc("POS Invoice", root.name)
            child = self.fx.split(root, [root.items[0]])
            self.assertEqual([json.loads(doc.reload().custom_split_balance)["service_share"]
                              for doc in (root, child)], [0, 0])

    def manager_adjustment(self, action, fee, edited_fee, **options):
        from ury.ury_pos import pricing_actions

        root, sibling = self.split(service_mode="Fixed Amount", fixed_amount=20)
        self.assertEqual([self.service_fee(doc) for doc in (root, sibling)], [10, 10])
        check = frappe.get_doc("POS Invoice", root.name)
        original = json.loads(check.custom_split_balance)
        check.set_paid_amount = check.set_outstanding_amount = Mock()
        check.save = lambda: self.fx.fx.persist(check)
        profile = frappe.get_doc("POS Profile", check.pos_profile)
        with patch.multiple(pricing_actions,
                            _load_invoice_and_profile=lambda *a, **kw: (check, profile),
                            authorize_or_perform=lambda **kw: dict(reason="Guest", reason_note="",
                                                                  via_pin=False, approver="Administrator")):
            if action == "restore":
                waived = pricing_actions.adjust_service_charge(check.name, action="waive")
                self.assertEqual(waived["service_charge_amount"], 0)
            result = pricing_actions.adjust_service_charge(check.name, action=action, **options)
        self.assertEqual(result["service_charge_amount"], fee)
        self.assertEqual(result["service_charge_tax_amount"], round(fee * .18, 2))
        self.assertEqual(result["grand_total"], round((100 + fee) * 1.18, 2))

        def assert_balance(doc, net, charge):
            self.assertEqual(json.loads(doc.custom_split_balance)["service_share"], .5)
            self.assertEqual(sum(t.tax_amount for t in doc.taxes
                                 if t.custom_pos_charge_kind == "Service Charge"), charge)
            self.assertEqual(sum(t.tax_amount for t in doc.taxes
                                 if t.custom_pos_charge_kind == "Service Charge Tax"), round(charge * .18, 2))
            self.assertEqual(doc.grand_total, round((net + charge) * 1.18, 2))

        check = frappe.get_doc("POS Invoice", check.name)
        adjusted = json.loads(check.custom_split_balance)
        self.assertEqual(adjusted["items"], original["items"])
        self.assertEqual(adjusted["taxes"][0], original["taxes"][0])
        self.assertEqual([d for d in adjusted["details"] if d["tax"] == 0],
                         [d for d in original["details"] if d["tax"] == 0])
        self.assertEqual(adjusted.get("service_allocation"),
                         {"total": 2 * fee, "amount": fee} if action == "restore" or "new_amount" in options else None)
        assert_balance(check, 100, fee)
        self.sync(check, self.payload(check), native_service=True)
        assert_balance(check.reload(), 115, edited_fee)
        self.assertEqual(self.service_fee(sibling), 10)

    def test_manager_waives_split_fee(self):
        self.manager_adjustment("waive", 0, 0)

    def test_manager_changes_split_fixed_fee(self):
        self.manager_adjustment("change", 6, 6, new_amount=12)

    def test_manager_changes_split_percentage(self):
        self.manager_adjustment("change", 4, 4.6, new_rate=4)

    def test_manager_restores_split_fee(self):
        self.manager_adjustment("restore", 10, 10)

    def test_negative_legacy_residual_locks_resplit(self):
        root, sibling = self.split(two_items_each=True)
        third = self.fx.split(sibling, [sibling.items[0]])
        for doc in (sibling, third):
            snapshot = json.loads(doc.reload().custom_split_balance)
            snapshot["service_share"] = .6
            doc.db_set("custom_split_balance", json.dumps(snapshot))
        self.omit_snapshot_fields(root, "service_share", "service_ranges", "service_allocation")
        root = frappe.get_doc("POS Invoice", root.name)
        with self.assertRaisesRegex(frappe.ValidationError, "POS-SPLIT-ALLOCATION-LOCKED"):
            self.fx.split(root, [root.items[0]])

    def adjust_reloaded(self, check, action, limit=None, **options):
        from ury.ury_pos import pricing_actions

        doc = frappe.get_doc("POS Invoice", check.name)
        profile = frappe.get_doc("POS Profile", doc.pos_profile)
        doc.set_paid_amount = doc.set_outstanding_amount = Mock()
        doc.save = lambda: self.fx.fx.persist(doc)

        def authorize(**kw):
            if limit is not None:
                self.assertLessEqual(kw["amount"], limit)
                self.assertEqual(kw["amount"], 6)
            return dict(reason="Guest", reason_note="", approver="Manager", via_pin=False)

        with patch.multiple(pricing_actions, _load_invoice_and_profile=lambda *a, **kw: (doc, profile),
                            authorize_or_perform=authorize):
            return pricing_actions.adjust_service_charge(doc.name, action=action, **options)

    def test_waiver_recalculates_cash_rounding(self):
        docs = self.split(service_mode="Fixed Amount", fixed_amount=20.01)
        check = next(doc for doc in docs if self.service_fee(doc) == 10.01)
        frappe.db.set_value("Currency", check.currency, "smallest_currency_fraction_value", .05)
        snap = json.loads(check.custom_split_balance)
        fields = {}
        for prefix in ("", "base_"):
            self.assertEqual(snap["header"][prefix + "grand_total"], 129.81)
            fields.update({prefix + "rounded_total": 129.80, prefix + "rounding_adjustment": -.01})
        snap["header"].update(fields)
        check.db_set(dict(fields, custom_split_balance=json.dumps(snap)))
        self.adjust_reloaded(check, "waive")
        check.reload()
        for prefix in ("", "base_"):
            self.assertEqual(tuple(check.get(prefix + key) for key in
                                   ("grand_total", "rounded_total", "rounding_adjustment")), (118, 118, 0))

    def test_restore_legacy_odd_cent_after_waiver(self):
        docs = self.split(service_mode="Fixed Amount", fixed_amount=20.01)
        check = next(doc for doc in docs if self.service_fee(doc) == 10.01)
        self.omit_snapshot_fields(check, "service_ranges")
        snap = json.loads(check.custom_split_balance)
        self.assertEqual(snap["service_share"], .5)
        self.assertEqual(snap["service_allocation"], dict(total=20.01, amount=10.01))
        self.adjust_reloaded(check, "waive")
        self.assertEqual(self.service_fee(check), 0)
        self.adjust_reloaded(check, "restore")
        self.assertEqual(self.service_fee(check), 10.01)

    def legacy_half_checks(self):
        checks = self.split(service_mode="Fixed Amount", fixed_amount=20.01, two_items_each=True)
        smaller, larger = sorted(checks, key=self.service_fee)
        self.assertEqual([self.service_fee(check) for check in (smaller, larger)], [10, 10.01])
        for check in checks:
            self.omit_snapshot_fields(check, "service_ranges")
        return frappe.get_doc("POS Invoice", larger.name), frappe.get_doc("POS Invoice", smaller.name)

    def resplit_adjusted_half(self, action, **options):
        half, _ = self.legacy_half_checks()
        self.adjust_reloaded(half, action, **options)
        half = frappe.get_doc("POS Invoice", half.name)
        child = self.fx.split(half, [half.items[0]])
        self.service_rule["fixed_amount"] = 20.03
        for check in (half, child):
            with self.assertRaisesRegex(frappe.ValidationError, "POS-SPLIT-ALLOCATION-LOCKED"):
                self.adjust_reloaded(check, "restore")
        self.service_rule["fixed_amount"] = 20.01
        for check in (half, child):
            self.adjust_reloaded(check, "restore")
        self.assertEqual(sorted(map(self.service_fee, (half, child))), [5, 5.01])

    def test_resplit_legacy_waived_allocation(self):
        self.resplit_adjusted_half("waive")

    def test_resplit_legacy_overridden_allocation(self):
        self.resplit_adjusted_half("change", new_amount=12)

    def adjusted_merge_parts(self, action="waive", **options):
        half, smaller = self.legacy_half_checks()
        quarter = self.fx.split(smaller, [smaller.items[0]])
        self.assertEqual(self.service_fee(quarter), 5)
        for doc in (half, quarter):
            self.adjust_reloaded(doc, action, **options)
        return frappe.get_doc("POS Invoice", half.name), frappe.get_doc("POS Invoice", quarter.name)

    def test_restore_legacy_half_merged_with_whole_check(self):
        half, _ = self.legacy_half_checks()
        whole = self.independent_fixed_fee_check(half, 20.01)
        merged = self.fx.fx.merge(half, whole)
        snapshot = json.loads(merged.custom_split_balance)
        self.assertEqual(snapshot["service_share"], 1.5)
        self.assertIsNone(snapshot.get("service_ranges"))
        self.adjust_reloaded(merged, "waive")
        self.assertEqual(self.service_fee(merged), 0)
        self.service_rule["fixed_amount"] = 20.03
        with self.assertRaisesRegex(frappe.ValidationError, "POS-SPLIT-ALLOCATION-LOCKED"):
            self.adjust_reloaded(merged, "restore")
        self.service_rule["fixed_amount"] = 20.01
        self.adjust_reloaded(merged, "restore")
        self.assertEqual(self.service_fee(merged), 30.02)

    def test_merge_legacy_waived_allocations(self):
        half, quarter = self.adjusted_merge_parts()
        merged = self.fx.fx.merge(half, quarter)
        self.adjust_reloaded(merged, "restore")
        self.assertEqual(self.service_fee(merged), 15.01)

    def test_merge_legacy_identical_overrides(self):
        half, quarter = self.adjusted_merge_parts("change", new_amount=12)
        merged = self.fx.fx.merge(half, quarter)
        self.assertEqual(self.service_fee(merged), 9)
        self.adjust_reloaded(merged, "restore")
        self.assertEqual(self.service_fee(merged), 15.01)

    def test_merge_legacy_missing_original_allocation(self):
        half, quarter = self.adjusted_merge_parts()
        self.omit_snapshot_fields(quarter, "original_service_allocation")
        merged = self.fx.fx.merge(half, frappe.get_doc("POS Invoice", quarter.name))
        self.assertNotIn("original_service_allocation", json.loads(merged.custom_split_balance))

    def test_merge_legacy_incompatible_original_allocation(self):
        half, quarter = self.adjusted_merge_parts()
        snapshot = json.loads(quarter.custom_split_balance)
        snapshot["original_service_allocation"]["basis"]["rate"] += 1
        quarter.db_set("custom_split_balance", json.dumps(snapshot))
        merged = self.fx.fx.merge(half, frappe.get_doc("POS Invoice", quarter.name))
        self.assertNotIn("original_service_allocation", json.loads(merged.custom_split_balance))

    def test_residual_requires_proven_exhaustion(self):
        from ury.ury_pos.pricing_actions import recover_legacy_service_share

        root, sibling = self.split(two_items_each=True)
        third = self.fx.split(sibling, [sibling.items[0]])
        self.omit_snapshot_fields(root, "service_share", "service_ranges", "service_allocation")
        for shares in ((1 / 3, 2 / 3), (0, 1), (.5, .5000000005)):
            for doc, share in zip((sibling, third), shares, strict=True):
                snapshot = json.loads(doc.reload().custom_split_balance)
                snapshot.pop("service_ranges", None)
                snapshot["service_share"] = share
                doc.db_set("custom_split_balance", json.dumps(snapshot))
            if sum(shares) == 1:
                self.assertEqual(recover_legacy_service_share(root, json.loads(root.custom_split_balance)), 0)
            else:
                root = frappe.get_doc("POS Invoice", root.name)
                self.assertIsNone(recover_legacy_service_share(root, json.loads(root.custom_split_balance)))
                with self.assertRaisesRegex(frappe.ValidationError, "POS-SPLIT-ALLOCATION-LOCKED"):
                    self.fx.split(root, [root.items[0]])

    def test_fixed_override_uses_allocated_approval_amount(self):
        check, _ = self.split(service_mode="Fixed Amount", fixed_amount=20)
        self.assertEqual(self.service_fee(check), 10)
        self.adjust_reloaded(check, "change", limit=8, new_amount=12)
        self.assertEqual(self.service_fee(check), 6)
