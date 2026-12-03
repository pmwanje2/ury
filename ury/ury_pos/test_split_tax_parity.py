"""Accounting regressions using the same persisted fields as POS Invoice."""
import json
import unittest
from fractions import Fraction
from types import SimpleNamespace
from unittest.mock import patch

from ury.ury.doctype.ury_order import test_split_bill_release as fixtures


class SplitTaxParity(unittest.TestCase):
    def setUp(self):
        harness = fixtures.TestSplitBillAndPrintRelease()
        harness.load_print_api = False
        harness.setUp()
        self.addCleanup(harness.doCleanups)
        from ury.ury_pos import split_balances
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
        parts = self.allocate([11, 11], [11, 11], [7363, 7400], {"0": 1}, rate=3700, cp=2)
        self.assertEqual(parts[0]["header"]["grand_total"], 13)
        self.assertEqual(parts[0]["header"]["base_grand_total"], 48100)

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

    def restored(self, rule):
        from ury.ury_pos.test_pricing_privileged_actions import FakeDict, FakeDoc
        from unittest.mock import MagicMock
        rows = [FakeDict(name=name, qty=1, item_code=name, conversion_factor=1) for name in ("b","a")]
        doc = FakeDoc({"items": rows, "taxes":[FakeDict(account_head="VAT")],
                       "meta":MagicMock(), "set_paid_amount":lambda:None,
                       "set_outstanding_amount":lambda:None})
        snapshot = dict(header={}, items={r.name:dict(qty=1, conversion_factor=1, item_code=r.name) for r in rows},
                        taxes=[dict(rule, account_head="VAT")],
                        details=[dict(item=n,tax=0,rate=18,base_amount=v) for n,v in (("a",30),("b",29))])
        with patch.object(self.balance.frappe, "_dict", FakeDict):
            self.balance.restore_split_balance(doc, snapshot)
        return doc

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

        left, right = self.allocate([98000], [98000], [0], {"0":.3333}, shares={"0":Fraction(1,3)})
        remaining = materialize("remaining", .6667, left)
        remaining.taxes = left["taxes"]
        parent, third = self.balance.allocate_split_balances(remaining, {"remaining":.3333}, 0, 0,
                                                             shares={"remaining":Fraction(1,2)})
        self.assertEqual(third["items"]["remaining"]["share"], "1/3")
        checks = [materialize("source", .3334, parent, "remaining"), materialize("right", .3333, right),
                  materialize("third", .3333, third, "remaining")]
        merged, _ = self.balance.combine_split_balances(checks, 0, 0, line_keys={c.name:"0" for c in checks})
        self.assertEqual(merged["header"]["grand_total"], 98000)
        self.assertNotIn("share", merged["items"]["0"])
