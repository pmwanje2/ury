import unittest
from contextlib import nullcontext
from datetime import datetime, time
from unittest.mock import Mock, patch

import frappe
from ury.ury_pos import business_date as bd


class TestBusinessDateRollover(unittest.TestCase):
    def test_deadlines(self):
        start = datetime(2026, 12, 1, 2, 30)
        self.assertEqual(bd.posting_deadline(start, None, time(4), None), start.replace(hour=4, minute=0))
    def test_closed_deadline(self):
        start = datetime(2026, 12, 1, 2, 30)
        self.assertEqual(bd.posting_deadline(start, "2026-11-30", time(4), "2026-12-01"), start)

    def setUp(self):
        self.opening = frappe._dict(name="S", pos_profile="Bar", user="cashier", status="Open", docstatus=1,
            period_start_date=datetime(2026,12,1,1), custom_business_date="2026-11-30")
        self.db = self.enterContext(patch.object(frappe, "db", new=Mock()))
        self.db.get_value.side_effect = lambda dt,*a,**kw: {"POS Opening Entry":self.opening,
            "POS Profile":"Branch", "Branch":"Hotel", "Property":"2026-12-01"}.get(dt)
        self.enterContext(patch.object(frappe, "session", frappe._dict(user="cashier")))
        self.enterContext(patch.object(frappe.utils, "now_datetime", return_value=datetime(2026,12,1,5)))
        self.enterContext(patch.object(frappe, "get_meta", return_value=Mock(has_field=lambda field: True)))
        self.enterContext(patch.object(frappe, "get_all", side_effect=lambda dt,**kw: {
            "Branch":["Branch"], "POS Profile":["Bar"], "POS Opening Entry":["S"], "POS Invoice":["D"]}[dt]))
        self.comment = self.enterContext(patch.object(frappe, "get_doc"))
        self.publish = self.enterContext(patch.object(frappe, "publish_realtime"))
        self.db.sql.return_value = []
        self.enterContext(patch.object(bd, "_roll_connection", return_value=nullcontext(), create=True))
        self.access = self.enterContext(patch("ury.ury_pos.outlet_context.assert_outlet_access"))

    def run_callback(self):
        bd.on_business_date_rolled("Hotel","2026-11-30","2026-12-01")
        self.db.after_commit.add.call_args.args[0]()

    def test_night_audit_transaction_only_registers_callback(self):
        bd.on_business_date_rolled("Hotel","2026-11-30","2026-12-01")
        self.db.after_commit.add.assert_called_once()
        self.assertEqual(len(self.db.mock_calls), 1)
        self.publish.assert_not_called()

    def test_savepoint_rollback_no_broadcast(self):
        self.db.get_value.side_effect = lambda dt,*a,**kw: "2026-11-30" if dt == "Property" else self.fail(dt)
        self.run_callback()
        self.db.set_value.assert_not_called()
        self.publish.assert_not_called()

    def test_retry_after_snapshot_error(self):
        self.db.sql.side_effect = [Exception(1020,"Record has changed since last read"), []]
        self.run_callback()
        self.db.rollback.assert_called_once()
        self.publish.assert_called_once()

    def test_unrecoverable_roll_logs_and_does_not_broadcast(self):
        self.db.sql.side_effect = ValueError("roll failed")
        with patch.object(frappe, "log_error") as log:
            self.run_callback()
        log.assert_called_once()
        self.publish.assert_not_called()

    def test_outlet_denial_before_lock(self):
        self.access.side_effect = PermissionError
        with self.assertRaises(PermissionError):
            bd.roll_forward_unposted_shift("S")
        self.assertFalse(any(c.kwargs.get("for_update") for c in self.db.get_value.call_args_list))

    def test_roll_hook(self):
        self.run_callback()
        self.db.set_value.assert_any_call("POS Opening Entry", "S", {"custom_business_date":"2026-12-01",
            "custom_business_date_rolled_from":"2026-11-30"})
        self.assertTrue(any(c.kwargs.get("for_update") for c in self.db.get_value.call_args_list))
        self.db.set_value.assert_any_call("POS Invoice", {"name":"D","pos_profile":"Bar","docstatus":0},
            "custom_business_date","2026-12-01")
        self.comment.return_value.insert.assert_called_once()
        self.publish.assert_called_once_with("business_date_update_Branch",
            {"branch":"Branch","property":"Hotel","business_date":"2026-12-01"},after_commit=False)
        self.assertNotIn("FOR UPDATE", self.db.sql.call_args.args[0].upper())
        self.db.commit.assert_called()

    def test_hook_skips_posted_and_expired(self):
        self.db.sql.return_value = [(1,)]
        self.run_callback()
        self.db.sql.return_value = []
        self.opening.period_start_date = datetime(2026,11,30,5)
        self.run_callback()
        self.db.set_value.assert_not_called()
        self.assertEqual(self.publish.call_count, 2)

    def test_holder_roll_forward(self):
        self.opening.user = "Cashier"
        bd.roll_forward_unposted_shift("S")
        self.assertEqual(self.db.set_value.call_count, 2)
        self.publish.assert_called_once()

    def test_holder_cannot_roll_with_postings(self):
        self.db.sql.return_value = [(1,)]
        with patch.object(frappe, "_", side_effect=str), patch.object(frappe, "throw", side_effect=ValueError), self.assertRaises(ValueError):
            bd.roll_forward_unposted_shift("S")
        self.db.set_value.assert_not_called()

    def test_another_cashier_cannot_roll(self):
        self.opening.user = "another"
        with patch.object(frappe, "_", side_effect=str), patch.object(frappe, "get_roles", return_value=[]), patch.object(frappe, "throw", side_effect=PermissionError), self.assertRaises(PermissionError):
            bd.roll_forward_unposted_shift("S")
        self.db.set_value.assert_not_called()
