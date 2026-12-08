"""Reporting contracts using synthetic outlet grants and query inputs."""
from datetime import datetime
from unittest import TestCase
from unittest.mock import patch

import frappe
from ury.ury.api import dashboard as legacy, ury_dashboard as dash, ury_service_line as line
from ury.ury.report_api import void_reporting


class TestOutletRegressions(TestCase):
    def setUp(self):
        self.scope = dash.DashboardScope("mgr", "East", "A", "Till", (("East", "A"),))
        self.enterContext(patch("frappe.session", frappe._dict(user="staff")))
        self.enterContext(patch.object(dash, "get_datetime", return_value=datetime(2026, 1, 1)))
        self.roles = self.enterContext(patch("frappe.get_roles", return_value=[]))
        self.enterContext(patch("frappe.permissions.get_user_permissions", return_value={}))
        self.enterContext(patch.object(dash, "getBranch", return_value="East"))
        self.billing = self.enterContext(patch.object(dash, "_billing_outlet", return_value=None))
        self.rows = self.enterContext(patch("frappe.db.get_all", side_effect=self.outlets))
        self.cache = self.enterContext(patch("frappe.cache")).return_value
        self.cache.get_value.return_value = None
        self.sql = self.enterContext(patch("frappe.db.sql", return_value=[]))
        self.enterContext(patch.object(dash, "_day_parameters", return_value={"site_now": datetime(2026, 1, 1)}))

    def outlets(self, doctype, filters, fields=None, pluck=None):
        if doctype == "POS Profile User":
            return ["Till"] if "URY Cashier" in self.roles.return_value else []
        if doctype == "Branch":
            return [frappe._dict(name="East", company="A")]
        return [frappe._dict(name="Till", branch="East", company="A")]

    def test_cashier_till(self):
        self.roles.return_value = ["URY Cashier"]
        self.billing.return_value = dict(branch="East", pos_profile="Till", company="A")
        self.assertEqual(dash.dashboard_scope().pos_profiles, "Till")

    def test_profile_only_pairs(self):
        scope = dash._outlet_scope("mgr", None, None, "Till")
        self.assertEqual(scope.branch_companies, (("East", "A"),))
        self.assertEqual(scope.table_filters, {"branch": "East"})

    def department_query(self, index):
        with patch.object(dash, "dashboard_scope", return_value=self.scope):
            dash.get_department_activity()
        query, params = self.sql.call_args_list[index].args
        return query.replace("`", "").lower(), params

    def test_execution_profile(self):
        query, params = self.department_query(0)
        self.assertEqual(params.get("pos_profile"), "Till")
        for table in ("tabury kot ", "tabpos profile", "tabury production department"):
            self.assertIn(table, query)

    def test_work_order_ownership(self):
        query, _ = self.department_query(1)
        self.assertIn("wo.production_plan", query)
        self.assertIn("tabury sales plan", query)

    def test_kitchen_query_filters(self):
        from ury.ury.api.kitchen_ticket_history import owned_kots
        with patch("frappe.get_all", return_value=[]) as read:
            owned_kots(frappe, frappe._dict(name="Check"), active=True, filters={"pos_profile": "Till", "branch": "East"})
        for call in read.call_args_list:
            self.assertEqual(call.kwargs["filters"].get("pos_profile"), "Till")
            self.assertEqual(call.kwargs["filters"].get("branch"), "East")

    def test_disabled_profile_owner_evidence(self):
        def evidence(doctype, filters, fields):
            if doctype == "Branch":
                return [frappe._dict(name="East", company=None)]
            if doctype == "URY Restaurant":
                return []
            active = [frappe._dict(branch="East", company="A")]
            return active if filters.get("disabled") == 0 else active + [frappe._dict(branch="East", company="B")]
        self.rows.side_effect = evidence
        self.assertEqual(dash._outlet_scope("mgr", "East", None, None).company, "A")

    def test_manager_role(self):
        self.roles.return_value = ["Restaurant Manager"]
        self.assertEqual(dash.dashboard_scope(managers_only=True).tier, "mgr")

    def test_waiter_role(self):
        self.roles.return_value = ["URY Waiter"]
        self.assertEqual(dash.dashboard_scope().tier, "ops")
        self.billing.assert_not_called()

    def test_scoped_chart(self):
        self.sql.return_value = [frappe._dict(date="2026-01-01", sales=10, currency="USD")]
        with patch.object(legacy, "dashboard_scope", return_value=self.scope):
            chart = legacy.get_dashboard_charts()
        self.assertEqual(chart["sales_trend"], self.sql.return_value)
        for call in self.sql.call_args_list:
            self.assertEqual(call.args[1]["pos_profile"], "Till")

    def test_summary_excludes_sitewide_counts(self):
        with patch.object(legacy, "dashboard_scope", return_value=self.scope), patch.object(
            legacy, "dashboard_stats_for_scope", return_value={"total_tables": 2}
        ), patch("frappe.db.count", return_value=999), patch("frappe.db.exists", return_value=True):
            result = legacy.get_dashboard_summary()
        self.assertNotEqual(result.get("active_cashiers"), 999)
        self.assertNotEqual(result.get("total_menu_items"), 999)

    def test_void_currencies(self):
        rows = [dict(void_type="Item Void", voided_amount=value, currency=currency)
                for currency, value in [("USD", 10), ("EUR", 20)]]
        headers = [frappe._dict(name=currency, currency=currency, docstatus=1, is_return=0, grand_total=amount)
                   for currency, amount in [("USD", 100), ("EUR", 400)]]
        for row in rows:
            row["invoice"] = row["currency"]
        with patch.object(void_reporting, "report_scope", return_value={"branch": ["in", ["East"]]}), patch(
            "frappe.get_all", side_effect=[[frappe._dict(row) for row in rows], headers]
        ), patch("frappe.get_meta") as meta, patch("frappe.db.get_default", return_value=None), patch.object(
            void_reporting.void_events, "before_cutover", return_value=False
        ):
            meta.return_value.has_field.return_value = False
            result = void_reporting.day_summary("East", "2026-01-01")
        self.assertIsNone(result["total_void_value"])
        self.assertEqual({r["currency"]: (r["total_void_value"], r["void_pct_gross"])
                          for r in result["currency_breakdown"]}, {"USD": (10, 10), "EUR": (20, 5)})

    def test_all_outlet_running_low(self):
        now = datetime(2026, 1, 1, 14)
        with patch.object(line, "dashboard_scope", return_value=dash.DashboardScope("mgr", None, None)), patch.object(
            line, "_business_day_bounds", return_value=(now, now)
        ):
            line.get_running_low()
        self.assertIn("sell_rate", self.sql.call_args.args[0])
        self.assertIn("site_now", self.sql.call_args.args[1])

    def test_empty_day_sales(self):
        self.sql.side_effect = [[frappe._dict(invoice_count=0, currency=None, sales=None, covers=None)],
                                [frappe._dict(currency="USD", sales=100, covers=4)]]
        with patch.object(dash, "dashboard_scope", return_value=self.scope), patch.object(
            dash, "resolve_scope_currency", return_value="USD"
        ):
            result = dash.get_baseline_comparison()
        self.assertEqual((result["currency"], result["current"]["sales"], result["delta"]["sales_pct"]),
                         ("USD", 0, -100))

    def test_service_cache_tiers(self):
        for endpoint in (line.get_service_line, line.get_running_low):
            self.cache.get_value.return_value = ["warm"]
            with patch.object(line, "dashboard_scope", side_effect=[self.scope, self.scope._replace(tier="ops")]):
                endpoint()
                endpoint()
            manager, operational = self.cache.get_value.call_args_list[-2:]
            self.assertNotEqual(manager, operational)
