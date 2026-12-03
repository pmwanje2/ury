"""Covers and guest identity at the split API boundary."""
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from ury.ury.doctype.ury_order import test_split_bill_release as fixtures


class SplitCovers(unittest.TestCase):
    def setUp(self):
        harness = fixtures.TestSplitBillAndPrintRelease()
        harness.load_print_api = False
        harness.setUp()
        self.addCleanup(harness.doCleanups)
        self.h = harness
        self.order = harness.order

    def invoice(self, pax, quantities=(6,), seats=(0,)):
        rows = [fixtures.Row(name=str(i), item_code="FOOD", item_name="Food", qty=qty,
                             custom_seat_no=seat)
                for i, (qty, seat) in enumerate(zip(quantities, seats, strict=True))]
        doc = self.h._invoice(items=rows)
        doc.no_of_pax = pax
        doc.flags = SimpleNamespace()
        self.h._wire_invoice(doc)
        child = self.h.framework.new_doc.return_value
        child.items = []
        child.flags = SimpleNamespace()
        return doc, child

    def test_equal_split(self):
        for pax, count, expected in [(1, 2, [1,0]), (4,2,[2,2]), (5,3,[2,2,1]), (2,3,[1,1,0])]:
            with self.subTest(pax=pax, count=count):
                doc, child = self.invoice(pax)
                result = self.order.split_check_multi(doc.name, mode="even", split_count=count)
                self.assertEqual(result["covers"], {"source": expected[0], "new":expected[1:]})
                self.assertEqual(doc.no_of_pax, expected[0])
                self.assertEqual(child.no_of_pax, expected[-1])

    def test_seatless_move(self):
        doc, child = self.invoice(1)
        self.order.split_bill(doc.name, [{"name":"0","qty":1}])
        self.assertEqual((doc.no_of_pax, child.no_of_pax), (1,0))

    def test_by_seat(self):
        doc, child = self.invoice(3, (1,1,1), (1,2,2))
        result = self.order.split_check_multi(doc.name, mode="by_seat")
        self.assertEqual(result["covers"], {"source":2,"new":[1]})

    def test_explicit_covers_bound_to_approval(self):
        doc, child = self.invoice(3)
        with patch.object(self.order, "_pa_authorize_or_perform") as authorize:
            self.order.split_bill(doc.name, [{"name":"0","qty":1}], covers=2, approval_token="TOKEN")
        self.assertEqual(authorize.call_args.kwargs["claim"]["covers"], 2)
        self.assertEqual((doc.no_of_pax, child.no_of_pax), (1,2))

    def test_invalid_covers(self):
        doc, _ = self.invoice(2)
        for covers in [[3], [-1], [1.5], [1, 1]]:
            with self.subTest(covers=covers), self.assertRaisesRegex(ValueError, "SPLIT-COVERS-INVALID"):
                self.order.split_check_multi(doc.name, mode="even", split_count=2, covers=covers)

    def test_malformed_split_metadata(self):
        for field, message in (("covers", "SPLIT-COVERS-INVALID"), ("guest_labels", "guest label")):
            doc, _ = self.invoice(2)
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, message):
                self.order.split_check_multi(doc.name, mode="even", split_count=2, **{field:"[invalid"})

    def test_exhausted_manual_share(self):
        doc, _ = self.invoice(1, (1, 1), (0, 0))
        self.h.framework.db.get_value.side_effect = lambda *a: 1
        for parts in (["1/3"]*3, ["2/3"]*2):
            with self.subTest(parts=parts), self.assertRaisesRegex(ValueError, "SPLIT-SHARE-INVALID"):
                self.order._plan_split_checks(doc, [[{"name":"0","share":p}] for p in parts], "manual", None)

    def test_guest_label(self):
        doc, child = self.invoice(2)
        self.order.split_check_multi(doc.name, mode="even", split_count=2, guest_labels=["Grace"])
        self.assertEqual(child.custom_guest_label, "Grace")

    def test_invalid_guest_labels(self):
        doc, _ = self.invoice(2)
        with self.assertRaises(ValueError):
            self.order.split_check_multi(doc.name, mode="even", split_count=2, guest_labels=[])
        with self.assertRaisesRegex(ValueError, "GUEST-LABEL-TOO-LONG"):
            self.order.split_check_multi(doc.name, mode="even", split_count=2, guest_labels=["a"*41])

    def test_modifier_inherits_exact_fraction(self):
        from fractions import Fraction
        doc, _ = self.invoice(1, (1, 2), (0, 0))
        doc.items[1].custom_parent_line_key = "0"
        self.h.framework.db.get_value.side_effect = lambda *args: 1
        plans, shares = self.order._plan_split_checks(doc, None, "even", 3)
        self.assertEqual([part["0"] for part in plans], [.3333,.3333])
        self.assertEqual(shares, [{"0":Fraction(1,3),"1":Fraction(1,3)},{"0":Fraction(1,2),"1":Fraction(1,2)}])

    def test_merge_independent_and_legacy_group(self):
        from ury.ury.doctype.ury_order import test_merged_bill_integrity as merge

        h = merge.TestAddCheck()
        h.setUp()
        self.addCleanup(h.doCleanups)
        h.destination.no_of_pax = 3
        h.source.no_of_pax = 2
        h.source.custom_split_group = "legacy"
        sibling = merge.Check("sibling", items=[], custom_split_group="legacy", no_of_pax=4,
                              custom_split_balance='{"covers_conserved":1}')
        h.source.no_of_pax = 4
        with patch.object(h.order, "_prepare_split_consolidation", return_value=(None,None,{})):
            h.consolidate(h.source, sibling)
        self.assertEqual(h.destination.no_of_pax, 7)

    def test_service_charge_uses_group_headcount(self):
        from ury.ury_pos import test_pricing_privileged_actions as pricing_tests

        h = pricing_tests.TestPricingPrivilegedActions()
        h.setUp()
        self.addCleanup(h.doCleanups)
        pricing, _ = h._import_pricing_actions()
        h.invoice.no_of_pax = 0
        h.invoice.flags.ury_group_covers = 4
        rule = {"min_pax":4, "order_type":"*"}
        with patch.object(pricing, "resolve_service_charge_rules", return_value=[rule]):
            self.assertEqual(pricing.match_service_charge_rule(h.invoice, None), rule)

    def test_edited_legacy_pair_keeps_one_headcount(self):
        from ury.ury_pos import test_pricing_privileged_actions as pricing_tests

        h = pricing_tests.TestPricingPrivilegedActions()
        h.setUp()
        self.addCleanup(h.doCleanups)
        pricing, _ = h._import_pricing_actions()
        h.invoice.update(no_of_pax=4, custom_split_group="group", custom_split_balance='{"covers_conserved":1}')
        siblings = [h.invoice, pricing_tests.FakeDict(no_of_pax=4, custom_split_balance="{}")]
        with patch.object(pricing, "resolve_service_charge_rules", return_value=[{"min_pax":8,"order_type":"*"}]), patch.object(pricing.frappe, "get_all", return_value=siblings):
            self.assertIsNone(pricing.match_service_charge_rule(h.invoice, None))

    def test_zero_disposables_and_ordinary_cover_validation(self):
        from ury.ury_pos import test_pos_return as returns

        h = returns.TestPOSReturnAndRefund()
        h.setUp()
        self.addCleanup(h.doCleanups)
        doc, _ = self.invoice(0)
        doc.order_type = "Dine In"
        doc.get_doc_before_save = lambda: None
        doc.custom_split_group = "group"
        disposable = fixtures.Row(item="NAPKIN", item_name="Napkin", qty=1)
        item = SimpleNamespace(item_code="NAPKIN", item_name="Napkin", description="", stock_uom="Nos")
        profile = {"table_disposables":[disposable]}
        with patch.object(h.inv_hook.frappe, "get_cached_doc", side_effect=lambda dt, name: profile if dt=="POS Profile" else item), patch.object(h.inv_hook.frappe, "get_all", return_value=[]):
            h.inv_hook.apply_disposable_items(doc)
            self.assertFalse(any(row.get("is_disposable") for row in doc.items))
        doc.custom_split_group = None
        doc.pos_profile = None
        with self.assertRaises(h.h.frappe.ValidationError):
            h.inv_hook.validate_configured_covers(doc)


class SyncSplitCovers(unittest.TestCase):
    def test_sync_preserves_zero(self):
        from ury.ury.api import test_ury_kot_notes as kitchen

        h = kitchen.TestStaffKOTNotes()
        h.setUp()
        self.addCleanup(h.doCleanups)
        h.seed()
        h.invoice.no_of_pax = 0
        h.invoice.custom_split_group = "group"
        h.order.sync_order(items=[{"item":"Fish","item_name":"Fish","qty":1}], cashier=None, owner=None,
                           mode_of_payment="Cash", customer="Walk-in", no_of_pax=0, last_invoice=None,
                           waiter="waiter@example.com", pos_profile="POS A", order_type="Take Away")
        self.assertEqual(h.invoice.no_of_pax, 0)
