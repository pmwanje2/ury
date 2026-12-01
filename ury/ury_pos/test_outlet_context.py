import unittest
from datetime import datetime
from unittest.mock import patch

from ury.ury_pos import test_multi_outlet_switcher as fixtures


class TestShiftState(unittest.TestCase):
    def assert_state(self, now, expected, cutoff=None, pinned="2026-12-01", deadline="2026-12-02 00:00:00"):
        store, frappe, context, _, _ = fixtures.TestMultiOutletSwitcherAndBusinessDate._env(self)
        shift = {"period_start_date": "2026-12-01 10:00:00", "custom_business_date": pinned}
        with patch.object(context, "get_profile_active_shift", return_value=shift):
            frappe.utils.now_datetime = lambda: datetime.fromisoformat(now)
            if cutoff:
                frappe.get_meta = lambda dt: fixtures.Row(has_field=lambda key: key == "custom_business_day_start")
                frappe.db.get_value = lambda *args: cutoff
                frappe.utils.get_time = lambda value: datetime.fromisoformat("2026-12-01 " + value).time()
            result = context.get_business_date_and_report_meta("Main Grill POS")
        self.assertEqual(result["business_date_state"], expected)
        self.assertEqual(result["expected_business_date"], "2026-12-01" if cutoff and now[11:19] < cutoff else now[:10])
        self.assertEqual(result["shift_post_until"], deadline)
        return result

    def test_current(self):
        self.assert_state("2026-12-01 23:00:00", "current")

    def test_lagging(self):
        self.assert_state("2026-12-01 12:00:00", "expired", pinned="2026-11-30", deadline="2026-12-01 00:00:00")

    def test_expiring(self):
        self.assert_state("2026-12-01 23:01:00", "expiring")

    def test_expired(self):
        self.assert_state("2026-12-02 00:00:01", "expired")

    def test_exact_native_boundary(self):
        self.assert_state("2026-12-02 00:00:00", "expired")

    def test_cutoff_boundary(self):
        self.assert_state("2026-12-02 04:00:01", "expired", cutoff="04:00:00", deadline="2026-12-02 04:00:00")

    def test_outlet_reports_when_a_pinned_day_will_lag(self):
        result = self.assert_state("2026-12-01 14:00:00", "current", cutoff="04:00:00", deadline="2026-12-02 04:00:00")
        self.assertIsNone(result["business_date_lagging_at"])

    def test_check_age_rules(self):
        _, frappe, context, _, _ = fixtures.TestMultiOutletSwitcherAndBusinessDate._env(self)
        class Rule(fixtures.Row):
            def as_dict(self):
                return dict(self)
        rules = [Rule(alert_type="Check Age Warning", branch=None, enabled=1, threshold_minutes=15),
                 Rule(alert_type="Check Age Warning", branch="Bar", enabled=1, threshold_minutes=30),
                 Rule(alert_type="Check Age Critical", branch="Bar", enabled=1, threshold_minutes=45)]
        frappe.get_single = lambda dt: fixtures.Row(custom_alerts=rules)
        for branch, warning, critical in [("Bar", 30, 45), ("Cafe", 15, None), (None, 15, None)]:
            frappe.get_cached_value.return_value = branch
            result = context._check_age_thresholds("Till")
            self.assertEqual(result.get("check_age_warning_minutes"), warning)
            self.assertEqual(result.get("check_age_critical_minutes"), critical)
        rules.clear()
        self.assertIsNone(context._check_age_thresholds("Till").get("check_age_warning_minutes"))

    def hotel_fixture(self):
        _, frappe, context, api, _ = fixtures.TestMultiOutletSwitcherAndBusinessDate._env(self)
        from ury.ury_pos import business_date
        frappe.utils.now_datetime = lambda: datetime(2026, 12, 2, 5)
        self.enterContext(patch.object(business_date, "property_business_date", return_value="2026-12-01"))
        return frappe, context, api

    def test_get_shift_state_audit_overdue(self):
        _, _, api = self.hotel_fixture()
        state = api.get_shift_state("Main Grill POS")
        self.assertEqual(state["business_date_state"], "audit_overdue")
        self.assertEqual(state["calendar_business_date"], "2026-12-02")

    def test_opening_preview_overdue(self):
        _, _, api = self.hotel_fixture()
        with patch.object(api, "_get_allowed_pos_profiles", return_value=[{"name":"Main Grill POS"}]):
            result = api.get_pos_opening_screen_data("Main Grill POS")
        self.assertTrue(result["audit_overdue"])
        self.assertEqual(result["business_date_preview"], "2026-12-01")
        self.assertEqual(result["expected_business_date"], "2026-12-01")
        self.assertFalse(result["business_date_closed"])

    def test_preflight_closed(self):
        _, context, api = self.hotel_fixture()
        with patch.object(context, "get_profile_active_shift", return_value={
            "custom_business_date": "2026-11-30", "period_start_date": "2026-12-01 15:00:00"
        }):
            state = api.get_shift_state("Main Grill POS")
        self.assertEqual(state["business_date_state"], "closed")
        self.assertIsNone(state["shift_post_until"])
        self.assertEqual(state["shift_end_reason"], "night_audit")

    def test_preflight_checks_access(self):
        _, _, api = self.hotel_fixture()
        with self.assertRaises(fixtures.NotPermitted):
            api.get_shift_state("VIP Lounge POS")

    def test_unbilled_queries_exclude_empty_table(self):
        import sqlite3
        from contextlib import closing

        _, frappe, _, api, _ = fixtures.TestMultiOutletSwitcherAndBusinessDate._env(self)
        queries = []
        frappe.db.sql = lambda query, *args, **kwargs: queries.append(query) or []
        with patch.object(api, "getBranch", return_value="Branch"):
            api.getInvoiceForCashier("Unbilled", frappe.session.user, 20, 0)
            api.getPosInvoice("Unbilled", 20, 0)
        where_clauses = [q.split("WHERE")[1].split("ORDER BY")[0] for q in queries if "invoice_printed = 0" in q]
        self.assertEqual(len(where_clauses), 2)
        with closing(sqlite3.connect(":memory:")) as db:
            db.execute("CREATE TABLE checks(branch, status, cashier, invoice_printed, restaurant_table)")
            for table in (None, "", "T1"):
                db.execute("INSERT INTO checks VALUES ('Branch','Draft','cashier',0,?)", [table])
            for where in where_clauses:
                params = ["Branch", "Draft", "cashier"] if "cashier = " in where else ["Branch", "Draft"]
                result = db.execute("SELECT restaurant_table FROM checks WHERE " + where.replace("%s", "?"), params)
                self.assertEqual(result.fetchall(), [("T1",)])
