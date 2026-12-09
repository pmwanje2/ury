"""Accounting regressions using the same persisted fields as POS Invoice."""
import importlib
import json
import unittest
from fractions import Fraction
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from ury.ury.doctype.ury_order import test_split_bill_release as fixtures


class SplitTaxParity(unittest.TestCase):
    def setUp(self):
        harness = fixtures.TestSplitBillAndPrintRelease()
        harness.load_print_api = False
        harness.setUp()
        self.addCleanup(harness.doCleanups)
        split_balances = importlib.import_module("ury.ury_pos.split_balances")
        self.enterContext(patch.object(harness.order, "get_branch_stock_policy",
                                     return_value=SimpleNamespace(reservation_control_enabled=False)))
        self.h = harness
        self.balance = split_balances
        self.enterContext(patch.object(split_balances, "flt", lambda v, p=None: (
            round(float(v or 0), p) if p is not None else float(v or 0)
        )))

    def allocate(self, amounts, nets, native, move, *, cp=0, rate=1, tax_total=None, inclusive=True, shares=None):
        rows = [fixtures.Row(name=str(i), qty=1, item_code="FOOD", conversion_factor=1,
                             amount=a, base_amount=a*rate, net_amount=n, base_net_amount=n*rate)
                for i, (a, n) in enumerate(zip(amounts, nets, strict=True))]
        total = sum(native) / rate if tax_total is None else tax_total
        tax = dict(name="VAT", charge_type="On Net Total", included_in_print_rate=int(inclusive),
                   rate=18, net_amount=sum(nets), tax_amount_after_discount_amount=total,
                   base_tax_amount_after_discount_amount=sum(native))
        doc = fixtures.Doc(items=rows, taxes=[tax], conversion_rate=rate,
                           net_total=sum(nets), base_net_total=sum(nets)*rate,
                           grand_total=sum(nets)+total, base_grand_total=sum(nets)*rate+sum(native),
                           item_wise_tax_details=[dict(tax_row="VAT", item_row=row.name, rate=18,
                                                       amount=d, taxable_amount=row.base_net_amount)
                                                  for row, d in zip(rows, native, strict=True)])
        return self.balance.allocate_split_balances(doc, move, cp, 0, **({"shares": shares} if shares else {}))

    def test_native_inclusive_whole_items(self):
        parts = self.allocate([49000]*2, [41525, 41526], [7475, 7474], {"1": 1})
        for part in parts:
            self.assertEqual(part["header"]["grand_total"], 49000)
            self.assertEqual(part["header"]["base_grand_total"], 49000)

    def test_exclusive_native_ties(self):
        parts = self.allocate([164]*2, [164]*2, [29, 30], {"1": 1}, inclusive=False)
        self.assertEqual([p["details"][0]["amount"] for p in parts], [29, 30])

    def test_invertible_company_currency(self):
        parts = self.allocate([13, 13], [11.02, 11.01], [7326, 7363], {"0": 1}, rate=3700, cp=2, tax_total=3.97)
        for part in parts:
            self.assertEqual((part["header"]["grand_total"], part["header"]["base_grand_total"]), (13, 48100))
        self.assertEqual(parts[1]["details"][0]["amount"], 1.98)

    def test_noninvertible_preserves_row_total(self):
        parts = self.allocate([11, 11], [11, 11], [7399, 7364], {"1": 1}, rate=3700, cp=2)
        self.assertAlmostEqual(sum(p["details"][0]["amount"] for p in parts), 3.99)

    def test_half_inclusive_gross(self):
        parts = self.allocate([49000], [41525], [7475], {"0": .5})
        self.assertEqual([p["header"]["grand_total"] for p in parts], [24500, 24500])

    def test_exact_third_independent_of_stock_quantity(self):
        left, right = self.allocate([98000], [83051], [14949], {"0": .3333}, shares={"0": Fraction(1,3)})
        self.assertEqual(right["header"]["grand_total"], 32666)
        self.assertEqual(right["items"]["0"]["share"], "1/3")
        self.assertEqual(left["items"]["0"]["share"], "2/3")

    def test_legacy_read_repair(self):
        old = dict(items={"a":{"amount":48999,"base_amount":49000}},
                   taxes=[{"tax_amount":7473,"base_tax_amount":7474}],
                   details=[{"amount":7473,"base_amount":7474}], header={"grand_total":48999,"base_grand_total":49000})
        doc = fixtures.Doc(currency="UGX", company_currency="UGX", conversion_rate=1, is_new=lambda:False,
                           get_doc_before_save=lambda:{"custom_split_balance":json.dumps(old)})
        saved = self.balance.get_saved_split_balance(doc)
        for row in [saved["items"]["a"], *saved["taxes"], *saved["details"], saved["header"]]:
            for field in row:
                if field.startswith("base_"):
                    self.assertEqual(row[field], row[field[5:]])

    def restored(self, rule, doctype=None):
        from ury.ury_pos.test_pricing_privileged_actions import FakeDict, FakeDoc
        from unittest.mock import MagicMock
        rows = [FakeDict(name=name, qty=1, item_code=name, conversion_factor=1) for name in ("b","a")]
        doc = FakeDoc({"items": rows, "taxes":[FakeDict(account_head="VAT", doctype=doctype)],
                       "meta":MagicMock(), "set_paid_amount":lambda:None,
                       "set_outstanding_amount":lambda:None})
        snapshot = dict(header={}, items={r.name:dict(qty=1, conversion_factor=1, item_code=r.name) for r in rows},
                        taxes=[dict(rule, account_head="VAT")],
                        details=[dict(item=n,tax=0,rate=18,base_amount=v) for n,v in (("a",30),("b",29))])
        with patch.object(self.balance.frappe, "_dict", FakeDict):
            self.balance.restore_split_balance(doc, snapshot)
        return doc

    def test_settlement_tip_added_after_split_keeps_native_allocations(self):
        from ury.ury_pos.test_pricing_privileged_actions import FakeDict

        doc = self.restored(dict(charge_type="On Net Total", rate=18))
        snapshot = json.loads(doc.custom_split_balance)
        tip = doc.append("taxes", {"custom_pos_charge_kind": "Charged Tip",
                                   "tax_amount_after_discount_amount": 4,
                                   "base_tax_amount_after_discount_amount": 4})
        doc._item_wise_tax_details.extend(
            FakeDict(tax=tip, item=row, amount=amount, rate=0, taxable_amount=0)
            for row, amount in zip(doc["items"], (1, 3), strict=True)
        )
        with patch.object(self.balance.frappe, "_dict", FakeDict):
            self.balance.restore_split_balance(doc, snapshot)
        self.assertEqual([(d.item.name, d.amount) for d in doc._item_wise_tax_details if d.tax is tip],
                         [("b", 1), ("a", 3)])
        self.assertEqual(len(doc._item_wise_tax_details), 4)

    def test_native_inclusive_rule_restored(self):
        doc = self.restored(dict(charge_type="On Net Total", rate=18, included_in_print_rate=1))
        tax = doc["taxes"][0]
        self.assertEqual((tax.charge_type,tax.rate,tax.included_in_print_rate,tax.dont_recompute_tax),
                         ("On Net Total",18,1,0))

    def test_legacy_unknown_rule_restored_as_actual(self):
        tax = self.restored({})["taxes"][0]
        self.assertEqual((tax.charge_type,tax.dont_recompute_tax,tax.included_in_print_rate), ("Actual",1,0))

    def test_efris_reads_tax_breakup_in_item_order(self):
        doc = self.restored(dict(charge_type="On Net Total",rate=18))
        self.assertEqual([(d.item.name,d.amount) for d in doc._item_wise_tax_details], [("b",29),("a",30)])

    def test_resplit_and_merge_preserve_original_share(self):
        def materialize(key, qty, part, item_key="0"):
            row = fixtures.Row(name=key, custom_origin_invoice_item="0", item_code="FOOD", qty=qty,
                               conversion_factor=1, **{k:v for k,v in part["items"][item_key].items() if k!="share"})
            doc = fixtures.Doc(name=key, flags=SimpleNamespace(), items=[row], taxes=[], **part["header"])
            self.balance.set_split_balance(doc, part, [item_key])
            return doc

        left, right = self.allocate([98000], [83051], [14949], {"0":.3333}, shares={"0":Fraction(1,3)})
        remaining = materialize("remaining", .6667, left)
        remaining.taxes = left["taxes"]
        parent, third = self.balance.allocate_split_balances(remaining, {"remaining":.3333}, 0, 0,
                                                             shares={"remaining":Fraction(1,2)})
        self.assertEqual(third["items"]["remaining"]["share"], "1/3")
        checks = [materialize("source", .3334, parent, "remaining"), materialize("right", .3333, right),
                  materialize("third", .3333, third, "remaining")]
        merged, _ = self.balance.combine_split_balances(checks, 0, 0, line_keys={c.name:"0" for c in checks})
        self.assertEqual([doc.grand_total for doc in checks], [32667, 32666, 32667])
        self.assertEqual(merged["header"]["grand_total"], 98000)
        self.assertEqual(merged["header"]["base_grand_total"], 98000)
        self.assertEqual(merged["header"]["net_total"], 83051)
        self.assertEqual(sum(t["tax_amount_after_discount_amount"] for t in merged["taxes"]), 14949)
        self.assertTrue(all(t["charge_type"] == "On Net Total" and t["included_in_print_rate"] for t in merged["taxes"]))
        self.assertNotIn("share", merged["items"]["0"])

    def test_rejected_tax_rule_clears_native_validation_message(self):
        import sys
        validator = MagicMock()
        validator.validate_inclusive_tax.side_effect = self.balance.frappe.ValidationError("Invalid inclusive row")
        with patch.dict(sys.modules, {"erpnext.controllers.accounts_controller": validator}):
            doc = self.restored(dict(charge_type="Actual", included_in_print_rate=1), doctype="Sales Taxes and Charges")
        self.assertEqual(doc["taxes"][0].included_in_print_rate, 0)
        self.balance.frappe.clear_last_message.assert_called_once()

    def test_read_edit_does_not_stamp_covers(self):
        doc = fixtures.Doc(items=[fixtures.Row(name="x", qty=1, net_amount=1)], taxes=[], custom_split_balance="{}")
        saved = dict(items={"x":{}},taxes=[],details=[],header={},service_share=1)
        with patch.object(self.balance, "get_saved_split_balance", return_value=saved):
            rest, _ = self.balance.allocate_split_balances(doc, {}, 0, 0, splitting=False)
        self.assertNotIn("covers_conserved", rest)

    def test_patch_continues_after_corrupt_draft(self):
        from ury.patches.v3_47 import normalize_single_currency_split_balances as repair
        raw = json.dumps(dict(items={}, taxes=[], details=[], header={"grand_total":48999,"base_grand_total":49000}))
        docs = [MagicMock(docstatus=0, custom_split_balance=raw) for _ in range(2)]
        docs[0].save.side_effect = RuntimeError("unrepairable")
        with patch.object(repair, "single_currency_balance", return_value=True), patch.object(repair.frappe, "get_all", return_value=["bad", "good"]), patch.object(repair.frappe, "get_doc", side_effect=docs):
            repair.execute()
        for doc in docs:
            self.assertIs(doc.flags.ignore_validate, True)
            doc.save.assert_called_once()
        repair.frappe.db.rollback.assert_called_once()
        repair.frappe.log_error.assert_called_once()
        docs[0].add_comment.assert_not_called()
        docs[1].add_comment.assert_called_once()

    def test_shared_inclusive_taxable_amount_matches_net(self):
        parts = self.allocate([49000], [41525], [7475], {"0":.3333}, shares={"0":Fraction(1,3)})
        for part in parts:
            for prefix in ("", "base_"):
                self.assertEqual(part["details"][0][prefix+"taxable_amount"], part["items"]["0"][prefix+"net_amount"])

    def split_three_checks(self, mode, modifier=False):
        from ury.ury_pos.test_pricing_privileged_actions import FakeDict

        gross = [49000, 3000 if modifier else 49000]
        nets = [41525, 2542 if modifier else 41526]
        taxes = [price - net for price, net in zip(gross, nets, strict=True)]
        rows = [fixtures.Row(name=str(i), item_code=code, item_name=code, qty=1, rate=price,
                             amount=price, base_amount=price, net_amount=net, base_net_amount=net)
                for i, (code, price, net) in enumerate(zip(("Soup","Side"), gross, nets, strict=True))]
        if modifier:
            rows[1].custom_parent_line_key = "0"
            rows[1].custom_is_modifier = 1
        source = self.h._invoice(items=rows)
        self.h._wire_invoice(source)
        source.flags = SimpleNamespace()
        source.currency = source.company_currency = "UGX"
        source.conversion_rate = 1
        source.net_total = source.base_net_total = sum(nets)
        source.grand_total = source.base_grand_total = sum(gross)
        source.taxes = [FakeDict(name="VAT", account_head="VAT", charge_type="On Net Total",
                                 included_in_print_rate=1, rate=18, tax_amount_after_discount_amount=sum(taxes),
                                 base_tax_amount_after_discount_amount=sum(taxes))]
        source.item_wise_tax_details = [dict(tax_row="VAT", item_row=row.name, rate=18, amount=d,
                                             taxable_amount=row.net_amount) for row,d in zip(rows,taxes,strict=True)]
        children = []

        def price_allocated(doc):
            doc.meta = SimpleNamespace(has_field=lambda field: False)
            doc.set_paid_amount = doc.set_outstanding_amount = lambda: None
            self.balance.restore_split_balance(doc, self.balance.get_saved_split_balance(doc))

        def new_check(doctype):
            child = self.h._invoice()
            child.name = f"child-{len(children)}"
            child.items = []
            child.taxes = [FakeDict(account_head="VAT")]
            child.flags = SimpleNamespace()
            child.calculate_taxes_and_totals = lambda: price_allocated(child)
            children.append(child)
            return child

        source.calculate_taxes_and_totals = lambda: price_allocated(source)
        manual = [[{"name":row.name, "share":"1/3"} for row in rows] for _ in range(2)]
        with patch.object(fixtures.Row, "set", lambda row,key,value: setattr(row,key,value), create=True), patch.object(
            self.h.framework, "new_doc", side_effect=new_check
        ), patch.object(self.h.order, "_split_balance_precisions", return_value=(0,0)), patch.object(
            self.h.order, "_load_check_for_split", return_value=source
        ), patch.object(self.h.framework.db, "get_value", return_value=1), patch.object(
            self.h.order, "_authorize_check_split", return_value=source.company
        ):
            self.h.order.split_check_multi(source.name, splits=manual if mode=="manual" else None,
                                            mode=mode, split_count=3)
        return [source, *children]

    def assert_incident_thirds(self, checks):
        for doc, expected in zip(checks, [(32668,27684,4984), (32666,27683,4983), (32666,27684,4982)], strict=True):
            for prefix in ("", "base_"):
                self.assertEqual((doc.get(prefix+"grand_total"), doc.get(prefix+"net_total"),
                                  doc.taxes[0].get(prefix+"tax_amount_after_discount_amount")), expected)

    def test_equal_split_incident(self):
        self.assert_incident_thirds(self.split_three_checks("even"))

    def test_manual_split_incident(self):
        self.assert_incident_thirds(self.split_three_checks("manual"))

    def test_equal_split_modifier_money(self):
        _, *children = self.split_three_checks("even", modifier=True)
        for child in children:
            self.assertEqual([r.amount for r in child.items], [16333,1000])
