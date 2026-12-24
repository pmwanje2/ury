"""A combined check must give back the VAT it charged, once.

Splitting a check and adding it to another one leaves one VAT row per part. ERPNext works out
every rate-based row again on a saved return or replacement check, over all of its lines, so
copying those rows charges the VAT two or three times.

Site-less, with invented bills: URY's own split, combine, return and clone code runs for real.
`native_totals` stands in for ERPNext v16's `calculate_taxes_and_totals`, for "On Net Total" rows
in a currency without decimals. With VAT in the price it can be 1 off from ERPNext on a split half, so
pick amounts that divide cleanly.
"""

import importlib
import sys
import unittest
from decimal import ROUND_HALF_UP, Decimal
from types import ModuleType, SimpleNamespace
from unittest.mock import MagicMock, patch

RATE = Decimal(18)


def whole(value):
    return Decimal(str(value)).quantize(Decimal(1), rounding=ROUND_HALF_UP)


class Record:
    """A document or child row: fields as attributes, unknown fields are None."""

    def __init__(self, values=(), **fields):
        self.update(values, **fields)

    def __getattr__(self, field):
        if field.startswith("__"):
            raise AttributeError(field)
        return None

    def get(self, field, default=None):
        return self.__dict__.get(field, default)

    def set(self, field, value):
        self.__dict__[field] = value

    def update(self, values=(), **fields):
        self.__dict__.update(vars(values) if isinstance(values, Record) else values, **fields)

    def append(self, field, values):
        self.__dict__.setdefault(field, []).append(Record(values))
        return self.__dict__[field][-1]


def native_totals(doc):
    """Fill in what ERPNext saves: each rate-based row is charged on every line of the document."""
    included = sum((Decimal(str(t.rate)) for t in doc.taxes if t.included_in_print_rate), Decimal(0)) / 100
    doc.total = doc.net_total = 0
    for row in doc.items:
        row.amount = row.base_amount = float(whole(Decimal(str(row.qty)) * Decimal(str(row.rate))))
        row.net_amount = row.base_net_amount = float(whole(Decimal(str(row.amount)) / (1 + included)))
        doc.total += row.amount
        doc.net_total += row.net_amount
    doc.item_wise_tax_details = []
    for tax in doc.taxes:
        exact = [(row, Decimal(str(row.net_amount)) * Decimal(str(tax.rate)) / 100) for row in doc.items]
        tax.tax_amount = float(whole(sum(vat for _, vat in exact)))
        for field in ("base_tax_amount", "tax_amount_after_discount_amount", "base_tax_amount_after_discount_amount"):
            tax.set(field, tax.tax_amount)
        tax.net_amount = tax.base_net_amount = doc.net_total
        doc.item_wise_tax_details += [
            Record(item_row=row.name, tax_row=tax.name, rate=tax.rate, amount=float(whole(vat)), taxable_amount=row.net_amount)
            for row, vat in exact
        ]
    vat_total = sum(t.tax_amount for t in doc.taxes)
    doc.total_taxes_and_charges = vat_total
    # ERPNext keeps the price the guest saw when the tax is part of it.
    doc.grand_total = doc.total if included else doc.net_total + vat_total
    for field in ("total", "net_total", "grand_total", "total_taxes_and_charges"):
        doc.set(f"base_{field}", doc.get(field))
    return doc


class CombinedCheckVat(unittest.TestCase):
    def setUp(self):
        frappe = ModuleType("frappe")
        frappe.ValidationError = type("ValidationError", (Exception,), {})
        frappe._ = lambda message: message
        frappe._dict = Record
        frappe.whitelist = lambda *args, **kwargs: lambda method: method
        frappe.flags = SimpleNamespace()
        frappe.db = MagicMock()
        frappe.get_cached_value = lambda *args, **kwargs: "UGX"
        frappe.get_meta = lambda doctype: SimpleNamespace(has_field=lambda field: False, get_field=lambda field: None)

        def throw(message, exc=frappe.ValidationError, **kwargs):
            raise exc(message)

        frappe.throw = throw
        utils = ModuleType("frappe.utils")
        utils.cint = lambda value: int(float(value or 0))
        utils.flt = lambda value, precision=None: (
            float(value or 0) if precision is None else round(float(value or 0), precision)
        )
        names = ("ury.ury_pos.split_balances", "ury.ury_pos.void_return_reopen")
        context = patch.dict(sys.modules, {"frappe": frappe, "frappe.utils": utils})
        context.start()
        self.addCleanup(context.stop)
        for name in names:
            sys.modules.pop(name, None)
        self.split, self.returns = map(importlib.import_module, names)

    # --- the till's steps ---

    def check(self, name, lines, included):
        doc = Record(name=name, currency="UGX", company_currency="UGX", conversion_rate=1, flags=SimpleNamespace(),
                     is_new=lambda: False, get_doc_before_save=lambda: None)
        doc.items = [Record(name=f"{name}-{i}", item_code=code, qty=qty, rate=rate, conversion_factor=1)
                     for i, (code, qty, rate) in enumerate(lines)]
        doc.taxes = [Record(name=f"{name}-VAT", account_head="VAT", description="VAT 18%", charge_type="On Net Total",
                            rate=float(RATE), included_in_print_rate=int(included))]
        return native_totals(doc)

    def allocated(self, name, rows, snapshot, keys):
        """The saved check the split server writes: its lines, tax rows and totals come from the allocation."""
        doc = Record(name=name, currency="UGX", company_currency="UGX", conversion_rate=1, flags=SimpleNamespace(),
                     is_new=lambda: False)
        doc.items = rows
        self.split.set_split_balance(doc, snapshot, keys)
        for row, values in zip(rows, snapshot["items"].values(), strict=True):
            row.update({k: v for k, v in values.items() if k != "share"})
        doc.taxes = [Record(tax, idx=i, name=f"{name}-T{i}", tax_amount=tax["tax_amount_after_discount_amount"])
                     for i, tax in enumerate(snapshot["taxes"], start=1)]
        doc.update(snapshot["header"])
        doc.get_doc_before_save = lambda: {"custom_split_balance": doc.custom_split_balance}
        return doc

    def split_off(self, check, line):
        """Move one line of the check to a new one; both keep their share of the VAT."""
        rest, part = self.split.allocate_split_balances(check, {line.name: line.qty}, 0, 0)
        moved = Record(line, name=f"{line.name}-moved", custom_origin_invoice_item=line.name)
        stay = [row for row in check.items if row is not line]
        return (self.allocated(check.name, stay, rest, [row.name for row in stay]),
                self.allocated(f"{check.name}-split", [moved], part, [line.name]))

    def add_checks(self, *checks):
        combined, keys = self.split.combine_split_balances(checks, 0, 0)
        rows = [row for check in checks for row in check.items]
        return self.allocated(checks[0].name, rows, combined, [keys[row.name] for row in rows])

    def combined_check(self, included):
        """A table splits its check, one half goes together with another table's check."""
        first = self.check("A", [("soup", 1, 14300), ("fish", 1, 41700), ("wine", 1, 58900)], included)
        other = self.check("B", [("cake", 1, 9100), ("tea", 2, 1850)], included)
        _, half = self.split_off(first, first.items[-1])
        return self.add_checks(half, other)

    def recombined_check(self, included):
        """A table splits its check and puts it together again, with another table's check."""
        first = self.check("A", [("soup", 1, 14300), ("fish", 1, 41700), ("wine", 1, 58900)], included)
        other = self.check("B", [("cake", 1, 9100), ("tea", 2, 1850)], included)
        return self.add_checks(*self.split_off(first, first.items[-1]), other)

    def returned(self, check, quantities):
        """Give lines back at the till; what ERPNext then saves, and what the guest gets."""
        names = {row.item_code: row.name for row in check.items}
        check.payments = [Record(mode_of_payment="Cash", amount=check.grand_total)]
        plan = self.returns._compute_return_plan(
            check, [], [{"item_row_name": names[code], "qty": qty} for code, qty in quantities.items()],
        )
        doc = Record(taxes=[Record(row, name=f"R{i}") for i, row in enumerate(plan["tax_rows"])])
        doc.items = [Record(name=line["item_row_name"], qty=-line["qty"], rate=line["rate"]) for line in plan["items"]]
        return native_totals(doc), plan["refund_total"]

    # --- what must hold ---

    def assert_vat_given_back_once(self, check, quantities):
        doc, refund = self.returned(check, quantities)
        sold = {row.item_code: row for row in check.items}
        gross = sum(Decimal(str(sold[code].rate)) * qty for code, qty in quantities.items())
        included = check.taxes[0].included_in_print_rate
        vat = gross * RATE / (100 + RATE) if included else gross * RATE / 100
        self.assertAlmostEqual(-doc.total_taxes_and_charges, float(vat), delta=1)
        self.assertEqual(-doc.grand_total, refund)
        self.assertEqual(refund, float(gross if included else whole(gross + vat)))
        self.assertEqual(len(doc.taxes), 1)

    def test_the_combined_check_carries_one_vat_row_per_part(self):
        """The starting point of every case below; without it they would prove nothing."""
        for included in (True, False):
            with self.subTest(included=included):
                self.assertEqual(len(self.combined_check(included).taxes), 2)
                self.assertEqual(len(self.recombined_check(included).taxes), 2)
                self.assertTrue(self.combined_check(included).custom_split_balance)

    def test_whole_check_returned(self):
        for included in (True, False):
            for build in (self.combined_check, self.recombined_check):
                with self.subTest(included=included, check=build.__name__):
                    check = build(included)
                    self.assert_vat_given_back_once(check, {row.item_code: row.qty for row in check.items})

    def test_some_lines_returned(self):
        for included in (True, False):
            for quantities in ({"wine": 1}, {"cake": 1}, {"wine": 1, "tea": 1}):
                with self.subTest(included=included, returned=quantities):
                    self.assert_vat_given_back_once(self.combined_check(included), quantities)

    def test_closed_shift_combined_check_returns_vat_once(self):
        """A combined check from a closed shift (Consolidated or in a submitted POS Closing Entry)
        can still be returned and gives back the VAT it charged, once."""
        frappe = sys.modules["frappe"]
        frappe.db.table_exists = lambda dt: dt == "POS Invoice Reference"
        frappe.db.sql = lambda query, params=None: (
            [("PCE-PREV-1",)]
            if "tabpos closing entry" in " ".join(str(query).lower().split())
            and "status = 'queued'" not in " ".join(str(query).lower().split())
            else []
        )

        for included in (True, False):
            for build in (self.combined_check, self.recombined_check):
                with self.subTest(case="consolidated", included=included, check=build.__name__):
                    check = build(included)
                    check.status = "Consolidated"
                    check.consolidated_invoice = "SINV-PREV-1"
                    check.posting_date = "2026-11-23"
                    self.returns._assert_not_consolidated_or_day_closed(check)
                    self.assert_vat_given_back_once(check, {row.item_code: row.qty for row in check.items})
                    self.assert_vat_given_back_once(check, {"wine": 1, "tea": 1})

                with self.subTest(case="submitted_closing_entry", included=included, check=build.__name__):
                    check = build(included)
                    check.status = "Paid"
                    check.consolidated_invoice = None
                    check.posting_date = "2026-11-23"
                    self.returns._assert_not_consolidated_or_day_closed(check)
                    self.assert_vat_given_back_once(check, {row.item_code: row.qty for row in check.items})
                    self.assert_vat_given_back_once(check, {"wine": 1})

    def test_reopened_check_keeps_its_total(self):
        for included in (True, False):
            with self.subTest(included=included):
                check = self.combined_check(included)
                again = Record(taxes=[], currency="UGX")
                again.items = []
                self.returns._clone_check_lines_and_taxes(check, again)
                native_totals(again)
                self.assertEqual(again.grand_total, check.grand_total)
                self.assertAlmostEqual(again.total_taxes_and_charges, check.total_taxes_and_charges, delta=1)


if __name__ == "__main__":
    unittest.main()
