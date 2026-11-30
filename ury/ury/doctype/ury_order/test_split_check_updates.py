"""Check updates must retain the previous allocation when both siblings order more."""
import unittest
from unittest.mock import Mock

from ury.ury.doctype.ury_order import test_pos_pr9_r18 as r18
from ury.ury_pos import split_balances


class TestSplitCheckUpdates(unittest.TestCase):
    def test_add_to_both_siblings_then_merge(self):
        fx = r18.TestIssuedOwnership()
        fx.setUp()
        self.addCleanup(fx.doCleanups)
        root, _ = fx.fx.prepare("USD", 2)
        root = fx.configure(root, 2, [dict(item_code="Fish"), dict(item_code="Bread")])
        child = fx.split(root, [root.items[1]])
        for check in (child, root):
            self.assertTrue(check.custom_split_balance)
            check.set_paid_amount = check.set_outstanding_amount = Mock()
            previous = list(check.items)
            check.append("items", dict(item_code="Tea", qty=1, rate=15, price_list_rate=15,
                                       conversion_factor=1))
            split_balances.refresh_order_balance(check, previous, 2, 2)
            check.calculate_taxes_and_totals()
            self.assertEqual([row.amount for row in check.items], [100, 15])
            self.assertEqual(check.grand_total, 115)
            fx.fx.persist(check)
        self.assertEqual(fx.fx.merge(root.reload(), child.reload()).grand_total, 230)


from ury.ury.api.test_ury_kot_notes import OrderingCases


class TestSyncSeatNames(OrderingCases, unittest.TestCase):
    def test_sync_trims_names_and_drops_blank_seats(self):
        import json

        self.order.sync_order(
            items=[{"item": "Fish", "qty": 1}], cashier=None, owner=None, mode_of_payment="Cash",
            customer="Walk-in", no_of_pax=2, last_invoice=None, waiter="waiter@example.com",
            pos_profile="POS A", order_type="Dine In", seat_names={"1": " Grace ", "2": " "},
        )
        self.assertEqual(json.loads(self.invoice.custom_seat_names), {"1": "Grace"})
