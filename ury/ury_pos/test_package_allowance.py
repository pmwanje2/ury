import json
import unittest
from unittest.mock import patch


def setUpModule():
    # Keep these site-less message assertions independent of Frappe's translation cache.
    from ury.ury_pos import package_allowance

    unittest.enterModuleContext(patch.object(package_allowance, "_", lambda message: message))


class TestPackageAllowance(unittest.TestCase):
    def validate(self, requested, covered, remaining, total, paid, ref="A"):
        from ury.ury_pos.package_allowance import validate_absorption

        validate_absorption(requested=requested, covered=covered, remaining=remaining,
                            total=total, paid=paid, allowance_ref=ref)

    def test_full_absorption(self):
        self.validate(40, 40, 60, 40, 40)

    def test_split_covers_excess(self):
        self.validate(40, 40, 40, 100, 100)

    def test_excess_requires_split(self):
        with self.assertRaisesRegex(ValueError, "split"):
            self.validate(40, 40, 40, 100, 40)

    def test_over_allowance_refused(self):
        with self.assertRaisesRegex(ValueError, "allowance"):
            self.validate(50, 40, 40, 50, 50)

    def test_ineligible_guest_refused(self):
        with self.assertRaisesRegex(ValueError, "eligible"):
            self.validate(40, 0, 0, 40, 40, ref=None)


class Record(dict):
    __getattr__ = dict.get
    __setattr__ = dict.__setitem__

    def set(self, field, value):
        if isinstance(value, list):
            value = [Record(r) if isinstance(r, dict) and not isinstance(r, Record) else r for r in value]
        self[field] = value


class TestHotelSettlement(unittest.TestCase):
    def setUp(self):
        import sys
        from unittest.mock import Mock, patch
        from ury.ury_pos import package_allowance

        self.api = package_allowance
        self.profile = Record(name="Till", custom_room_lookup_method="hotel.lookup",
                              custom_tips_payable_account="Staff Tips")
        self.doc = Record(name="Breakfast", docstatus=1, pos_profile="Till", company="Hotel",
                          currency="UGX", posting_date="2026-12-05", grand_total=38000,
                          custom_requested_package_allowance=38000,
                          custom_package_allowance_applied=38000, custom_package_allowance_ref="A",
                          payments=[Record(mode_of_payment="Room Charge", amount=38000)],
                          precision=lambda field: 2, check_permission=Mock(), load_doc_before_save=Mock())
        self.f = Mock()
        self.f._ = lambda msg: msg
        self.f.get_cached_doc.return_value = self.profile
        self.f.db.get_value.return_value = "Stay"
        def throw(message):
            raise ValueError(message)
        self.f.throw = throw
        self.f.db.exists.return_value = True
        self.quote = Mock(return_value={"meal_plan": "Breakfast", "currency": "UGX", "remaining_allowance": 32203})
        self.match = Mock(return_value={"room_number": "101", "guest_name": "Guest", "reservation": "Stay"})
        self.lookup = Mock(side_effect=lambda path, **kwargs: self.quote if path == self.api.PREVIEW else self.match)
        self.date = Mock(return_value=self.doc.posting_date)
        self.split = Mock(disabled=False)
        self.f.get_doc.side_effect = lambda dt, name: {
            "POS Invoice": self.doc, "POS Profile": self.profile, "Server Script": self.split
        }[dt]
        self.enterContext(patch.dict(sys.modules, {
            "frappe": self.f, "frappe.utils": Record(flt=lambda n, p=None: float(n or 0) if p is None else round(float(n or 0), p)),
            "ury.ury_pos.api": Record(_authorize_pos_profile_access=Mock()),
            "ury.ury_pos.room_charge": Record(_resolve_verifier=self.lookup,
                                               profile_room_charge_modes=lambda p: ["Room Charge"]),
        }))
        import importlib
        sys.modules.pop("ury.ury_pos.business_date", None)
        business_date = importlib.import_module("ury.ury_pos.business_date")
        self.enterContext(patch.object(business_date, "property_business_date", self.date))

    def context(self):
        self.doc.docstatus = 0
        return self.api.room_context(self.doc.name, "101")

    def test_room_context_combines_lookup_and_quote(self):
        line = {"item": "Egg", "qty": 1, "amount": 38000, "covered": 38000, "reason": "ELIGIBLE"}
        self.doc["items"] = [Record(item_code="Egg")]
        self.doc.custom_package_allowance_policy = {"line_reasons": [line]}
        result = self.context()
        self.assertEqual(result["lines"], [{**line, "item_name": "Egg"}])
        self.assertEqual(result["reservation"], "Stay")
        self.assertEqual(result["package"]["remaining_today"], 32203)
        self.assertEqual(result["package"]["status"], "available")
        self.match.assert_called_once()
        self.split.execute_doc.assert_called_once()
        self.quote.assert_called_once()

    def test_room_context_refuses_no_post_room(self):
        self.match.return_value.update(no_post=True)
        result = self.context()
        self.assertFalse(result["posting_allowed"])
        self.assertTrue(result["no_post"])
        self.assertEqual(result["covered_amount"], 0)
        self.split.execute_doc.assert_not_called()

    def test_room_context_excludes_tip(self):
        self.doc.custom_charged_tip = 2000
        self.doc.grand_total += 2000
        result = self.context()
        self.assertEqual(result["covered_amount"], 38000)
        self.assertEqual(result["balance_due"], 2000)
        self.assertEqual(result["tip_excluded"], 2000)

    def test_line_reasons_name_invoice_items_and_exclude_tip_tax(self):
        meal = {"item": "BR-1", "qty": 1, "amount": 38000, "covered": 38000, "reason": "ELIGIBLE"}
        self.doc["items"] = [Record(item_code="BR-1", item_name="House Breakfast")]
        self.doc.taxes = [Record(account_head="Staff Tips")]
        self.doc.custom_charged_tip = 2000
        self.doc.grand_total += 2000
        self.doc.custom_package_allowance_policy = {"line_reasons": [
            meal, {**meal, "item": "Staff Tips", "amount": 2000, "covered": 2000},
        ]}
        result = self.context()
        self.assertEqual(result["lines"], [{**meal, "item_name": "House Breakfast"}])
        self.assertEqual(result["tip_excluded"], 2000)

    def test_partial_payment_allocates_only_unpaid_coverage_in_policy_order(self):
        amounts = [("Egg", 1000), ("Toast", 5000), ("Breakfast", 32000)]
        self.doc["items"] = [Record(item_code=item) for item, _ in amounts]
        self.doc.custom_package_allowance_policy = {"line_reasons": [
            {"item": item, "qty": 1, "amount": amount, "covered": amount, "reason": "ELIGIBLE"}
            for item, amount in amounts
        ]}
        self.doc.payments = [Record(mode_of_payment="Card", amount=35000, custom_tender_received=1)]
        result = self.context()
        self.assertEqual(result["covered_amount"], 3000)
        self.assertEqual([(line["covered"], line["reason"]) for line in result["lines"]],
                         [(1000, "ELIGIBLE"), (2000, "ELIGIBLE"), (0, "NO_BALANCE")])

    def test_duplicate_item_codes_keep_each_invoice_rows_label(self):
        names = ["Small breakfast", "Large breakfast", ""]
        self.doc["items"] = [Record(item_code="BR", item_name=name, qty=qty)
                             for qty, name in enumerate(names, 1)]
        self.doc.custom_package_allowance_policy = {"line_reasons": [
            {"item": "BR", "qty": qty, "amount": 1000 * qty, "covered": 0, "reason": "NO_BALANCE"}
            for qty in (1, 2, 3)
        ]}
        self.assertEqual([(line["qty"], line["item_name"]) for line in self.context()["lines"]],
                         [(1, "Small breakfast"), (2, "Large breakfast"), (3, "BR")])

    def test_room_context_without_line_reasons(self):
        self.assertEqual(self.context()["lines"], [])

    def test_context_only_covers_the_unpaid_meal_when_a_tip_is_added(self):
        self.doc.docstatus = 0
        self.doc.grand_total = 100
        self.doc.custom_package_allowance_applied = 100
        for paid, unpaid_meal in [(100, 0), (80, 20)]:
            with self.subTest(paid=paid):
                self.doc.payments = [Record(mode_of_payment="Card", amount=paid, custom_tender_received=1)]
                result = self.api.room_context(self.doc.name, "101", tip=10)
                self.assertEqual((result["covered_amount"], result["balance_due"], result["tip_excluded"]),
                                 (unpaid_meal, 10, 10))

    def test_context_keeps_verified_room_when_package_business_date_rolls(self):
        self.date.return_value = "2026-12-06"
        result = self.context()
        self.assertTrue(result["posting_allowed"])
        self.assertEqual((result["room_number"], result["reservation"]), ("101", "Stay"))
        self.assertEqual(result["package"]["status"], "unavailable")
        self.assertEqual((result["covered_amount"], result["balance_due"]), (0, 38000))
        self.quote.assert_not_called()

    def test_context_default_credit_amount_includes_revised_tip(self):
        self.doc.docstatus = 0
        for saved_tip in (0, 5):
            with self.subTest(saved_tip=saved_tip):
                self.doc.grand_total = 100 + saved_tip
                self.doc.custom_charged_tip = saved_tip
                result = self.api.room_context(self.doc.name, "101", tip=10)
                self.match.assert_called_with(pos_profile="Till", room="101", amount=110, currency="UGX")
                self.assertEqual(result["verified_amount"], 110)

    def test_context_checks_credit_before_pricing(self):
        self.match.return_value.update(posting_allowed=False, override_required=True)
        result = self.context()
        self.match.assert_called_once_with(pos_profile="Till", room="101", amount=38000, currency="UGX")
        self.assertFalse(result["posting_allowed"])
        self.assertTrue(result["override_required"])
        self.split.execute_doc.assert_not_called()

    def test_context_keeps_verified_room_when_package_bridge_is_disabled(self):
        self.f.db.exists.return_value = False
        result = self.context()
        self.assertTrue(result["posting_allowed"])
        self.assertEqual(result["package"]["status"], "unavailable")
        self.assertEqual(result["balance_due"], 38000)

    def test_context_caps_coverage_at_outstanding_balance(self):
        self.doc.payments = [Record(mode_of_payment="Cash", amount=5000, custom_tender_received=1)]
        result = self.context()
        self.assertEqual(result["covered_amount"], 33000)
        self.assertEqual(result["balance_due"], 0)

    def test_context_retains_verified_room_for_ineligible_quote(self):
        for quote in ({"meal_plan": "Breakfast", "currency": "USD"}, {"meal_plan": None}):
            with self.subTest(quote=quote):
                self.quote.return_value = quote
                result = self.context()
                self.assertEqual(result["reservation"], "Stay")
                self.assertTrue(result["posting_allowed"])
                self.assertEqual(result["package"]["status"], "unavailable")
                self.assertEqual((result["covered_amount"], result["balance_due"]), (0, 38000))

    def test_quote_validation_keeps_room_but_permission_errors_propagate(self):
        self.f.ValidationError = ValueError
        self.quote.side_effect = ValueError("Stay is ineligible for a package")
        result = self.context()
        self.assertTrue(result["posting_allowed"])
        self.assertEqual((result["package"]["status"], result["covered_amount"]), ("unavailable", 0))
        self.quote.side_effect = PermissionError("Staff access required")
        with self.assertRaises(PermissionError):
            self.context()

    def test_context_verifies_proposed_room_split(self):
        self.doc.docstatus = 0
        self.doc.grand_total = 100
        self.match.side_effect = lambda amount, **kwargs: dict(
            self.match.return_value, posting_allowed=amount <= 50, override_required=amount > 50)
        result = self.api.room_context(self.doc.name, "101", room_charge_amount=30)
        self.assertTrue(result["posting_allowed"])
        self.assertEqual(result["verified_amount"], 30)

    def test_context_includes_dialog_tip_in_credit_but_not_coverage(self):
        self.doc.docstatus = 0
        self.doc.grand_total = 100
        result = self.api.room_context(self.doc.name, "101", room_charge_amount=110, tip=10)
        self.match.assert_called_once_with(pos_profile="Till", room="101", amount=110, currency="UGX")
        self.assertEqual((result["verified_amount"], result["covered_amount"]), (110, 100))
        self.assertEqual((result["tip_excluded"], result["balance_due"]), (10, 10))

    def test_context_quotes_only_selected_shared_stay(self):
        self.doc.docstatus = 0
        candidates = [dict(room_number="101", reservation=stay, guest_name="Smith") for stay in ("Other", "Stay")]
        self.match.return_value = {"matches": candidates}
        for query in ("Smith", "101"):
            result = self.api.room_context(self.doc.name, query)
            self.assertEqual(result["matches"], candidates)
            self.assertFalse(result.get("posting_allowed"))
        self.assertEqual(self.match.call_args_list[0].kwargs["surname"], "Smith")
        self.split.execute_doc.assert_not_called()
        result = self.api.room_context(self.doc.name, "101", reservation="Stay")
        self.assertEqual(result["reservation"], "Stay")
        self.assertEqual(result["package"]["status"], "available")
        self.split.execute_doc.assert_called_once()

    def test_vat_preview_uses_gross_coverage(self):
        self.doc.docstatus = 0
        quote = self.api.preview(self.doc.name, "101")
        self.quote.assert_called_once_with(reservation="Stay", business_date=self.doc.posting_date,
                                          company=self.doc.company, outlet=self.doc.pos_profile)
        self.assertEqual(quote["covered_amount"], 38000)
        self.assertEqual(quote["remaining_allowance"], 32203)
        self.split.execute_doc.assert_called_once_with(self.doc)

    def test_preview_prices_an_over_limit_stay_with_override_required(self):
        self.doc.docstatus = 0
        self.match.return_value.update(posting_allowed=False, override_required=True)
        quote = self.api.preview(self.doc.name, "101")
        self.assertEqual((quote["reservation"], quote["covered_amount"]), ("Stay", 38000))
        self.split.execute_doc.assert_called_once_with(self.doc)

    def test_saved_tip_is_removed_only_from_in_memory_breakfast_quote(self):
        self.doc.docstatus = 0
        self.doc.custom_charged_tip = 2000
        self.doc.grand_total += 2000
        self.doc.taxes = [Record(account_head="VAT"), Record(account_head="Staff Tips")]
        def check_basis(doc):
            self.assertEqual(doc.grand_total, 38000)
            self.assertEqual(doc.payments[0]["amount"], 38000)
            self.assertEqual([row.account_head for row in doc.taxes], ["VAT"])
        self.split.execute_doc.side_effect = check_basis
        self.api.preview(self.doc.name, "101")

    def test_posted_check_accepts_gross_coverage(self):
        self.api.validate(self.doc)
        self.quote.assert_called_once_with(reservation="Stay", business_date=self.doc.posting_date,
                                          company=self.doc.company, outlet=self.doc.pos_profile)

    def test_prepare_converts_only_package_rows(self):
        rows = [Record(mode_of_payment="Package Allowance", amount=38000), Record(mode_of_payment="Card", amount=100)]
        self.assertEqual(self.api.prepare(self.doc, self.profile, rows),
                         [dict(mode_of_payment="Room Charge", amount=38000), rows[1]])
        self.assertEqual(self.doc.custom_requested_package_allowance, 38000)

    def test_disabled_hotel_scripts_refuse_conversion(self):
        self.f.db.exists.return_value = False
        with self.assertRaisesRegex(ValueError, "unavailable"):
            self.api.configured_mode(self.profile)

    def test_each_enabled_document_event_is_required(self):
        for name, event in [
            ("Package Allowance - POS Room Charge Split", "Before Validate"),
            ("Package Allowance - POS Consumption Post", "After Submit"),
            ("Package Allowance - POS Consumption Reverse", "After Cancel"),
        ]:
            with self.subTest(event=event):
                missing = {"name": name, "doctype_event": event, "disabled": 0,
                           "reference_doctype": "POS Invoice", "script_type": "DocType Event"}
                self.f.db.exists.side_effect = lambda dt, filters: filters != missing
                self.assertIsNone(self.api.bridge_mode(self.profile, ["Room Charge"]))

    def test_switching_to_cash_clears_previous_request(self):
        cash = [Record(mode_of_payment="Cash", amount=38000)]
        self.assertEqual(self.api.prepare(self.doc, self.profile, cash), cash)
        self.assertEqual(self.doc.custom_requested_package_allowance, 0)

    def test_all_room_tipped_settlement_has_one_rounded_clearing_row(self):
        self.doc.precision = lambda field: 3
        self.doc.currency = "KWD"
        self.doc.custom_charged_tip = 1
        rows = [Record(mode_of_payment="Package Allowance", amount="12.345"),
                Record(mode_of_payment="Room Charge", amount="3.1114", reference_no="108")]
        prepared = self.api.prepare(self.doc, self.profile, rows)
        self.assertEqual(prepared, [dict(mode_of_payment="Room Charge", amount=15.456, reference_no="108")])
        self.assertEqual(str(self.doc.custom_requested_package_allowance), "12.345")

    def test_prepare_refuses_conflicting_room_charge_references(self):
        rows = [Record(mode_of_payment="Package Allowance", amount=38000),
                Record(mode_of_payment="Room Charge", amount=2000, reference_no="RC-1"),
                Record(mode_of_payment="Room Charge", amount=1000, reference_no="RC-2")]
        with self.assertRaisesRegex(ValueError, "Room Charge references must match"):
            self.api.prepare(self.doc, self.profile, rows)

    def test_prepare_refuses_foreign_currency_room_charge(self):
        rows = [Record(mode_of_payment="Package Allowance", amount=38000),
                Record(mode_of_payment="Room Charge", amount=2000, custom_tender_currency="USD")]
        with self.assertRaisesRegex(ValueError, "Room Charge in the check currency"):
            self.api.prepare(self.doc, self.profile, rows)

    def test_prepare_refuses_negative_room_charge(self):
        rows = [Record(mode_of_payment="Package Allowance", amount=38000),
                Record(mode_of_payment="Room Charge", amount=-1000)]
        with self.assertRaisesRegex(ValueError, "Enter a valid Room Charge amount"):
            self.api.prepare(self.doc, self.profile, rows)

    def test_submit_refuses_a_rolled_business_date(self):
        self.date.return_value = "2026-12-06"
        with self.assertRaisesRegex(ValueError, "business date"):
            self.api.validate(self.doc)

    def test_old_requested_amount_does_not_lock_draft(self):
        self.doc.docstatus = 0
        self.date.return_value = "2026-12-06"
        self.api.validate(self.doc)
        self.date.assert_not_called()

    def test_rounding_uses_currency_precision(self):
        self.doc.precision = lambda field: 0  # UGX
        self.doc.custom_requested_package_allowance = 38000.12
        self.doc.custom_package_allowance_applied = 37999.88
        self.api.validate(self.doc)

    def test_excess_on_room_charge_with_more_coverage_explains_split(self):
        self.doc.custom_requested_package_allowance = 30000
        with self.assertRaisesRegex(ValueError, "Room Charge.*Cash or Card"):
            self.api.validate(self.doc)

    def test_tip_tax_must_never_be_cleared_against_package(self):
        self.quote.return_value["remaining_allowance"] = 50000
        self.doc.custom_charged_tip = 2000
        self.doc.custom_package_allowance_policy = '{"tax_breakdown":[{"account_head":"Staff Tips","tax_amount":1000}]}'
        self.doc.grand_total += 2000
        self.doc.payments[0].amount += 2000
        with self.assertRaisesRegex(ValueError, "tip"):
            self.api.validate(self.doc)

    def test_tip_and_excess_covered_separately_from_breakfast(self):
        for mode, excess in [("Cash", 12000), ("Card", 12000), ("Room Charge", 12000), ("Card", 0)]:
            with self.subTest(mode=mode, excess=excess):
                self.doc.custom_charged_tip = 2000
                self.doc.grand_total = 38000 + excess + 2000
                self.doc.custom_package_allowance_policy = '{"tax_breakdown":[{"account_head":"VAT","tax_amount":5797}]}'
                self.doc.payments = [Record(mode_of_payment="Room Charge", amount=38000),
                                     Record(mode_of_payment=mode, amount=excess + 2000)]
                self.api.validate(self.doc)

    def test_allowance_gate_uses_service_day_after_midnight(self):
        """Post-midnight checks (posting_date 12-11, custom_service_date 12-10) must match hotel business date 12-10."""
        self.date.return_value = "2026-12-10"

        with self.subTest("validate_post_midnight_custom_service_date"):
            self.doc.docstatus = 1
            self.doc.posting_date = "2026-12-11"
            self.doc.custom_service_date = "2026-12-10"
            self.api.validate(self.doc)
            self.quote.assert_called_with(
                reservation="Stay",
                business_date="2026-12-10",
                company=self.doc.company,
                outlet=self.doc.pos_profile,
            )

        with self.subTest("room_context_post_midnight_active_and_future_valid_from"):
            self.doc.docstatus = 0
            self.doc.posting_date = "2026-12-11"
            self.doc.custom_service_date = "2026-12-10"
            self.quote.return_value = {
                "meal_plan": "Breakfast",
                "currency": "UGX",
                "remaining_allowance": 32203,
                "valid_from": "2026-12-10",
            }
            active = self.api.room_context(self.doc.name, "101")
            self.assertEqual(active["package"]["status"], "available")
            self.assertEqual(active["covered_amount"], 38000)

            # Package valid starting tomorrow's business date (12-11) is still "future" during 12-10 service day.
            self.quote.return_value = {
                "meal_plan": "Breakfast",
                "currency": "UGX",
                "remaining_allowance": 32203,
                "valid_from": "2026-12-11",
            }
            future = self.api.room_context(self.doc.name, "101")
            self.assertEqual(future["package"]["status"], "future")
            self.assertEqual(future["covered_amount"], 0)

        with self.subTest("fallback_to_service_date_when_custom_service_date_absent"):
            self.doc.docstatus = 1
            self.doc.pop("custom_service_date", None)
            self.doc.service_date = "2026-12-10"
            self.doc.posting_date = "2026-12-11"
            self.quote.return_value = {"meal_plan": "Breakfast", "currency": "UGX", "remaining_allowance": 32203}
            self.api.validate(self.doc)

    def _move_receipt_to_v2_child_table(self, **overrides):
        """Migrate self.doc from v1 header fields to SiteOps #12779 v2 companion child table."""
        fields = (
            "custom_package_allowance_ref",
            "custom_package_allowance_applied",
            "custom_package_overage_amount",
            "custom_package_allowance_mode",
            "custom_package_allowance_allocations",
            "custom_package_allowance_policy",
            "custom_package_allowance_refs",
            "custom_package_allowance_currency",
        )
        row = Record()
        for field in fields:
            val = self.doc.pop(field, None)
            if val is not None:
                row[field] = val
        row.update(overrides)
        self.doc.custom_package_allowance_detail = [row]
        return row

    def test_v2_child_table_room_context_preview_and_balance(self):
        line = {"item": "BR-1", "qty": 1, "amount": 38000, "covered": 38000, "reason": "ELIGIBLE"}
        self.doc["items"] = [Record(item_code="BR-1", item_name="House Breakfast")]
        self._move_receipt_to_v2_child_table(
            custom_package_allowance_ref="RPA-001",
            custom_package_allowance_applied=38000,
            custom_package_allowance_policy=json.dumps({"line_reasons": [line]}),
        )
        stay, remaining = self.api.allowance_balance(self.doc)
        self.assertEqual((stay, remaining), ("Stay", 32203))
        self.f.db.get_value.assert_called_with("Reservation Package Allowance", "RPA-001", "reservation")

        ctx = self.context()
        self.assertEqual(ctx["covered_amount"], 38000)
        self.assertEqual(ctx["balance_due"], 0)
        self.assertEqual(ctx["lines"], [{**line, "item_name": "House Breakfast"}])

        prev = self.api.preview(self.doc.name, "101")
        self.assertEqual(prev["reservation"], "Stay")
        self.assertEqual(prev["remaining_allowance"], 32203)
        self.assertEqual(prev["covered_amount"], 38000)

    def test_v2_child_table_validate_accepts_meal_and_tip_split(self):
        self.doc.docstatus = 1
        self.doc.custom_charged_tip = 2000
        self.doc.grand_total = 40000
        self.doc.payments = [
            Record(mode_of_payment="Room Charge", amount=38000),
            Record(mode_of_payment="Cash", amount=2000),
        ]
        self._move_receipt_to_v2_child_table(
            custom_package_allowance_ref="RPA-001",
            custom_package_allowance_applied=38000,
            custom_package_allowance_policy='{"tax_breakdown":[{"account_head":"VAT","tax_amount":5797}]}',
        )
        self.api.validate(self.doc)

    def test_v2_child_table_validate_rejects_tip_absorbed_in_policy(self):
        self.doc.docstatus = 1
        self.doc.custom_charged_tip = 2000
        self.doc.grand_total = 40000
        self.doc.payments = [Record(mode_of_payment="Room Charge", amount=40000)]
        self._move_receipt_to_v2_child_table(
            custom_package_allowance_ref="RPA-001",
            custom_package_allowance_applied=38000,
            custom_package_allowance_policy='{"tax_breakdown":[{"account_head":"Staff Tips","tax_amount":1000}]}',
        )
        with self.assertRaisesRegex(ValueError, "tip"):
            self.api.validate(self.doc)

    def test_v2_child_table_zero_default_legacy_headers_do_not_trigger_mixed_error(self):
        """Transition sites may still carry 0/empty legacy header columns alongside v2 child rows."""
        self.doc.docstatus = 1
        self._move_receipt_to_v2_child_table(
            custom_package_allowance_ref="RPA-001",
            custom_package_allowance_applied=38000,
        )
        self.doc.custom_package_allowance_applied = 0.0
        self.doc.custom_package_allowance_ref = ""
        self.api.validate(self.doc)

    def test_v2_child_table_rejects_multiple_rows_fail_closed(self):
        self._move_receipt_to_v2_child_table()
        self.doc.custom_package_allowance_detail.append(Record(custom_package_allowance_ref="RPA-002"))
        with self.assertRaisesRegex(ValueError, "HSP-PKG-DETAIL"):
            self.api.validate(self.doc)

    def test_v2_child_table_rejects_mixed_header_and_companion_rows_fail_closed(self):
        self.doc.custom_package_allowance_detail = [Record(
            custom_package_allowance_ref="RPA-001",
            custom_package_allowance_applied=38000,
        )]
        # self.doc still retains non-empty v1 header fields from setUp()
        with self.assertRaisesRegex(ValueError, "HSP-PKG-DETAIL"):
            self.api.validate(self.doc)
