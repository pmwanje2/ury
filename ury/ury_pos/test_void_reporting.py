import importlib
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

    def test_scoped_report_filters_before_pagination(self):
        from ury.ury.report_api import sales, void_reporting
        events = [dict(invoice="A", requested_by=user, approved_by="M", reason_code="R",
                       void_type="Item Void", voided_amount=value, item_name="Soup", qty_before=2, qty_after=1)
                  for user, value in [("Alice", 5), ("Bob", 10), ("Alice", 20)]]
        with patch.object(void_reporting.void_events, "audit_access", return_value=True), \
             patch.object(void_reporting, "validate_date_range"), \
             patch.object(void_reporting, "_read", return_value=(events, [], 500)) as read:
            result = sales.get_cancelled_invoices("2026-01-01", "2026-01-02", "West", page_size=1,
                        tab="voided_items", pos_profile="Bar", reason="R", requester="Alice", search="sOuP")
        read.assert_called_once_with("2026-01-01", "2026-01-02", "West", "Bar")
        self.assertEqual(len(result["rows"]), 1)
        self.assertEqual(result["pagination"]["total_pages"], 2)
        self.assertEqual(result["summary"]["total_void_value"], 25)
        self.assertFalse(result["rows"][0]["reconstructed"])

    def test_close_checklist_includes_nonblocking_reviews_with_no_events(self):
        from ury.ury.report_api import day_close, void_reporting
        void_events = importlib.import_module("ury.ury_pos.void_events")
        with patch.object(day_close, "require_manager"), \
             patch.object(void_events, "audit_access", return_value=True), \
             patch.object(self.h.frappe, "has_permission", return_value=True), \
             patch.object(self.h.frappe, "get_all", return_value=[]), \
             patch.object(self.h.frappe.db, "get_value", return_value="URY"), \
             patch.object(self.h.frappe.db, "count", create=True, return_value=0), \
             patch.object(self.h.frappe.db, "sql", return_value=[[2]]), \
             patch.object(void_reporting, "_read", return_value=([], [], 0)):
            result = day_close.get_close_day_checklist("West", "2026-01-01")
        items = {i["key"]: i for i in result["items"]}
        self.assertEqual(items["void_dispositions"]["count"], 2)
        self.assertEqual(items["void_review"]["count"], 0)
        self.assertFalse(items["void_review"]["blocking"] or items["void_dispositions"]["blocking"])

    def test_dashboard_shared_sales_cache_never_shares_audit_metrics(self):
        from datetime import datetime
        utils = importlib.import_module("frappe.utils")
        api = importlib.import_module("ury.ury_pos.api")
        for mod, key in [(utils, "datetime"), (utils, "today"), (api, "getBranch")]:
            self.enterContext(patch.object(mod, key, create=True))
        dashboard = importlib.import_module("ury.ury.api.ury_dashboard")
        events = importlib.import_module("ury.ury_pos.void_events")
        report = importlib.import_module("ury.ury.report_api.void_reporting")
        cached = {"sales": 500}
        with patch.object(dashboard, "_shift_metrics", return_value=cached), \
             patch.object(dashboard, "_business_day_bounds", return_value=(datetime(2026,1,1), None)), \
             patch.object(dashboard.frappe, "has_permission", return_value=True), \
             patch.object(events, "audit_access", side_effect=[True, False]), \
             patch.object(report, "_read", return_value=([dict(invoice="A", void_type="Item Void", voided_amount=10)], [], 500)):
            manager = dashboard.get_shift_metrics("West")
            cashier = dashboard.get_shift_metrics("West")
        self.assertEqual(manager["voids_today"]["void_pct_gross"], 2)
        self.assertEqual(cashier, {"sales": 500})
