import unittest
from datetime import datetime, time
from unittest.mock import Mock, patch

import frappe
from ury.ury_pos import business_date as bd


class TestBusinessDateRollover(unittest.TestCase):
    def test_deadlines(self):
        start = datetime(2026, 12, 1, 2, 30)
        self.assertEqual(bd.posting_deadline(start, None, time(4), None), start.replace(hour=4, minute=0))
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
            "Branch":["Branch"], "POS Profile":["Bar"], "POS Opening Entry":["S"]}[dt]))
        self.comment = self.enterContext(patch.object(frappe, "get_doc"))
        self.publish = self.enterContext(patch.object(frappe, "publish_realtime"))
        self.db.sql.return_value = []

    def test_roll_hook(self):
        bd.on_business_date_rolled("Hotel","2026-11-30","2026-12-01")
        self.assertTrue(any(c.args[0]=="POS Opening Entry" for c in self.db.set_value.call_args_list))
        self.assertTrue(any(c.args[0]=="POS Invoice" for c in self.db.set_value.call_args_list))
        self.comment.return_value.insert.assert_called_once()
        self.publish.assert_called_once_with("business_date_update_Branch",
            {"branch":"Branch","property":"Hotel","business_date":"2026-12-01"},after_commit=True)

    def test_hook_skips_posted_and_expired(self):
        self.db.sql.return_value = [(1,)]
        bd.on_business_date_rolled("Hotel","2026-11-30","2026-12-01")
        self.db.sql.return_value = []
        self.opening.period_start_date = datetime(2026,11,30,5)
        bd.on_business_date_rolled("Hotel","2026-11-30","2026-12-01")
        self.db.set_value.assert_not_called()
        self.assertEqual(self.publish.call_count, 2)

    def test_holder_roll_forward(self):
        bd.roll_forward_unposted_shift("S")
        self.assertEqual(self.db.set_value.call_count, 2)
        self.publish.assert_called_once()
