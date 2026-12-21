"""POS Invoice Commercial Detail SSOT through URY discount, split, merge and REST-guard paths (site-less).

SiteOps `sales-pos` v2 stores the four discount audit fields on the one-row companion
table `POS Invoice.custom_pos_commercial_detail`; `commercial_receipt(invoice)` refuses
("POS-DETAIL: Conflicting commercial receipt.") any parent value that is missing from or
different to that row. Migrated v1->v2 sites still expose the retired, hidden parent
columns; fresh v2 sites have none; upstream URY has no companion table at all.

URY must read and write `custom_pos_commercial_detail[0]` whenever the table exists,
never dual-write the retired parent columns, and keep parent storage without the table.
"""

import importlib
import json
import unittest
from copy import deepcopy
from unittest.mock import patch

from ury.ury.doctype.ury_order import test_ury_order_discount as base

Row = base.Row
FakePOSInvoice = base.FakePOSInvoice
_item = base._item

TABLE = "custom_pos_commercial_detail"
REASON = "custom_discount_reason"
NOTE = "custom_discount_note"
APPROVER = "custom_discount_approver"
PERCENT = "custom_discount_approved_percent"
DISCOUNT_FIELDS = (REASON, NOTE, APPROVER, PERCENT)


def siteops_commercial_receipt(invoice):
    """Mirror of SiteOps `products/modules/lob/sales-pos.json` `commercial_receipt(invoice)`."""
    rows = invoice.get(TABLE) or []
    if len(rows) > 1:
        raise AssertionError("POS-DETAIL: Multiple commercial rows on POS Invoice.")
    if not rows:
        return invoice
    for field in DISCOUNT_FIELDS:
        if invoice.get(field) and invoice.get(field) != rows[0].get(field):
            raise AssertionError("POS-DETAIL: Conflicting commercial receipt.")
    return rows[0]


def siteops_disc_001(case, invoice):
    """Mirror of SiteOps Sales Discount Control `SITEOPS-DISC-001` on the commercial receipt."""
    receipt = siteops_commercial_receipt(invoice)
    reason = str(receipt.get(REASON) or "").strip()
    note = str(receipt.get(NOTE) or "").strip()
    row = case.reasons.get(reason) if reason else None
    if not row or int(row.get("disabled") or 0) or row.get("applies_to") not in ("POS", "Both"):
        raise AssertionError(
            "SITEOPS-DISC-001: Every till discount needs an active POS Discount Reason. Nothing was saved."
        )
    if int(row.get("requires_note") or 0) and not note:
        raise AssertionError(
            f"SITEOPS-DISC-001: Discount Reason {reason} requires a note explaining the discount. Nothing was saved."
        )
    return receipt


class CommercialDetailBase(base.DiscountBase):
    def setUp(self):
        super().setUp()
        self.approval_limits["Lakeside Hotel"] = Row(
            max_document_discount_percent="0",
            discount_limits_by_role="URY Cashier: 20\nURY Manager: 80",
            discount_approver_role="URY Manager",
        )

    def migrated_site(self):
        """v1 -> v2: retired parent columns stay in meta (`keep_column_hidden`) beside the table."""
        self.invoice_fields = set(self.invoice_fields) | {TABLE}

    def fresh_v2_site(self):
        self.invoice_fields = (set(self.invoice_fields) - set(DISCOUNT_FIELDS)) | {TABLE}

    def check(self, name, rows=(), items=None, **extra):
        doc = FakePOSInvoice(
            name,
            items=items if items is not None else [_item("r1", "FISH", 1, 50000)],
            custom_pos_commercial_detail=[Row(row) for row in rows],
            **extra,
        )
        return self._register_check(doc)

    def companion(self, doc):
        rows = doc.get(TABLE) or []
        self.assertEqual(len(rows), 1, f"{doc.name} must carry exactly one commercial detail row")
        return rows[0]

    def assert_parent_clear(self, doc):
        for field in DISCOUNT_FIELDS:
            with self.subTest(doc=doc.name, parent_field=field):
                self.assertFalse(doc.get(field))

    def assert_siteops_receipt_ok(self, doc):
        try:
            siteops_commercial_receipt(doc)
        except AssertionError as exc:  # pragma: no cover - failure path is the assertion itself
            self.fail(f"{doc.name}: {exc}")


class TestApplyDiscountWritesCompanionRow(CommercialDetailBase):
    def test_thi00283_migrated_blank_companion_row_receives_discount_without_conflict(self):
        """Migrated v1->v2: SiteOps allocated a blank row before the discount; URY must fill it."""
        self.migrated_site()
        check = self.check("THI00283", rows=[{}])
        self._patch_settlement_helpers(check)

        self.order.apply_check_discount(
            invoice="THI00283", pos_profile="Lakeside Till", discount_percent=10, discount_reason="Complaint"
        )

        row = self.companion(check)
        self.assertEqual(row.get(REASON), "Complaint")
        self.assert_parent_clear(check)
        self.assert_siteops_receipt_ok(check)
        self.assertIs(self.discount.read_commercial_receipt(check), row)

    def test_apply_discount_lands_in_the_site_source_of_truth(self):
        for label, configure, companion in (
            ("migrated v1->v2", self.migrated_site, True),
            ("fresh v2", self.fresh_v2_site, True),
            ("upstream URY", lambda: None, False),
        ):
            with self.subTest(site=label):
                self.invoice_fields = {
                    *DISCOUNT_FIELDS, "ury_discount_meta", "room_number", "coupon_code",
                }
                configure()
                name = f"CHK-SSOT-{label.split()[0].upper()}"
                check = self.check(name)
                self._patch_settlement_helpers(check)

                self.order.apply_check_discount(
                    invoice=name,
                    pos_profile="Lakeside Till",
                    discount_percent=10,
                    discount_reason="Other",
                    discount_note="Long wait for mains",
                )

                if companion:
                    row = self.companion(check)
                    self.assertEqual((row.get(REASON), row.get(NOTE)), ("Other", "Long wait for mains"))
                    self.assert_parent_clear(check)
                    self.assert_siteops_receipt_ok(check)
                    # SITEOPS-DISC-001: the receipt Sales Discount Control reads carries the reason.
                    self.assertEqual(siteops_commercial_receipt(check).get(REASON), "Other")
                else:
                    self.assertEqual(check.get(TABLE), [])
                    self.assertEqual((check.get(REASON), check.get(NOTE)), ("Other", "Long wait for mains"))

    def test_fresh_v2_clear_without_receipt_does_not_allocate_blank_row(self):
        self.fresh_v2_site()
        check = self.check("CHK-V2-CLEAR", rows=[{REASON: "Complaint", APPROVER: "manager@example.com", PERCENT: 10}])
        empty = self.check("CHK-V2-EMPTY")

        self.discount.apply_discount_to_invoice(
            check, self.profile, self.discount.parse_discount_request(clear_discount=1),
            require_reason=False, enforce_auth=True,
        )
        self.discount.apply_discount_to_invoice(
            empty, self.profile, self.discount.parse_discount_request(clear_discount=1),
            require_reason=False, enforce_auth=True,
        )

        # Prior companion approval is recognised, so removal is recorded as a verified clear.
        self.assertEqual((check.flags.discount_approval or {}).get("action"), "remove")
        row = self.companion(check)
        self.assertEqual([row.get(field) for field in DISCOUNT_FIELDS], [None, None, None, 0.0])
        self.assertEqual(empty.get(TABLE), [])


class TestReadersUseCompanionRow(CommercialDetailBase):
    def test_get_check_discounts_reads_reason_and_note_from_companion_row(self):
        self.migrated_site()
        check = self.check(
            "CHK-READ",
            rows=[{REASON: "Complaint", NOTE: "Cold food", APPROVER: "manager@example.com", PERCENT: 10}],
            additional_discount_percentage=10,
        )
        check.calculate_taxes_and_totals()
        out = self.discount.get_check_discounts("CHK-READ")
        self.assertEqual(out["reason"], "Complaint")
        self.assertEqual(out["reason_description"], "Guest complaint")
        self.assertEqual(out["note"], "Cold food")

    def test_persisted_full_discount_reads_companion_approved_percent(self):
        self.fresh_v2_site()
        check = self.check(
            "CHK-FULL",
            rows=[{REASON: "VIP Comp", APPROVER: "manager@example.com", PERCENT: 100}],
            items=[_item("r1", "FISH", 1, 0, price_list_rate=50000, base_price_list_rate=50000,
                         discount_percentage=100, discount_amount=50000, amount=0)],
        )
        self.assertTrue(self.discount.persisted_full_discount(check))

    def test_staff_reason_on_companion_row_is_a_staff_request(self):
        self.fresh_v2_site()
        check = self.check("CHK-STAFF", rows=[{REASON: "Staff"}])
        self.assertTrue(self.hook._staff_requested(check))


class TestValidateGuardReadsCompanionRow(CommercialDetailBase):
    def pair(self, name, prev_rows, curr_rows, *, percent=10, **prev_parent):
        prev = FakePOSInvoice(
            name, items=[_item("r1", "FISH", 1, 50000)],
            custom_pos_commercial_detail=[Row(r) for r in prev_rows], **prev_parent,
        )
        prev.additional_discount_percentage = percent
        prev.calculate_taxes_and_totals()
        doc = FakePOSInvoice(
            name, items=[_item("r1", "FISH", 1, 50000)], custom_pos_commercial_detail=[Row(r) for r in curr_rows]
        )
        doc.additional_discount_percentage = percent
        doc.calculate_taxes_and_totals()
        doc._doc_before_save = prev
        return prev, doc

    def assert_refused(self, code, doc):
        with self.assertRaises((base.Refused, base.NotPermitted)) as ctx:
            self.hook.validate_pos_discount(doc)
        self.assertIn(code, str(ctx.exception))

    def test_forged_companion_approver_without_manager_pin_is_refused(self):
        self.migrated_site()
        _prev, doc = self.pair(
            "CHK-FORGE-CD",
            [{REASON: "Complaint"}],
            [{REASON: "Complaint", APPROVER: "manager@example.com", PERCENT: 10}],
        )
        self.assert_refused("POS-DISC-FORGED", doc)

    def test_forged_companion_approved_percent_is_refused(self):
        self.fresh_v2_site()
        _prev, doc = self.pair(
            "CHK-FORGE-PCT",
            [{REASON: "Complaint", APPROVER: "manager@example.com", PERCENT: 10}],
            [{REASON: "Complaint", APPROVER: "manager@example.com", PERCENT: 50}],
        )
        self.assert_refused("POS-DISC-FORGED", doc)

    def test_forged_parent_and_companion_dual_write_is_refused(self):
        self.migrated_site()
        _prev, doc = self.pair("CHK-DUAL", [{REASON: "Complaint"}], [{REASON: "Staff"}])
        doc.custom_discount_reason = "Complaint"
        self.assert_refused("POS-DETAIL: Conflicting commercial receipt.", doc)

    def test_pre_upgrade_open_draft_migrated_to_companion_row_is_not_forgery(self):
        """Previous receipt on the legacy header, current receipt on the companion row: same approval."""
        self.migrated_site()
        receipt = {REASON: "Complaint", APPROVER: "manager@example.com", PERCENT: 10.0}
        _prev, doc = self.pair("CHK-UPGRADE", [], [dict(receipt)], **receipt)
        self.hook.validate_pos_discount(doc)  # must not raise
        self.assert_parent_clear(doc)

    def test_manager_pin_approval_is_stamped_on_companion_row_not_parent(self):
        self.migrated_site()
        prev = FakePOSInvoice("CHK-STAMP", items=[_item("r1", "FISH", 1, 50000)], custom_pos_commercial_detail=[])
        doc = FakePOSInvoice(
            "CHK-STAMP", items=[_item("r1", "FISH", 1, 50000)],
            custom_pos_commercial_detail=[Row({REASON: "Complaint"})],
        )
        doc.additional_discount_percentage = 30
        doc.calculate_taxes_and_totals()
        doc._doc_before_save = prev
        doc.flags.discount_approval = Row(approver="manager@example.com", percent=30.0)

        self.hook.validate_pos_discount(doc)

        row = self.companion(doc)
        self.assertEqual((row.get(APPROVER), row.get(PERCENT)), ("manager@example.com", 30.0))
        self.assertEqual(row.get(REASON), "Complaint")
        self.assert_parent_clear(doc)
        self.assert_siteops_receipt_ok(doc)


class TestSplitMergeCompanionRow(CommercialDetailBase):
    def test_split_carries_companion_discount_to_child_check(self):
        self.migrated_site()
        self.enterContext(patch.object(self.order, "_enforce_order_access"))
        self.enterContext(patch.object(self.order, "_split_kots_to_move", return_value=[]))
        self.frappe.generate_hash.return_value = "GRP-CD-1"
        source = self.check(
            "CHK-SP-CD",
            rows=[{REASON: "Complaint", NOTE: "Cold food", APPROVER: "manager@example.com", PERCENT: 20}],
            items=[
                _item("i1", "FISH", 1, 27000, price_list_rate=30000, base_price_list_rate=30000,
                      discount_percentage=10, discount_amount=3000, amount=27000),
                _item("i2", "STEAK", 1, 20000),
            ],
        )
        source.discount_amount = 4700
        source.calculate_taxes_and_totals()
        child = FakePOSInvoice("CHK-SP-CD-CHILD", currency="UGX", items=[], custom_pos_commercial_detail=[])
        self.frappe.new_doc.return_value = child

        self.order.split_bill("CHK-SP-CD", [{"name": "i1", "qty": 1}])

        row = self.companion(child)
        self.assertEqual(row.get(REASON), "Complaint")
        self.assertEqual(row.get(NOTE), "Cold food")
        self.assertEqual(row.get(APPROVER), "manager@example.com")
        self.assertEqual(child.flags.discount_approval.get("approver"), "manager@example.com")
        for doc in (child, source):
            self.assert_parent_clear(doc)
            self.assert_siteops_receipt_ok(doc)

    def test_merge_carries_companion_discount_to_destination(self):
        self.fresh_v2_site()
        self.enterContext(patch.object(self.order, "get_branch_stock_policy", return_value=Row(reservation_control_enabled=False)))
        self.enterContext(patch.object(self.order, "_free_tables_if_no_open_invoices"))
        src = self.check(
            "CHK-M-CD-SRC",
            rows=[{REASON: "Complaint", NOTE: "Delayed dish", APPROVER: "manager@example.com", PERCENT: 20.0}],
            items=[_item("s1", "FISH", 1, 20000)],
            ury_discount_meta=json.dumps({"reason": "Complaint", "approver": "manager@example.com",
                                          "approved_percent": 20.0, "line_reasons": {}}),
        )
        src.discount_amount = 4000
        src.calculate_taxes_and_totals()
        dst = self.check("CHK-M-CD-DST", items=[_item("d1", "STEAK", 1, 30000)])
        dst.calculate_taxes_and_totals()
        dst.set_paid_amount = lambda: None
        dst.set_outstanding_amount = lambda: None
        src.discard = lambda: None
        src.db_set = lambda *a, **kw: None
        for row in src.items:
            row.as_dict = lambda _r=row, **kw: dict(_r)
        dst.save = lambda: self.hook.validate_pos_discount(dst)

        self.order.consolidate_checks(dst, [src])

        self.assertEqual(dst.discount_amount, 4000)
        row = self.companion(dst)
        self.assertEqual(row.get(REASON), "Complaint")
        self.assertEqual(row.get(NOTE), "Delayed dish")
        self.assertEqual(row.get(APPROVER), "manager@example.com")
        self.assertEqual(row.get(PERCENT), 20.0)
        self.assert_parent_clear(dst)
        self.assert_siteops_receipt_ok(dst)



class TestComplimentaryWritesDiscountReceipt(CommercialDetailBase):
    """Check Adjustments -> Complimentary must leave a SITEOPS-DISC-001 receipt (tankhill ACC-PSINV-2026-00004).

    `apply_complimentary` sets a 100% header or line discount, so SiteOps Sales Discount Control
    requires an active POS Discount Reason (and its note) on the commercial receipt. The comp writes
    the reason, the comp detail as the note, the approver and the approved percent through the
    commercial detail SSOT before saving.
    """

    COMP_NOTE = "Guest service recovery: B&B"

    def setUp(self):
        super().setUp()
        self.pricing = importlib.import_module("ury.ury_pos.pricing_actions")
        self.enterContext(patch.object(self.pricing, "sync_service_charge"))
        self.enterContext(patch.object(self.pricing, "authorize_or_perform", side_effect=lambda **kw: {
            "approver": "manager@example.com", "reason": (kw.get("reason") or "").strip(),
            "reason_note": (kw.get("reason_note") or "").strip(), "via_pin": True,
        }))

    def comp_check(self, name, rows=(), **parent):
        return self.check(name, rows=rows, items=[_item("meal", "FISH", 1, 20000), _item("side", "RICE", 1, 60000)],
                          **parent)

    def comp(self, check, scope="check", reason="Guest service recovery", note="B&B"):
        """Run the comp and save it through the real URY discount hook, as the till does."""
        check._doc_before_save = deepcopy(check)
        with (patch.object(self.pricing, "_load_invoice_and_profile", return_value=(check, self.profile)),
              patch.object(check, "save", side_effect=lambda: self.hook.validate_pos_discount(check))):
            self.pricing.apply_complimentary(
                check.name, scope=scope, item_row_name="meal" if scope == "item" else None,
                comp_type="Complimentary", reason=reason, reason_note=note, approval_token="verified-token",
            )

    def assert_receipt(self, receipt, reason, note, percent):
        self.assertEqual(receipt.get(REASON), reason)
        self.assertEqual(receipt.get(NOTE), note)
        self.assertEqual(receipt.get(APPROVER), "manager@example.com")
        self.assertAlmostEqual(float(receipt.get(PERCENT) or 0), percent)

    def test_migrated_check_comp_falls_back_to_other_with_comp_note_and_clears_parent(self):
        """The live P0: a free-text comp reason is not a Discount Reason, so `Other` carries it as the note."""
        self.migrated_site()
        check = self.comp_check("ACC-PSINV-2026-00004", **{REASON: "Complaint", NOTE: "stale header"})

        self.comp(check)

        self.assertEqual(check.grand_total, 0)
        row = self.companion(check)
        self.assert_receipt(row, "Other", self.COMP_NOTE, 100.0)
        self.assert_parent_clear(check)
        self.assertIs(siteops_disc_001(self, check), row)

    def test_active_pos_comp_reason_is_used_directly_and_inactive_reasons_fall_back(self):
        self.migrated_site()
        for reason, expected in (
            ("Complaint", "Complaint"),
            ("Sales only", "Other"),
            ("Retired", "Other"),
        ):
            with self.subTest(reason=reason):
                check = self.comp_check(f"CHK-COMP-{reason.split()[0].upper()}")
                self.comp(check, reason=reason, note="Cold food")
                row = self.companion(check)
                self.assert_receipt(row, expected, f"{reason}: Cold food", 100.0)
                self.assertIs(siteops_disc_001(self, check), row)

    def test_other_disabled_falls_back_to_first_active_pos_reason(self):
        self.migrated_site()
        self.reasons["Other"]["disabled"] = 1
        check = self.comp_check("CHK-COMP-NO-OTHER")

        self.comp(check)

        row = self.companion(check)
        self.assert_receipt(row, "Corporate rate", self.COMP_NOTE, 100.0)
        self.assertIs(siteops_disc_001(self, check), row)

    def test_item_comp_writes_companion_row_with_effective_percent(self):
        self.migrated_site()
        check = self.comp_check("CHK-COMP-ITEM")

        self.comp(check, scope="item")

        self.assertEqual(check.grand_total, 60000)
        row = self.companion(check)
        self.assert_receipt(row, "Other", self.COMP_NOTE, 25.0)
        self.assert_parent_clear(check)
        self.assertIs(siteops_disc_001(self, check), row)

    def test_item_comp_keeps_existing_active_receipt_reason_and_records_the_comp_note(self):
        self.migrated_site()
        for existing, expected in (("Complaint", "Complaint"), ("Retired", "Other")):
            with self.subTest(existing=existing):
                check = self.comp_check(f"CHK-COMP-KEEP-{existing.upper()}", rows=[{REASON: existing, NOTE: "Cold food"}])

                self.comp(check, scope="item")

                row = self.companion(check)
                self.assert_receipt(row, expected, self.COMP_NOTE, 25.0)
                self.assertIs(siteops_disc_001(self, check), row)

    def test_full_check_comp_replaces_existing_receipt_reason(self):
        self.fresh_v2_site()
        check = self.comp_check("CHK-COMP-REPLACE", rows=[{REASON: "Complaint", NOTE: "Cold food"}])

        self.comp(check)

        self.assert_receipt(self.companion(check), "Other", self.COMP_NOTE, 100.0)
        self.assert_siteops_receipt_ok(check)

    def test_fresh_v2_and_upstream_sites_store_the_receipt_in_their_source_of_truth(self):
        for label, configure, companion in (
            ("fresh v2", self.fresh_v2_site, True),
            ("upstream URY", lambda: None, False),
        ):
            with self.subTest(site=label):
                self.invoice_fields = {*DISCOUNT_FIELDS, "ury_discount_meta", "room_number", "coupon_code"}
                configure()
                check = self.comp_check(f"CHK-COMP-{label.split()[0].upper()}")

                self.comp(check)

                if companion:
                    self.assert_receipt(self.companion(check), "Other", self.COMP_NOTE, 100.0)
                    self.assert_parent_clear(check)
                else:
                    self.assertEqual(check.get(TABLE), [])
                    self.assert_receipt(check, "Other", self.COMP_NOTE, 100.0)
                siteops_disc_001(self, check)

    def test_upstream_without_discount_reason_doctype_records_the_comp_reason_when_the_field_exists(self):
        self.has_discount_reason_doctype = False
        self.invoice_fields = {*DISCOUNT_FIELDS, "ury_discount_meta", "room_number", "coupon_code"}
        check = self.comp_check("CHK-COMP-STANDALONE")

        self.comp(check)

        self.assertEqual(check.get(TABLE), [])
        self.assert_receipt(check, "Guest service recovery", self.COMP_NOTE, 100.0)

        self.invoice_fields = {"ury_discount_meta", "room_number", "coupon_code"}
        bare = self.comp_check("CHK-COMP-BARE")
        self.comp(bare)
        self.assertEqual(bare.get(TABLE), [])
        self.assertIsNone(bare.get(REASON))
        self.assertIsNone(bare.get(NOTE))


if __name__ == "__main__":
    unittest.main()
