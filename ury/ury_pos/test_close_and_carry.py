from unittest.mock import patch

from ury.ury_pos.test_till_close_controls import LoadedSlice2, FakeDoc, PermissionDenied


class TestCarry(LoadedSlice2):
    def setUp(self):
        super().setUp()
        from importlib import import_module
        dates = import_module("ury.ury_pos.business_date")
        self.enterContext(patch.object(dates, "frappe", self.frappe))

    def carry(self, state, token=None, carry=1, **options):
        self.store.pos_invoices["D"] = FakeDoc(dict(name="D", pos_profile="Main Till", docstatus=0,
            restaurant_table="B", grand_total=37), store=self.store)
        with patch.object(self.tc, "_carry_shift_state", return_value=state, create=True):
            return self.tc.close_till_with_controls("Main Till", "OPEN-MAIN-1",
                [{"mode_of_payment":"Cash","closing_amount":150000}], carry_open_checks=carry, carry_approval_token=token, **options)

    def test_closed_holder_carries(self):
        self.frappe.get_meta.return_value.has_field.return_value = True
        result = self.carry("closed")
        closing = self.cs.closings[result["name"]]
        self.assertTrue(closing.flags.pos_carry_open_checks)
        self.assertEqual(closing.custom_carried_open_checks, 1)
        self.assertEqual(closing.custom_carried_open_checks_amount, 37)
        self.assertEqual(closing.custom_carried_checks[0].pos_invoice, "D")
        self.assertEqual(closing.custom_carried_checks[0].grand_total, 37)
        self.assertEqual(result["next_opening_defaults"], [{"mode_of_payment":"Cash","opening_amount":150000}])

    def test_expired_holder_carries(self):
        self.assertEqual(self.carry("expired")["docstatus"], 1)

    def test_active_requires_pin(self):
        with self.assertRaises(PermissionDenied):
            self.carry("current")

    def test_active_with_supervisor_pin(self):
        self.override.mint("token", requester="cashier@example.com", approver="manager@example.com",
            privilege="close_other_till", pos_profile="Main Till", reference_name="OPEN-MAIN-1",
            claim={"action":"carry_open_checks","pos_profile":"Main Till","pos_opening_entry":"OPEN-MAIN-1",
                   "carried_open_checks":1,"carried_open_checks_amount":37})
        self.assertEqual(self.carry("current", "token")["docstatus"], 1)

    def test_force_close_freezes_check_details(self):
        self.store.pos_invoices["D"] = FakeDoc(dict(name="D", pos_profile="Main Till", docstatus=0,
            restaurant_table="B", grand_total=37), store=self.store)
        self.override.mint("token", requester="cashier@example.com", approver="manager@example.com",
            privilege="reopen_till", pos_profile="Main Till", reference_name="OPEN-MAIN-1",
            claim={"action":"force_close","pos_profile":"Main Till","pos_opening_entry":"OPEN-MAIN-1",
                   "reason":"Night audit","discard_pending_movements":False})
        result = self.tc.force_close_till("Main Till", "OPEN-MAIN-1",
            [{"mode_of_payment":"Cash","closing_amount":150000}], "Night audit", approval_token="token")
        closing = self.cs.closings[result["name"]]
        self.assertTrue(closing.flags.pos_carry_open_checks)
        self.assertTrue(closing.flags.pos_force_close)
        self.assertEqual(closing.custom_carried_open_checks_amount, 37)
        self.assertEqual(closing.custom_carried_open_checks, 1)
        self.assertEqual(closing.custom_carried_checks[0].pos_invoice, "D")

    def test_open_checks_code(self):
        with self.assertRaisesRegex(Exception, "POS-TILL-OPEN-CHECKS"):
            self.carry("current", carry=0)

    def test_variance_refusal_preserves_carry_token(self):
        with patch.object(self.tc, "_cash_variances_above_tolerance", side_effect=ValueError("variance")), \
                patch.object(self.tc, "_require_till_privilege") as require:
            with self.assertRaisesRegex(ValueError, "variance"):
                self.carry("current", "carry")
            require.assert_not_called()

    def test_other_holder_excluded_as_carry_approver(self):
        self.store.openings["OPEN-MAIN-1"].user = "other@example.com"
        with patch.object(self.tc, "_may_perform_till_privilege", return_value=True), \
                patch.object(self.tc, "_require_till_privilege", side_effect=PermissionDenied) as require:
            with self.assertRaises(PermissionDenied):
                self.carry("expired", "carry")
            self.assertIn("other@example.com", require.call_args.kwargs["excluded_approvers"])

    def test_preview_matches_full_carry_claim(self):
        for i in range(201):
            name = f"draft-{i}"
            self.store.pos_invoices[name] = FakeDoc(dict(name=name, pos_profile="Main Till",
                docstatus=0, restaurant_table="B", grand_total=0.15), store=self.store)
        with patch.object(self.tc, "_carry_shift_state", return_value="expired"):
            preview = self.tc.get_till_close_preview("Main Till", "OPEN-MAIN-1")
        self.assertEqual(preview["open_checks_amount"], 30.15)
        self.assertEqual(preview["open_checks_count"], 201)
        self.assertEqual(len(preview["open_checks"]), 201)
        self.assertEqual(preview["business_date_state"], "expired")
        self.assertFalse(preview["needs_carry_approval"])

    def check_real_carry_approval(self, use_picker):
        import sys
        from ury.ury_pos.test_override import TestOverrideContract, Invalid

        till_modules = {name: sys.modules[name] for name in ("frappe", "frappe.utils")}

        auth = TestOverrideContract()
        self.addCleanup(auth.doCleanups)
        auth.setUp()
        api = auth.api()
        self.enterContext(patch.object(self.tc, "_load_override_module", return_value=api))
        manager = "manager@example.test"
        cashier = "cashier@example.test"
        self.store.user_roles[cashier] = self.store.user_roles[self.store.current_user]
        self.store.user_branches[cashier] = self.store.user_branches[self.store.current_user]
        self.store.current_user = self.store.openings["OPEN-MAIN-1"].user = cashier
        auth.frappe.session.user = cashier
        auth.enroll(manager, "2468")
        reason = "Other: Carry lunch checks" if use_picker else "Carry lunch checks"
        if not use_picker:
            auth.store.reasons.clear()
        claim = dict(action="carry_open_checks", pos_profile="Main Till", pos_opening_entry="OPEN-MAIN-1",
                     carried_open_checks=1, carried_open_checks_amount=37)
        def authorise(payload):
            return api.authorise("Main Till", "close_other_till", manager, "2468",
                                 "POS Opening Entry", "OPEN-MAIN-1", payload)

        with self.assertRaisesRegex(Invalid, "POS-AUTH-REASON"):
            authorise(claim)
        token = authorise({**claim, "reason": reason})["token"]
        # Closing hooks import their Frappe services lazily during submit.
        self.enterContext(patch.dict(sys.modules, till_modules))
        with self.assertRaisesRegex(Invalid, "POS-AUTH-CHANGED"):
            self.carry("current", token, carry_reason=reason + " changed")
        result = self.carry("current", token, carry_reason=" " + reason + " ")
        self.assertEqual(self.cs.closings[result["name"]].docstatus, 1)
        self.assertEqual(len(auth.store.consumed_hashes), 1)

    def test_real_carry_free_text_reason(self):
        self.check_real_carry_approval(False)

    def test_real_carry_picker_reason(self):
        self.check_real_carry_approval(True)
