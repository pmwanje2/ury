from unittest.mock import patch

from ury.ury_pos.test_till_close_controls import LoadedSlice2, FakeDoc, PermissionDenied


class TestCarry(LoadedSlice2):
    def carry(self, state, token=None):
        self.store.pos_invoices["D"] = FakeDoc(dict(name="D", pos_profile="Main Till", docstatus=0,
            restaurant_table="B", grand_total=37), store=self.store)
        with patch.object(self.tc, "_carry_shift_state", return_value=state, create=True):
            return self.tc.close_till_with_controls("Main Till", "OPEN-MAIN-1",
                [{"mode_of_payment":"Cash","closing_amount":150000}], carry_open_checks=1, carry_approval_token=token)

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
            claim={"action":"carry_open_checks","pos_profile":"Main Till","pos_opening_entry":"OPEN-MAIN-1"})
        self.assertEqual(self.carry("current", "token")["docstatus"], 1)
