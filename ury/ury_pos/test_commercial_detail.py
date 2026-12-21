"""Site-less tests for `ury.ury_pos.commercial_detail` (POS Invoice Commercial Detail SSOT adapter).

SiteOps `sales-pos` v2 moves the four discount audit fields onto the one-row companion
table `POS Invoice.custom_pos_commercial_detail`. Migrated v1->v2 sites keep the retired
parent columns hidden (`keep_column_hidden`), so `meta.has_field()` stays True for them;
fresh v2 sites never had them. SiteOps `commercial_receipt(invoice)` refuses a parent value
that is missing from, or differs from, the companion row ("POS-DETAIL").

The adapter mirrors `ury.ury_pos.package_allowance._package_allowance_row`:
- read: one companion row is the source of truth; no row falls back to the parent header;
  more than one row, or a parent value that disagrees with the row, fails closed.
- write: when the companion table exists, write `custom_pos_commercial_detail[0]` only,
  create it lazily, promote unmigrated legacy parent values, and clear the retired parent
  columns on drafts (zero dual-write); without the table, write the parent exactly as before.
"""

from __future__ import annotations

import importlib
import sys
import unittest
from decimal import Decimal
from types import ModuleType, SimpleNamespace
from unittest.mock import MagicMock, patch

from ury.ury_pos import test_reopen_adjust_check as reopen_base

TABLE = "custom_pos_commercial_detail"
REASON = "custom_discount_reason"
NOTE = "custom_discount_note"
APPROVER = "custom_discount_approver"
PERCENT = "custom_discount_approved_percent"
DISCOUNT_FIELDS = (REASON, NOTE, APPROVER, PERCENT)


class Refused(Exception):
    pass


class Doc:
    """Frappe-like document double: `get`/`set`/`append` with child Documents."""

    def __init__(self, **values):
        object.__setattr__(self, "_values", dict(values))

    def get(self, key, default=None):
        return self._values.get(key, default)

    def set(self, key, value):
        self._values[key] = value

    def append(self, key, row=None):
        child = Doc(**(row or {}))
        self._values.setdefault(key, []).append(child)
        return child

    def __getattr__(self, key):
        if key.startswith("_"):
            raise AttributeError(key)
        return self._values.get(key)

    def __setattr__(self, key, value):
        self._values[key] = value


def _frappe_double(case):
    fw = ModuleType("frappe")
    fw._ = lambda message, *args: message

    def throw(message, exc=None, **kwargs):
        raise Refused(message)

    def get_meta(doctype):
        if case.meta_error:
            raise case.meta_error
        if case.meta_override is not None:
            return case.meta_override
        if doctype == "POS Invoice":
            return SimpleNamespace(has_field=lambda field: field in case.fields)
        return SimpleNamespace(has_field=lambda field: False)

    fw.throw = throw
    fw.get_meta = get_meta
    fw.ValidationError = Refused
    return fw


class AdapterBase(unittest.TestCase):
    MIGRATED = frozenset({*DISCOUNT_FIELDS, TABLE, "ury_discount_meta"})
    FRESH_V2 = frozenset({TABLE, "ury_discount_meta"})
    UPSTREAM = frozenset({*DISCOUNT_FIELDS, "ury_discount_meta"})

    def setUp(self):
        self.fields = set(self.MIGRATED)
        self.meta_error = None
        self.meta_override = None
        self.enterContext(patch.dict(sys.modules, {"frappe": _frappe_double(self)}))
        sys.modules.pop("ury.ury_pos.commercial_detail", None)
        self.cd = importlib.import_module("ury.ury_pos.commercial_detail")

    def invoice(self, rows=(), docstatus=0, **parent):
        values = {REASON: None, NOTE: None, APPROVER: None, PERCENT: 0.0, "docstatus": docstatus}
        values.update(parent)
        doc = Doc(**values)
        doc.set(TABLE, [Doc(**row) for row in rows])
        return doc

    def assert_parent_clear(self, doc):
        for field in DISCOUNT_FIELDS:
            with self.subTest(parent_field=field):
                self.assertFalse(doc.get(field))

    def assert_detail(self, message, call, *args):
        with self.assertRaises(Refused) as ctx:
            call(*args)
        self.assertIn(message, str(ctx.exception))


class TestCommercialReceiptReader(AdapterBase):
    def test_discount_commercial_fields_are_the_four_sales_pos_audit_fields(self):
        self.assertEqual(self.cd.DISCOUNT_COMMERCIAL_FIELDS, DISCOUNT_FIELDS)

    def test_no_companion_row_falls_back_to_parent_header(self):
        """Upstream URY and pre-upgrade open drafts keep their receipt on the header."""
        doc = self.invoice(**{REASON: "Complaint", APPROVER: "manager@example.com", PERCENT: 10.0})
        self.assertIs(self.cd.read_commercial_receipt(doc), doc)
        self.assertEqual(self.cd.read_discount_field(doc, REASON), "Complaint")

    def test_single_companion_row_is_the_source_of_truth(self):
        doc = self.invoice(rows=[{REASON: "Complaint", APPROVER: "manager@example.com", PERCENT: 15.0}])
        receipt = self.cd.read_commercial_receipt(doc)
        self.assertIs(receipt, doc.get(TABLE)[0])
        self.assertEqual(self.cd.read_discount_field(doc, APPROVER), "manager@example.com")
        self.assertEqual(self.cd.read_discount_field(doc, PERCENT), 15.0)

    def test_multiple_companion_rows_fail_closed(self):
        doc = self.invoice(rows=[{REASON: "Complaint"}, {REASON: "Complaint"}])
        self.assert_detail(
            "POS-DETAIL: Multiple commercial rows on POS Invoice.", self.cd.read_commercial_receipt, doc
        )
        self.assert_detail(
            "POS-DETAIL: Multiple commercial rows on POS Invoice.", self.cd.read_discount_field, doc, REASON
        )

    def test_parent_value_missing_from_or_different_to_companion_row_fails_closed(self):
        cases = (
            ("blank row (THI00283)", {REASON: "Complaint"}, {}),
            ("different reason", {REASON: "Complaint"}, {REASON: "Staff"}),
            ("forged approver", {APPROVER: "manager@example.com"}, {APPROVER: None}),
            ("different note", {NOTE: "Cold food"}, {NOTE: "Late"}),
            ("different approved percent", {PERCENT: 10.1}, {PERCENT: 10.2}),
        )
        for docstatus in (0, 1):
            for label, parent, row in cases:
                with self.subTest(case=label, docstatus=docstatus):
                    doc = self.invoice(rows=[row], docstatus=docstatus, **parent)
                    self.assert_detail(
                        "POS-DETAIL: Conflicting commercial receipt.", self.cd.read_commercial_receipt, doc
                    )

    def test_numeric_receipt_comparison_is_float_and_decimal_safe(self):
        cases = (
            ("Decimal vs float", Decimal("10.1"), 10.1),
            ("float vs Decimal", 10.1, Decimal("10.1")),
            ("int vs float", 10, 10.0),
            ("cleared parent", 0.0, 25.0),
            ("blank parent", None, 25.0),
        )
        for label, parent, child in cases:
            with self.subTest(case=label):
                doc = self.invoice(rows=[{PERCENT: child}], **{PERCENT: parent})
                self.assertIs(self.cd.read_commercial_receipt(doc), doc.get(TABLE)[0])

    def test_blank_parent_with_populated_row_is_consistent(self):
        doc = self.invoice(rows=[{REASON: "Complaint", NOTE: "Cold", APPROVER: "manager@example.com", PERCENT: 5}])
        self.assertIs(self.cd.read_commercial_receipt(doc), doc.get(TABLE)[0])


class TestCommercialDetailTableDetection(AdapterBase):
    def test_detects_companion_table_from_pos_invoice_meta(self):
        for label, fields, expected in (
            ("migrated v1->v2", self.MIGRATED, True),
            ("fresh v2", self.FRESH_V2, True),
            ("upstream URY", self.UPSTREAM, False),
        ):
            with self.subTest(site=label):
                self.fields = set(fields)
                self.assertIs(self.cd.has_commercial_detail_table(), expected)

    def test_stub_meta_without_real_answer_is_not_a_companion_table(self):
        self.meta_override = MagicMock()
        self.assertIs(self.cd.has_commercial_detail_table(), False)
        self.meta_override = None
        self.meta_error = RuntimeError("no site")
        self.assertIs(self.cd.has_commercial_detail_table(), False)


class TestCommercialDetailWriter(AdapterBase):
    def updates(self, reason=None, note=None, approver=None, percent=0.0):
        return {REASON: reason, NOTE: note, APPROVER: approver, PERCENT: percent}

    def test_migrated_site_blank_companion_row_receives_discount_without_dual_write(self):
        """THI00283: SiteOps allocated a blank row before any discount existed."""
        self.fields = set(self.MIGRATED)
        doc = self.invoice(rows=[{}])
        self.cd.write_discount_commercial_fields(doc, self.updates(reason="Complaint"))
        rows = doc.get(TABLE)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].get(REASON), "Complaint")
        self.assert_parent_clear(doc)
        self.assertIs(self.cd.read_commercial_receipt(doc), rows[0])

    def test_migrated_open_draft_promotes_legacy_parent_values_and_clears_retired_columns(self):
        self.fields = set(self.MIGRATED)
        doc = self.invoice(**{REASON: "Other", NOTE: "Long wait for mains"})
        self.cd.write_discount_commercial_fields(doc, {APPROVER: "manager@example.com", PERCENT: 15.0})
        rows = doc.get(TABLE)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].get(REASON), "Other")
        self.assertEqual(rows[0].get(NOTE), "Long wait for mains")
        self.assertEqual(rows[0].get(APPROVER), "manager@example.com")
        self.assertEqual(rows[0].get(PERCENT), 15.0)
        self.assert_parent_clear(doc)
        self.assertEqual(doc.get(PERCENT), 0.0)
        self.assertIs(self.cd.read_commercial_receipt(doc), rows[0])

    def test_promotion_never_overwrites_existing_companion_value(self):
        self.fields = set(self.MIGRATED)
        doc = self.invoice(rows=[{REASON: "Complaint"}], **{REASON: "Staff"})
        self.cd.write_discount_commercial_fields(doc, {APPROVER: "manager@example.com", PERCENT: 5.0})
        self.assertEqual(doc.get(TABLE)[0].get(REASON), "Complaint")
        self.assert_parent_clear(doc)

    def test_fresh_v2_site_creates_companion_row_lazily(self):
        self.fields = set(self.FRESH_V2)
        doc = Doc(docstatus=0)
        doc.set(TABLE, [])
        self.cd.write_discount_commercial_fields(doc, self.updates())
        self.assertEqual(doc.get(TABLE), [], "an empty receipt must not allocate a blank companion row")

        self.cd.write_discount_commercial_fields(
            doc, self.updates(reason="Complaint", note="Cold", approver="manager@example.com", percent=20.0)
        )
        rows = doc.get(TABLE)
        self.assertEqual(len(rows), 1)
        self.assertEqual(
            [rows[0].get(field) for field in DISCOUNT_FIELDS], ["Complaint", "Cold", "manager@example.com", 20.0]
        )
        for field in DISCOUNT_FIELDS:
            self.assertNotIn(field, doc._values, f"fresh v2 has no parent column {field}")

    def test_existing_companion_row_is_updated_in_place(self):
        self.fields = set(self.FRESH_V2)
        doc = Doc(docstatus=0)
        doc.set(TABLE, [Doc(**{REASON: "Complaint", APPROVER: "manager@example.com", PERCENT: 20.0})])
        self.cd.write_discount_commercial_fields(doc, self.updates())
        rows = doc.get(TABLE)
        self.assertEqual(len(rows), 1)
        self.assertEqual([rows[0].get(field) for field in DISCOUNT_FIELDS], [None, None, None, 0.0])

    def test_writer_refuses_multiple_companion_rows(self):
        doc = self.invoice(rows=[{}, {}])
        self.assert_detail(
            "POS-DETAIL: Multiple commercial rows on POS Invoice.",
            self.cd.write_discount_commercial_fields,
            doc,
            self.updates(reason="Complaint"),
        )

    def test_submitted_invoice_keeps_parent_columns_but_companion_row_stays_consistent(self):
        self.fields = set(self.MIGRATED)
        doc = self.invoice(rows=[{}], docstatus=1, **{REASON: "Complaint"})
        self.cd.write_discount_commercial_fields(doc, {APPROVER: "manager@example.com", PERCENT: 10.0})
        self.assertEqual(doc.get(REASON), "Complaint")
        self.assertEqual(doc.get(TABLE)[0].get(REASON), "Complaint")
        self.assertIs(self.cd.read_commercial_receipt(doc), doc.get(TABLE)[0])

    def test_upstream_site_without_companion_table_writes_parent_fields_only(self):
        self.fields = set(self.UPSTREAM)
        doc = Doc(docstatus=0)
        self.cd.write_discount_commercial_fields(
            doc, self.updates(reason="Complaint", note="Cold", approver="manager@example.com", percent=20.0)
        )
        self.assertEqual([doc.get(field) for field in DISCOUNT_FIELDS], ["Complaint", "Cold", "manager@example.com", 20.0])
        self.assertIsNone(doc.get(TABLE))

        self.fields = {REASON, "ury_discount_meta"}
        partial = Doc(docstatus=0)
        self.cd.write_discount_commercial_fields(partial, self.updates(reason="Complaint", approver="manager@example.com"))
        self.assertEqual(partial.get(REASON), "Complaint")
        self.assertNotIn(APPROVER, partial._values, "fields absent from meta are never written")


class TestReopenCompanionRow(unittest.TestCase):
    """Reopen of a closed check reads and writes the commercial receipt through the SSOT adapter."""

    def setUp(self):
        reopen_base.TestReopenAndAdjustClosedCheck.setUp(self)
        self.h.frappe.session.user = "manager2@example.test"

    def site(self, *, table=True, parent_columns=True):
        present = self.h.custom_fields_present
        present.add(("POS Invoice", "ury_discount_meta"))
        for field in DISCOUNT_FIELDS:
            (present.add if parent_columns else present.discard)(("POS Invoice", field))
        (present.add if table else present.discard)(("POS Invoice", TABLE))

    def closed_discounted_check(self, name):
        inv = self.h.add_closed_check(name, payments=[{"mode_of_payment": "Cash", "amount": 31500.0}])
        inv.items = [
            reopen_base.Doc(
                name="ROW-CD-1", item_code="STEAK", item_name="Steak", qty=1.0,
                price_list_rate=35000.0, discount_percentage=0.0, discount_amount=0.0,
                rate=35000.0, amount=35000.0, uom="Nos",
                warehouse="Kitchen - HC", income_account="Sales - HC", cost_center="Restaurant - HC", ury_held=0,
            )
        ]
        inv.apply_discount_on = "Grand Total"
        inv.additional_discount_percentage = 10.0
        inv.discount_amount = 3500.0
        inv.grand_total = 31500.0
        inv.rounded_total = 31500.0
        return inv

    def reopen(self, inv):
        res = self.mod.reopen_closed_check(inv.name, reason="REOPEN-SPLIT")
        return self.h.invoices[res["reopened_invoice"]]

    def receipt(self):
        return {REASON: "Corporate rate", NOTE: "Contract", APPROVER: "manager2@example.test", PERCENT: 10.0}

    def assert_companion_receipt(self, draft):
        rows = draft.get(TABLE) or []
        self.assertEqual(len(rows), 1)
        self.assertEqual({field: rows[0].get(field) for field in DISCOUNT_FIELDS}, self.receipt())
        for field in DISCOUNT_FIELDS:
            with self.subTest(parent_field=field):
                self.assertFalse(draft.get(field))

    def test_reopen_copies_companion_row_into_draft_companion_row(self):
        for label, parent_columns in (("migrated v1->v2", True), ("fresh v2", False)):
            with self.subTest(site=label):
                self.site(table=True, parent_columns=parent_columns)
                inv = self.closed_discounted_check(f"POS-REOP-CD-{int(parent_columns)}")
                inv.custom_pos_commercial_detail = [reopen_base.Doc(**self.receipt())]
                self.assert_companion_receipt(self.reopen(inv))

    def test_reopen_of_pre_upgrade_parent_receipt_lands_in_companion_row(self):
        self.site(table=True, parent_columns=True)
        inv = self.closed_discounted_check("POS-REOP-LEGACY")
        for field, value in self.receipt().items():
            setattr(inv, field, value)
        self.assert_companion_receipt(self.reopen(inv))

    def test_reopen_refuses_a_conflicting_commercial_receipt(self):
        self.site(table=True, parent_columns=True)
        inv = self.closed_discounted_check("POS-REOP-CONFLICT")
        inv.custom_discount_reason = "Corporate rate"
        inv.custom_pos_commercial_detail = [reopen_base.Doc(custom_discount_reason="Staff")]
        with self.assertRaises(Exception) as ctx:
            self.reopen(inv)
        self.assertIn("POS-DETAIL: Conflicting commercial receipt.", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
