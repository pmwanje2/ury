"""Settlement must expose v16's staged allocations to Before Validate hooks."""
import unittest
from contextlib import nullcontext
from unittest.mock import Mock, patch

import frappe
from erpnext.controllers import taxes_and_totals
from ury.ury.doctype.ury_order import ury_order as order


class Invoice(frappe._dict):
    def append(self, field, values):
        row = frappe._dict(values)
        row.set_new_name = Mock()
        self[field].append(row)
        return row

    def set(self, field, value):
        self[field] = value

    def set_name_in_children(self):
        for row in self.taxes:
            if not row.name:
                row.name = f"{self.name}-vat"

    def calculate_taxes_and_totals(self):
        self.item_wise_tax_details = []
        self.update_item_wise_tax_details = True
        self._item_wise_tax_details = [
            frappe._dict(item=item, tax=self.taxes[0], amount=amount, rate=18, taxable_amount=net)
            for item, amount, net in zip(self["items"], (5400, 1800), (30000, 10000), strict=True)
        ]


class TestSettlementItemTaxes(unittest.TestCase):
    def bill(self, name, new_tax=False, recalculate=False):
        items = [frappe._dict(name=f"{name}-{code}", item_code=code, item_tax_rate='{"VAT - THI": 18}')
                 for code in ("English Breakfast", "Americano")]
        tax = frappe._dict(name=None if new_tax else f"{name}-vat", base_tax_amount_after_discount_amount=7200)
        doc = Invoice(name=name, pos_profile="Till", company="Hotel", docstatus=0, items=items, taxes=[tax],
                      rounded_total=47200, grand_total=47200, paid_amount=47200, payments=[], flags=frappe._dict(),
                      meta=Mock(), set_paid_amount=Mock(), set_outstanding_amount=Mock())

        def save(**kwargs):
            def check_details():
                rows = doc.item_wise_tax_details
                self.assertEqual([(r.tax_row, r.item_row, r.amount) for r in rows],
                                 [(f"{name}-vat", items[0].name, 5400), (f"{name}-vat", items[1].name, 1800)])
                self.assertEqual(tax.name, rows[0].tax_row)
                self.assertEqual(sum(r.amount for r in rows), tax.base_tax_amount_after_discount_amount)

            check_details()  # SiteOps Before Validate consumes the public child table here.
            if recalculate:
                doc.calculate_taxes_and_totals()
            with patch.object(taxes_and_totals, "bulk_insert") as insert:
                taxes_and_totals.process_item_wise_tax_details(doc)
                self.assertEqual(insert.call_count, int(recalculate))
            check_details()
            self.assertFalse(doc.update_item_wise_tax_details)

        doc.save = Mock(side_effect=save)
        return doc

    def settle(self, doc, target=None):
        framework = self.enterContext(patch.object(order, "frappe"))
        framework._dict = frappe._dict
        framework.ValidationError = ValueError
        framework.utils.cint.side_effect = int
        framework.db.get_value.return_value = 0
        framework.get_cached_doc.return_value = frappe._dict(company="Hotel", currency="UGX")
        framework.get_doc.return_value = target
        if target:
            doc.custom_merged_pos_invoice = target.name
        for method in ("_lock_settlement_customer", "_set_settlement_customer", "_check_held_before_settlement",
                       "_sync_service_charge", "sync_charged_tip", "_validate_confirmed_phone_payments",
                       "_enforce_on_account"):
            self.enterContext(patch.object(order, method, return_value=None))
        self.enterContext(patch.object(order, "get_order_invoice", return_value=doc))
        self.enterContext(patch.object(order, "_tax_mod"))
        self.enterContext(patch.object(order, "with_currency_precision", side_effect=lambda d: nullcontext()))
        self.enterContext(patch("ury.ury_pos.guest_check.settling_check", side_effect=lambda d: nullcontext()))
        self.enterContext(patch("ury.ury_pos.room_charge.enforce_room_charge_settlement"))
        self.enterContext(patch.object(order, "prepare_settlement_payments", side_effect=lambda **kw: kw["payments"]))
        self.enterContext(patch.object(order, "_reconcile_settlement_payments", side_effect=lambda d, p: p))
        payments = [{"mode_of_payment": "Cash", "amount": 47200 * (2 if target else 1)}]
        order.make_invoice("Guest", payments, "cashier", "Till", "cashier", invoice=doc.name, submit_invoice=0)
        doc.save.assert_called_once()
        if target:
            target.save.assert_called_once()

    def test_single_invoice_before_validate_and_on_update(self):
        self.settle(self.bill("Breakfast"))

    def test_split_target_new_tax_and_recalculation(self):
        self.settle(self.bill("Breakfast"), self.bill("Coffee", new_tax=True, recalculate=True))
