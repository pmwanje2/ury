import json
from pathlib import Path
import unittest
from unittest.mock import patch

from ury.ury_pos import test_void_sent_and_cancel as fixture


class TestVoidReporting(unittest.TestCase):
    setUp = fixture.TestSentItemVoidAndCancelOrder.setUp

    def test_desk_cancellation_scope(self):
        path = next(Path(__file__).resolve().parents[1].glob("ury/report/cancelled_kot*/*.json"))
        sql = json.loads(path.read_text())["query"]
        for field in ("'Cancelled'", "'Partially cancelled'", "disposition"):
            self.assertIn(field, sql)
        self.assertNotIn("GROUP BY \n    owner.invoice", sql)

    def test_manager_totals(self):
        from ury.ury.report_api.void_reporting import summarize
        events = [dict(invoice="A", reason_code="R", requested_by="C", approved_by="M",
                       void_type=kind, voided_amount=value, in_sales_ledger=int(kind.startswith("Post")))
                  for kind, value in [("Item Void", 20), ("Cancelled Check", 30),
                                      ("Cancelled Check", 10), ("Post-Close Reversal", 90)]]
        for gross, pct in [(3000, 2), (0, 0)]:
            summary = summarize(events, gross)
            self.assertEqual((summary["count"], summary["total_void_value"], summary["void_pct_gross"]), (2, 60, pct))
            self.assertEqual(summary["post_close_reversal_count"], 1)
            for group in ("by_reason", "by_employee", "by_approver"):
                self.assertEqual(summary[group][0]["value"], 60)

    def test_staff_denied(self):
        from ury.ury.report_api.void_reporting import report
        for role in ("URY Cashier", "URY Captain"):
            with patch.object(self.h.frappe, "get_roles", return_value=[role]):
                for tab in ("voided_items", "cancelled_checks"):
                    with self.assertRaises(self.h.frappe.PermissionError):
                        report("2026-01-01", "2026-01-01", tab=tab)

    def test_review_items_are_advisory(self):
        from ury.ury.report_api.void_reporting import review_items
        items = review_items(dict(count=3, total_void_value=100, manager_pin_count=1), 2, "West", "2026-01-01")
        self.assertEqual([(i["key"], i["count"], i["blocking"]) for i in items],
                         [("void_review", 3, False), ("void_dispositions", 2, False)])
        self.assertTrue(all(i["href"] for i in items))

    def test_check_details_prefer_recorded_approver_and_business_date(self):
        from ury.ury.report_api.void_reporting import check_row
        doc = dict(name="A", custom_business_date="2026-01-01", posting_date="2026-01-02",
                   modified_by="editor", custom_return_approver="manager", grand_total=99)
        lines = [dict(void_type="Cancelled Check", qty_voided=2, voided_amount=40, approved_by="manager")]
        row = check_row(doc, lines)
        self.assertEqual((row["date"], row["cancelled_by"], row["item_count"], row["cancelled_value"]),
                         ("2026-01-01", "manager", 2, 40))
