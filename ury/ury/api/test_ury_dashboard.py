from ury.ury.tests.dashboard_fixtures import mock_branch_companies
from unittest import TestCase

import frappe
from frappe.tests.utils import FrappeTestCase
from frappe.utils import get_datetime
from unittest.mock import patch, MagicMock
from ury.ury.api.ury_dashboard import (
    get_dashboard_stats,
    get_cancelled_invoices_count,
    get_baseline_comparison,
    get_department_activity,
    get_needs_attention,
    get_shift_metrics,
    get_baseline,
    get_floor_load,
    resolve_scope_currency,
)


from ury.ury.api.dashboard import get_dashboard_summary, get_recent_transactions


class TestDashboardVisibility(TestCase):
    def setUp(self):
        mock_branch_companies(self, {"West": "A", "South": "B"})
        read_outlet = frappe.db.get_all
        self.enterContext(patch("frappe.db.get_all", side_effect=lambda dt, **kw:
            [] if dt == "POS Profile User" else read_outlet(dt, **kw)))
        self.session = self.enterContext(patch("frappe.session", frappe._dict(user="staff")))
        self.roles = self.enterContext(patch("frappe.get_roles", return_value=[]))
        self.grants = self.enterContext(patch("frappe.permissions.get_user_permissions", return_value={}))
        self.outlet = self.enterContext(patch("ury.ury_pos.outlet_context.resolve_active_pos_profile", return_value=None))
        self.cache = self.enterContext(patch("frappe.cache")).return_value
        entries = {}
        self.cache.get_value.side_effect = entries.get
        self.cache.set_value.side_effect = lambda key, value, **kw: entries.update({key: value})
        self.enterContext(patch("ury.ury.api.ury_dashboard.getBranch", return_value="West"))
        self.enterContext(patch("frappe.db.get_value", return_value=None))
        self.enterContext(patch("frappe.db.count", return_value=2))
        self.sql = self.enterContext(patch("frappe.db.sql", return_value=[
            frappe._dict(currency="USD", total_invoices=4, grand_total=100)
        ]))

    def assign_cashier_till(self):
        self.enterContext(patch("ury.ury_pos.outlet_context.get_authorized_outlets",
                                return_value=[{"pos_profile": "West Till"}]))
        self.enterContext(patch("frappe.get_cached_doc", return_value=frappe._dict(
            role_allowed_for_billing=[frappe._dict(role="URY Cashier")], applicable_for_users=[]
        )))
        read_rows = frappe.db.get_all
        self.enterContext(patch("frappe.db.get_all", side_effect=lambda dt, **kw:
            [frappe._dict(name="West Till", branch="West", company="A")]
            if dt == "POS Profile" else read_rows(dt, **kw)))

    def test_global_finance_roles_obey_user_permissions_before_cached_stats(self):
        for role in ["URY Admin", "Accounts Manager", "System Manager"]:
            self.roles.return_value = [role]
            self.grants.return_value = {"Branch": [{"doc": "West"}]}
            with self.subTest(role=role), self.assertRaises(frappe.PermissionError):
                get_dashboard_stats("East")
            self.grants.return_value = {"Company": [{"doc": "A"}]}
            with self.subTest(role=role), self.assertRaises(frappe.PermissionError):
                get_dashboard_stats(company="B")
        self.cache.get_value.assert_not_called()

    def test_company_permission_drives_omitted_financial_scope(self):
        self.roles.return_value = ["Accounts Manager"]
        self.grants.return_value = {"Company": [{"doc": "A"}]}
        with patch("frappe.get_all", return_value=["West"]):
            get_dashboard_stats()
        self.assertEqual(self.sql.call_args.args[1].get("company"), "A")

    def test_omitted_branch_includes_only_permitted_branches(self):
        self.roles.return_value = ["URY Admin"]
        self.grants.return_value = {"Branch": [{"doc": "West"}, {"doc": "South"}]}
        with patch("frappe.get_all", return_value=[
            frappe._dict(name="South", company="A"), frappe._dict(name="West", company="B")
        ]):
            get_dashboard_stats()
        query, params = self.sql.call_args.args
        self.assertIn("IN %(branch)s", query)
        self.assertEqual(set(params["branch"]), {"West", "South"})

    def test_recent_transactions_requires_manager_and_scopes_query(self):
        with patch("frappe.db.exists", return_value=True), patch("frappe.get_all", return_value=[]) as rows:
            self.roles.return_value = ["URY Cashier"]
            with self.assertRaises(frappe.PermissionError):
                get_recent_transactions("East")
            rows.assert_not_called()
            self.roles.return_value = ["URY Admin"]
            self.grants.return_value = {"Branch": [{"doc": "West"}]}
            get_recent_transactions()
            self.assertEqual(rows.call_args.kwargs["filters"]["branch"], "West")

    def test_attention_and_floor_deny_outside_outlet_before_cache(self):
        self.cache.get_value.side_effect = None
        self.cache.get_value.return_value = ["cached"]
        for endpoint in [get_needs_attention, get_floor_load]:
            for role in ["Employee", "URY Captain"]:
                self.roles.return_value = [role]
                with self.subTest(endpoint=endpoint, role=role), self.assertRaises(frappe.PermissionError):
                    endpoint("East")
        self.cache.get_value.assert_not_called()

    def test_attention_scopes_error_logs_and_opening_profiles(self):
        self.assign_cashier_till()
        self.roles.return_value = ["URY Cashier"]
        self.sql.return_value = []
        def select(doctype, **kwargs):
            return ["West Till"] if doctype == "POS Profile" else []
        with patch("frappe.get_all", side_effect=select) as rows:
            get_needs_attention()
        filters = {call.args[0]: call.kwargs["filters"] for call in rows.call_args_list}
        self.assertEqual(filters["URY KOT Error Log"][0]["branch"], "West")
        self.assertEqual(filters["POS Opening Entry"][0]["company"], "A")
        get_floor_load()
        self.assertEqual(self.sql.call_args.args[1]["branch"], "West")

    def test_operational_summary_uses_session_outlet_without_sitewide_counts(self):
        self.roles.return_value = ["URY Captain"]
        with patch("frappe.db.exists", return_value=True), patch("frappe.db.count", return_value=2) as count:
            summary = get_dashboard_summary()
        kot_filter = next(c.args[1] for c in count.call_args_list if c.args[0] == "URY KOT")
        self.assertEqual(kot_filter[0], {"docstatus": 0, "branch": "West"})
        self.assertFalse({"User", "Item"}.intersection(c.args[0] for c in count.call_args_list))
        self.assertNotIn("active_cashiers", summary)
        self.assertNotIn("total_menu_items", summary)

    def test_baseline_uses_guest_count(self):
        self.roles.return_value = ["URY Captain"]
        self.sql.return_value = []
        get_baseline()
        self.assertIn("SUM(b.`no_of_pax`) AS covers", self.sql.call_args.args[0])

    def test_company_only_department_activity_scopes_both_sources(self):
        self.roles.return_value = ["URY Admin"]
        self.sql.return_value = []
        get_department_activity(company="A")
        for call in self.sql.call_args_list:
            self.assertIn("%(company)s", call.args[0])
            self.assertEqual(call.args[1]["company"], "A")

    def test_custom_billing_role_is_operational_only_in_active_outlet(self):
        self.roles.return_value = ["Weekend Operator"]
        self.outlet.return_value = {"branch": "West", "pos_profile": "West Till"}
        profile = frappe._dict(role_allowed_for_billing=[frappe._dict(role="Weekend Operator")])
        with patch("frappe.get_cached_doc", return_value=profile), patch("frappe.db.get_all", side_effect=lambda dt, **kw:
            [frappe._dict(name="West Till", branch="West", company="A")] if dt == "POS Profile" else
            ([frappe._dict(name="West", company="A")] if dt == "Branch" else [])
        ):
            self.assertTrue(get_dashboard_stats("West")["figures_hidden"])
            with self.assertRaises(frappe.PermissionError):
                get_dashboard_stats("East")
            profile.role_allowed_for_billing = []
            with self.assertRaises(frappe.PermissionError):
                get_dashboard_stats("West")
        self.sql.assert_not_called()

    def test_guest_and_unprivileged_rejected_before_cache(self):
        for user, roles in [("Guest", ["Guest"]), ("employee", ["Employee"])]:
            self.session.user = user
            self.roles.return_value = roles
            with self.subTest(user=user), self.assertRaises(frappe.PermissionError):
                get_dashboard_stats("West")
        self.cache.get_value.assert_not_called()

    def test_warm_manager_cache_is_isolated_from_operational_roles(self):
        self.assign_cashier_till()
        for role in ["URY Manager", "URY Admin", "Accounts Manager", "System Manager"]:
            self.roles.return_value = [role]
            stats = get_dashboard_stats("West")
            self.assertEqual(stats, dict(todays_sales=100, orders_today=4, avg_order_value=25,
                currency="USD", currency_breakdown=[], active_tables=2, total_tables=2, figures_hidden=False))
        self.sql.reset_mock()
        for role in ["URY Cashier", "URY Captain", "Restaurant Kitchen"]:
            self.roles.return_value = [role]
            self.assertEqual(get_dashboard_stats(), dict(active_tables=2, total_tables=2, figures_hidden=True))
        self.cache.get_value.assert_called_with("ury_dashboard_stats:ops:'West':'A':None:(('West', 'A'),)")
        self.sql.assert_not_called()

    def test_scoped_roles_cannot_select_another_branch(self):
        for role in ["URY Cashier", "URY Manager"]:
            self.roles.return_value = [role]
            with self.subTest(role=role), self.assertRaises(frappe.PermissionError):
                get_dashboard_stats("East")
        self.cache.get_value.assert_not_called()

    def test_manager_only_endpoints_reject_staff_before_cache(self):
        self.roles.return_value = ["URY Captain"]
        for endpoint in [get_department_activity, get_cancelled_invoices_count, get_baseline_comparison]:
            with self.subTest(endpoint=endpoint), self.assertRaises(frappe.PermissionError):
                endpoint("West")
        self.cache.get_value.assert_not_called()

    def test_shared_shift_and_baseline_preserve_operational_metrics(self):
        self.assign_cashier_till()
        self.roles.return_value = ["URY Cashier"]
        self.sql.side_effect = [[frappe._dict(covers=8)], [frappe._dict(avg_ticket_minutes=3)],
                                [frappe._dict(covers=6)]]
        shift = get_shift_metrics("West")
        baseline = get_baseline("West")
        self.assertEqual((shift["covers"], shift["avg_ticket_minutes"], baseline["median_covers"]), (8, 3, 6))
        self.assertIsNone(shift.get("sales"))
        self.assertIsNone(shift.get("avg_per_cover"))
        self.assertIsNone(baseline.get("median_sales"))
        for query in self.sql.call_args_list:
            self.assertNotIn("grand_total", query.args[0])


class DashboardQueryTestCase(FrappeTestCase):
    def setUp(self):
        super().setUp()
        mock_branch_companies(self, {"URY Branch": "A", "URY Barsha": "URY UAE", "URY JVC": "URY UAE",
                                     "URY Salalah": "URY Oman", "Muscat": "URY Oman"})


class TestGetDashboardStats(DashboardQueryTestCase):
    def setUp(self):
        super().setUp()
        self.enterContext(patch("frappe.db.get_value", return_value=None))


    @patch("ury.ury.api.ury_dashboard.frappe.get_all", return_value=["URY Barsha", "URY JVC"])
    @patch("ury.ury.api.ury_dashboard.frappe.db.count", return_value=0)
    @patch("ury.ury.api.ury_dashboard.frappe.db.sql")
    @patch("ury.ury.api.ury_dashboard.frappe.cache")
    def test_company_scopes_tables_through_branches(self, mock_cache, mock_sql, mock_count, mock_branches):
        mock_cache.return_value.get_value.return_value = None
        mock_sql.return_value = [frappe._dict(currency="AED", total_invoices=4, grand_total=1509.9)]
        result = get_dashboard_stats(company="URY UAE")
        self.assertEqual(result["orders_today"], 4)
        mock_count.assert_any_call("URY Table", {"branch": ["in", ["URY Barsha", "URY JVC"]]})
        for args, _kwargs in mock_count.call_args_list:
            self.assertNotIn("company", args[1])

    @patch("ury.ury.api.ury_dashboard.frappe.get_all", return_value=[])
    @patch("ury.ury.api.ury_dashboard.resolve_scope_currency", return_value="AED")
    @patch("ury.ury.api.ury_dashboard.frappe.db.count", return_value=0)
    @patch("ury.ury.api.ury_dashboard.frappe.db.sql", return_value=[])
    @patch("ury.ury.api.ury_dashboard.frappe.cache")
    def test_company_branch_mismatch_does_not_count_another_companys_tables(self, mock_cache, mock_sql, mock_count, mock_currency, mock_branches):
        mock_cache.return_value.get_value.return_value = None
        with self.assertRaises(frappe.PermissionError):
            get_dashboard_stats(branch="URY Salalah", company="URY UAE")
        mock_count.assert_not_called()

    @patch("ury.ury.api.ury_dashboard.frappe.cache")
    def test_cache_hit_returns_immediately(self, mock_cache_obj):
        mock_cache_instance = MagicMock()
        mock_cache_obj.return_value = mock_cache_instance
        cached_data = {"todays_sales": 5000, "orders_today": 10}
        mock_cache_instance.get_value.return_value = cached_data

        result = get_dashboard_stats(branch="URY Branch")

        self.assertEqual(result, cached_data)
        mock_cache_instance.get_value.assert_called_once_with("ury_dashboard_stats:mgr:'URY Branch':'A':None:(('URY Branch', 'A'),)")

    @patch("ury.ury.api.ury_dashboard.resolve_scope_currency", return_value="INR")
    @patch("ury.ury.api.ury_dashboard.frappe.db.count")
    @patch("ury.ury.api.ury_dashboard.frappe.db.sql")
    @patch("ury.ury.api.ury_dashboard.frappe.cache")
    def test_cache_miss_with_branch(self, mock_cache_obj, mock_sql, mock_count, mock_currency):
        mock_cache_instance = MagicMock()
        mock_cache_obj.return_value = mock_cache_instance
        mock_cache_instance.get_value.return_value = None

        mock_sql.return_value = [frappe._dict({"total_invoices": 10, "grand_total": 1000.0})]
        mock_count.side_effect = [5, 10]

        result = get_dashboard_stats(branch="URY Branch")

        self.assertEqual(result["todays_sales"], 1000.0)
        self.assertEqual(result["orders_today"], 10)
        self.assertEqual(result["avg_order_value"], 100.0)
        self.assertEqual(result["active_tables"], 5)
        self.assertEqual(result["total_tables"], 10)
        mock_cache_instance.set_value.assert_called_once()

    @patch("ury.ury.api.ury_dashboard.resolve_scope_currency", return_value="INR")
    @patch("ury.ury.api.ury_dashboard.frappe.db.count")
    @patch("ury.ury.api.ury_dashboard.frappe.db.sql")
    @patch("ury.ury.api.ury_dashboard.frappe.cache")
    def test_cache_miss_zero_invoices_no_division_error(self, mock_cache_obj, mock_sql, mock_count, mock_currency):
        mock_cache_instance = MagicMock()
        mock_cache_obj.return_value = mock_cache_instance
        mock_cache_instance.get_value.return_value = None

        mock_sql.return_value = [frappe._dict({"total_invoices": 0, "grand_total": None})]
        mock_count.side_effect = [2, 5]

        result = get_dashboard_stats(branch="URY Branch")

        self.assertEqual(result["todays_sales"], 0)
        self.assertEqual(result["orders_today"], 0)
        self.assertEqual(result["avg_order_value"], 0)

    @patch("ury.ury.api.ury_dashboard.resolve_scope_currency", return_value="INR")
    @patch("ury.ury.api.ury_dashboard.frappe.db.count")
    @patch("ury.ury.api.ury_dashboard.frappe.db.sql")
    @patch("ury.ury.api.ury_dashboard.frappe.cache")
    def test_cache_miss_no_branch(self, mock_cache_obj, mock_sql, mock_count, _mock_resolve):
        mock_cache_instance = MagicMock()
        mock_cache_obj.return_value = mock_cache_instance
        mock_cache_instance.get_value.return_value = None

        mock_sql.return_value = [frappe._dict({"total_invoices": 5, "grand_total": 500.0})]
        mock_count.side_effect = [3, 8]

        result = get_dashboard_stats(branch=None)

        self.assertEqual(result["todays_sales"], 500.0)
        self.assertEqual(result["orders_today"], 5)
        self.assertIn("active_tables", result)
        mock_sql.assert_called_once()


    @patch("ury.ury.api.ury_dashboard.frappe.db.count")
    @patch("ury.ury.api.ury_dashboard.frappe.db.sql")
    @patch("ury.ury.api.ury_dashboard.frappe.cache")
    def test_single_currency_reports_that_currency(self, mock_cache_obj, mock_sql, mock_count):
        mock_cache_instance = MagicMock()
        mock_cache_obj.return_value = mock_cache_instance
        mock_cache_instance.get_value.return_value = None
        mock_sql.return_value = [frappe._dict({"currency": "OMR", "total_invoices": 4, "grand_total": 50.5})]
        mock_count.side_effect = [0, 4]

        result = get_dashboard_stats(branch="Muscat")

        self.assertEqual(result["currency"], "OMR")
        self.assertEqual(result["todays_sales"], 50.5)
        self.assertEqual(result["currency_breakdown"], [])

    @patch("ury.ury.api.ury_dashboard.frappe.db.count")
    @patch("ury.ury.api.ury_dashboard.frappe.db.sql")
    @patch("ury.ury.api.ury_dashboard.frappe.cache")
    def test_mixed_currencies_are_not_summed(self, mock_cache_obj, mock_sql, mock_count):
        mock_cache_instance = MagicMock()
        mock_cache_obj.return_value = mock_cache_instance
        mock_cache_instance.get_value.return_value = None
        mock_sql.return_value = [
            frappe._dict({"currency": "AED", "total_invoices": 3, "grand_total": 300.0}),
            frappe._dict({"currency": "OMR", "total_invoices": 2, "grand_total": 40.0}),
        ]
        mock_count.side_effect = [1, 8]

        result = get_dashboard_stats()

        self.assertIsNone(result["currency"])
        self.assertIsNone(result["todays_sales"])
        self.assertIsNone(result["avg_order_value"])
        self.assertEqual(result["orders_today"], 5)
        self.assertEqual(
            result["currency_breakdown"],
            [
                {"currency": "AED", "sales": 300.0, "orders": 3, "avg_order_value": 100.0},
                {"currency": "OMR", "sales": 40.0, "orders": 2, "avg_order_value": 20.0},
            ],
        )

    @patch("ury.ury.api.ury_dashboard.frappe.get_all", return_value=[])
    @patch("ury.ury.api.ury_dashboard.resolve_scope_currency", return_value="AED")
    @patch("ury.ury.api.ury_dashboard.frappe.db.count")
    @patch("ury.ury.api.ury_dashboard.frappe.db.sql")
    @patch("ury.ury.api.ury_dashboard.frappe.cache")
    def test_no_invoices_still_reports_scope_currency(self, mock_cache_obj, mock_sql, mock_count, mock_resolve, _mock_branches):
        mock_cache_instance = MagicMock()
        mock_cache_obj.return_value = mock_cache_instance
        mock_cache_instance.get_value.return_value = None
        mock_sql.return_value = []
        mock_count.side_effect = [0, 3]

        result = get_dashboard_stats(company="URY UAE")

        self.assertEqual(result["currency"], "AED")
        self.assertEqual(result["todays_sales"], 0)
        mock_resolve.assert_called_once_with(("URY Barsha", "URY JVC"), "URY UAE")


class TestResolveScopeCurrency(FrappeTestCase):

    @patch("ury.ury.api.ury_dashboard.frappe.get_cached_value", return_value="OMR")
    @patch("ury.ury.api.ury_dashboard.frappe.db.get_value", return_value="URY Oman")
    def test_branch_resolves_through_restaurant_company(self, mock_get_value, mock_cached):
        self.assertEqual(resolve_scope_currency(branch="Muscat"), "OMR")
        mock_get_value.assert_called_once_with("URY Restaurant", {"branch": "Muscat"}, "company")
        mock_cached.assert_called_once_with("Company", "URY Oman", "default_currency")

    @patch("ury.ury.api.ury_dashboard.frappe.get_all", return_value=["AED", "OMR", "AED"])
    def test_all_companies_with_mixed_currencies_is_none(self, _mock_get_all):
        self.assertIsNone(resolve_scope_currency())

    @patch("ury.ury.api.ury_dashboard.frappe.get_all", return_value=["AED", "AED"])
    def test_all_companies_sharing_a_currency(self, _mock_get_all):
        self.assertEqual(resolve_scope_currency(), "AED")


class TestGetNeedsAttention(DashboardQueryTestCase):

    @patch("ury.ury.api.ury_dashboard.frappe.cache")
    def test_cache_hit_returns_immediately(self, mock_cache_obj):
        mock_cache_instance = MagicMock()
        mock_cache_obj.return_value = mock_cache_instance
        cached_items = [{"type": "pending_payment", "severity": "high"}]
        mock_cache_instance.get_value.return_value = cached_items

        result = get_needs_attention(branch="URY Branch")

        self.assertEqual(result, cached_items)
        mock_cache_instance.get_value.assert_called_once_with("ury_dashboard_needs_attention:v3:'URY Branch':'A':None:(('URY Branch', 'A'),)")

    @patch("ury.ury.api.ury_dashboard.frappe.get_all")
    @patch("ury.ury.api.ury_dashboard.frappe.db.sql")
    @patch("ury.ury.api.ury_dashboard.frappe.cache")
    @patch("ury.ury.api.ury_dashboard.add_to_date")
    @patch("ury.ury.api.ury_dashboard.get_datetime")
    @patch("ury.ury.api.ury_dashboard.today")
    def test_cache_miss_with_pending_payments(self, mock_today, mock_get_datetime, mock_add_to_date, mock_cache_obj, mock_sql, mock_get_all):
        mock_cache_instance = MagicMock()
        mock_cache_obj.return_value = mock_cache_instance
        mock_cache_instance.get_value.return_value = None

        mock_today.return_value = "2026-08-19"
        mock_get_datetime.return_value = get_datetime("2026-08-19 10:00:00")
        mock_add_to_date.return_value = "2026-08-19 09:45:00"

        self.enterContext(patch("frappe.db.get_value", return_value=None))
        mock_sql.side_effect = [[{"name": "INV-001", "creation": "2026-08-19 09:00:00"}], []]
        mock_get_all.side_effect = [[], [], []]

        result = get_needs_attention(branch="URY Branch")

        pending_items = [item for item in result if item["type"] == "pending_payment"]
        self.assertEqual(len(pending_items), 1)
        self.assertEqual(pending_items[0]["severity"], "high")
        mock_cache_instance.set_value.assert_called_once()

    @patch("ury.ury.api.ury_dashboard.frappe.get_all")
    @patch("ury.ury.api.ury_dashboard.frappe.db.sql")
    @patch("ury.ury.api.ury_dashboard.frappe.cache")
    @patch("ury.ury.api.ury_dashboard.add_to_date")
    @patch("ury.ury.api.ury_dashboard.get_datetime")
    @patch("ury.ury.api.ury_dashboard.today")
    def test_cache_miss_all_empty(self, mock_today, mock_get_datetime, mock_add_to_date, mock_cache_obj, mock_sql, mock_get_all):
        mock_cache_instance = MagicMock()
        mock_cache_obj.return_value = mock_cache_instance
        mock_cache_instance.get_value.return_value = None

        mock_today.return_value = "2026-08-19"
        mock_get_datetime.return_value = get_datetime("2026-08-19 10:00:00")
        mock_add_to_date.return_value = "2026-08-19 09:45:00"

        mock_sql.return_value = []
        mock_get_all.side_effect = [[], [], []]

        result = get_needs_attention(branch=None)

        self.assertEqual(result, [])

    @patch("ury.ury.api.ury_dashboard.frappe.get_all")
    @patch("ury.ury.api.ury_dashboard.frappe.db.sql")
    @patch("ury.ury.api.ury_dashboard.frappe.cache")
    @patch("ury.ury.api.ury_dashboard.add_to_date")
    @patch("ury.ury.api.ury_dashboard.get_datetime")
    @patch("ury.ury.api.ury_dashboard._business_day_bounds")
    def test_pending_payment_query_is_capped_to_business_day_window(
        self, mock_bounds, mock_get_datetime, mock_add_to_date, mock_cache_obj, mock_sql, mock_get_all
    ):
        """Regression test for the unpaid-orders age-cap bug: the pending-
        payment query must bound `creation` on both sides (>= shift_start,
        < shift_end), not just the 15-minute-old lower bound — otherwise a
        months-old seed draft outside the current shift window is picked up.
        """
        mock_cache_instance = MagicMock()
        mock_cache_obj.return_value = mock_cache_instance
        mock_cache_instance.get_value.return_value = None

        mock_get_datetime.return_value = get_datetime("2026-08-19 10:00:00")
        mock_add_to_date.return_value = "2026-08-19 09:45:00"
        mock_bounds.return_value = ("2026-08-19 06:00:00", "2026-08-20 06:00:00")

        mock_sql.return_value = []
        mock_get_all.side_effect = [[], [], []]

        get_needs_attention(branch="URY Branch")

        mock_bounds.assert_called_once_with("URY Branch")

        query, params = mock_sql.call_args_list[0].args
        self.assertIn("creation >= %(start)s", query)
        self.assertIn("creation < %(end)s", query)
        self.assertEqual(params["start"], "2026-08-19 06:00:00")
        self.assertEqual(params["end"], "2026-08-20 06:00:00")

    def test_business_day_window_excludes_old_draft_includes_recent_one(self):
        """Focused unit test of the date-window condition itself (no DB): a
        draft created before `shift_start` must fall outside the
        [shift_start, shift_end) window used by the pending-payment query,
        while one created just after `shift_start` must fall inside it.
        """
        shift_start = get_datetime("2026-08-19 06:00:00")
        shift_end = get_datetime("2026-08-20 06:00:00")

        old_draft_creation = get_datetime("2026-06-01 12:00:00")
        recent_draft_creation = get_datetime("2026-08-19 09:00:00")

        def in_window(creation):
            return shift_start <= creation < shift_end

        self.assertFalse(in_window(old_draft_creation))
        self.assertTrue(in_window(recent_draft_creation))


class TestStaleSessionAlert(TestCase):
    """U-MIDNIGHT-1: stale POS session alert uses shift_state business_date_state
    ('closed'/'expired') instead of posting_date < today(), and names the business date."""

    def test_stale_session_uses_business_state(self):
        from datetime import datetime
        from ury.ury.api.ury_dashboard import _business_day_bounds

        clock = {"now": datetime(2026, 12, 11, 0, 6, 0)}
        hotel = {"property": "Hotel A", "business_date": "2026-12-10"}
        profile_cutoff = {"value": None}
        openings = [
            frappe._dict(
                name="POS-OPE-2026-00020",
                pos_profile="West Till",
                user="cashier@example.test",
                posting_date="2026-12-10",
                period_start_date="2026-12-10 07:00:00",
                custom_business_date="2026-12-10",
                status="Open",
                docstatus=1,
            )
        ]

        scope = MagicMock()
        scope.branch = "West"
        scope.cache_scope = "test-stale"
        scope.row_sql.return_value = ""
        scope.scoped_filters.side_effect = lambda dt, base, **kw: [dict(base)]

        cache = MagicMock()
        cache.get_value.return_value = None

        def _matches_filter_dict(row, flt):
            for key, cond in flt.items():
                val = row.get(key)
                if isinstance(cond, (list, tuple)) and len(cond) == 2:
                    op, target = cond
                    if op == "<" and not (str(val) < str(target)):
                        return False
                elif str(val) != str(cond):
                    return False
            return True

        def _fake_get_all(dt, filters=None, fields=None, **kw):
            if dt != "POS Opening Entry":
                return []
            filter_sets = filters if isinstance(filters, list) else [filters or {}]
            matched = [
                row for row in openings
                if any(_matches_filter_dict(row, flt) for flt in filter_sets)
            ]
            if fields:
                return [frappe._dict({f: row.get(f) for f in fields}) for row in matched]
            return matched

        def _fake_db_exists(dt, name=None):
            if dt == "DocType":
                return name == "Property" and bool(hotel["property"])
            return False

        def _fake_db_get_value(dt, filters=None, fieldname=None, **kw):
            if dt == "URY Report Settings":
                return 4
            if dt == "POS Profile" and filters == "West Till":
                if fieldname == "branch":
                    return "West"
                if fieldname == "custom_business_day_start":
                    return profile_cutoff["value"]
            if dt == "Branch" and filters == "West" and fieldname == "custom_property":
                return hotel["property"]
            if dt == "Property" and filters == hotel["property"] and fieldname == "business_date":
                return hotel["business_date"]
            return None

        meta_fields = {
            ("POS Opening Entry", "custom_business_date"),
            ("POS Profile", "custom_business_day_start"),
            ("Branch", "custom_property"),
            ("Property", "business_date"),
        }
        fake_meta = lambda dt: MagicMock(has_field=lambda fn: (dt, fn) in meta_fields)
        fake_db = MagicMock()
        fake_db.sql.return_value = []
        fake_db.exists.side_effect = _fake_db_exists
        fake_db.get_value.side_effect = _fake_db_get_value
        fake_db.count.return_value = 0

        with (
            patch("ury.ury.api.ury_dashboard.dashboard_scope", return_value=scope),
            patch("ury.ury.api.ury_dashboard.frappe.cache", return_value=cache),
            patch.object(frappe, "db", new=fake_db),
            patch.object(frappe, "get_meta", side_effect=fake_meta),
            patch("ury.ury.api.ury_dashboard.frappe.get_all", side_effect=_fake_get_all),
            patch("ury.ury.api.ury_dashboard.today", side_effect=lambda: clock["now"].date().isoformat()),
            patch("ury.ury.api.ury_dashboard.get_datetime", side_effect=lambda v=None: get_datetime(v) if v else clock["now"]),
            patch("frappe.utils.now_datetime", side_effect=lambda: clock["now"]),
            patch("frappe.translate.get_all_translations", return_value={}),
        ):
            # 1. Cross-midnight active hotel shift (12-10 open at 12-11 00:06, hotel date still 12-10) -> NOT stale
            alerts_open = get_needs_attention("West")
            self.assertEqual([a for a in alerts_open if a["type"] == "unclosed_pos_session"], [])

            # 2. Night audit closed 12-10 (hotel date now 12-11) -> stale ('closed'), message names 2026-12-10
            clock["now"] = datetime(2026, 12, 11, 2, 0, 0)
            hotel["business_date"] = "2026-12-11"
            alerts_closed = get_needs_attention("West")
            stale_closed = [a for a in alerts_closed if a["type"] == "unclosed_pos_session"]
            self.assertEqual(len(stale_closed), 1)
            self.assertEqual(stale_closed[0]["severity"], "high")
            self.assertEqual(stale_closed[0]["reference"]["names"], ["POS-OPE-2026-00020"])
            self.assertIn("2026-12-10", stale_closed[0]["message"])

            # 3. Shift opened after midnight (posting_date == today == 12-11) on closed business_date 12-10 -> STILL caught!
            openings[:] = [
                frappe._dict(
                    name="POS-OPE-AFTER-MID",
                    pos_profile="West Till",
                    user="cashier@example.test",
                    posting_date="2026-12-11",
                    period_start_date="2026-12-11 00:10:00",
                    custom_business_date="2026-12-10",
                    status="Open",
                    docstatus=1,
                )
            ]
            alerts_same_cal = get_needs_attention("West")
            stale_same_cal = [a for a in alerts_same_cal if a["type"] == "unclosed_pos_session"]
            self.assertEqual(len(stale_same_cal), 1)
            self.assertEqual(stale_same_cal[0]["reference"]["names"], ["POS-OPE-AFTER-MID"])
            self.assertIn("2026-12-10", stale_same_cal[0]["message"])

            # 4. Cutoff site (04:00, no hotel): active at 02:00, expired at 04:05 -> message names 2026-12-10
            hotel["property"] = None
            hotel["business_date"] = None
            profile_cutoff["value"] = "04:00:00"
            openings[:] = [
                frappe._dict(
                    name="POS-OPE-CUTOFF",
                    pos_profile="West Till",
                    user="cashier@example.test",
                    posting_date="2026-12-10",
                    period_start_date="2026-12-10 18:00:00",
                    custom_business_date=None,
                    status="Open",
                    docstatus=1,
                )
            ]
            clock["now"] = datetime(2026, 12, 11, 2, 0, 0)
            self.assertEqual([a for a in get_needs_attention("West") if a["type"] == "unclosed_pos_session"], [])

            clock["now"] = datetime(2026, 12, 11, 4, 5, 0)
            stale_expired = [a for a in get_needs_attention("West") if a["type"] == "unclosed_pos_session"]
            self.assertEqual(len(stale_expired), 1)
            self.assertEqual(stale_expired[0]["reference"]["names"], ["POS-OPE-CUTOFF"])
            self.assertIn("2026-12-10", stale_expired[0]["message"])

            # 5. _business_day_bounds preserved unchanged
            start, end = _business_day_bounds("West", now=datetime(2026, 12, 11, 2, 0, 0))
            self.assertEqual((start, end), (datetime(2026, 12, 10, 4, 0, 0), datetime(2026, 12, 11, 4, 0, 0)))


class TestGetShiftMetrics(DashboardQueryTestCase):

    @patch("ury.ury.api.ury_dashboard.frappe.cache")
    def test_cache_hit_returns_immediately(self, mock_cache_obj):
        mock_cache_instance = MagicMock()
        mock_cache_obj.return_value = mock_cache_instance
        cached_metrics = {"sales": 500.0, "covers": 10, "avg_per_cover": 50.0, "avg_ticket_minutes": 12.5}
        mock_cache_instance.get_value.return_value = cached_metrics

        result = get_shift_metrics(branch="URY Branch")

        self.assertEqual(result, cached_metrics)
        mock_cache_instance.get_value.assert_called_once()

    @patch("ury.ury.api.ury_dashboard.frappe.cache")
    @patch("ury.ury.api.ury_dashboard.frappe.db.sql")
    @patch("ury.ury.api.ury_dashboard.frappe.db.get_value")
    def test_cache_miss_with_metrics(self, mock_get_value, mock_sql, mock_cache_obj):
        mock_cache_instance = MagicMock()
        mock_cache_obj.return_value = mock_cache_instance
        mock_cache_instance.get_value.return_value = None

        mock_get_value.return_value = None

        mock_sql.side_effect = [
            [frappe._dict({"invoice_count": 5, "sales": 500.0, "covers": 10})],
            [frappe._dict({"avg_ticket_minutes": 12.5})],
        ]

        result = get_shift_metrics(branch="URY Branch")

        self.assertEqual(result["sales"], 500.0)
        self.assertEqual(result["covers"], 10)
        self.assertEqual(result["avg_per_cover"], 50.0)
        self.assertEqual(result["avg_ticket_minutes"], 12.5)

    @patch("ury.ury.api.ury_dashboard.frappe.cache")
    @patch("ury.ury.api.ury_dashboard.frappe.db.sql")
    @patch("ury.ury.api.ury_dashboard.frappe.db.get_value")
    def test_cache_miss_zero_covers_no_division_error(self, mock_get_value, mock_sql, mock_cache_obj):
        mock_cache_instance = MagicMock()
        mock_cache_obj.return_value = mock_cache_instance
        mock_cache_instance.get_value.return_value = None

        mock_get_value.return_value = None

        mock_sql.side_effect = [
            [frappe._dict({"invoice_count": 0, "sales": 0, "covers": 0})],
            [frappe._dict({"avg_ticket_minutes": None})],
        ]

        result = get_shift_metrics(branch=None)

        self.assertEqual(result["covers"], 0)
        self.assertEqual(result["avg_per_cover"], 0)


class TestGetDepartmentActivity(DashboardQueryTestCase):

    @patch("ury.ury.api.ury_dashboard.frappe.cache")
    def test_cache_hit_returns_immediately(self, mock_cache_obj):
        mock_cache_instance = MagicMock()
        mock_cache_obj.return_value = mock_cache_instance
        cached_activity = {"branch": "URY Branch", "as_of": "now", "rows": []}
        mock_cache_instance.get_value.return_value = cached_activity

        result = get_department_activity(branch="URY Branch")

        self.assertEqual(result, cached_activity)
        mock_cache_instance.get_value.assert_called_once()

    @patch("ury.ury.api.ury_dashboard.frappe.cache")
    @patch("ury.ury.api.ury_dashboard.frappe.db.sql")
    @patch("ury.ury.api.ury_dashboard.frappe.db.get_value")
    def test_combines_kot_and_work_order_rows_for_the_same_department(
        self, mock_get_value, mock_sql, mock_cache_obj
    ):
        mock_cache_instance = MagicMock()
        mock_cache_obj.return_value = mock_cache_instance
        mock_cache_instance.get_value.return_value = None
        mock_get_value.return_value = None

        mock_sql.side_effect = [
            [frappe._dict({"department": "Kitchen", "tickets_fired": 10, "tickets_served": 6})],
            [frappe._dict({"department": "Kitchen", "work_orders_completed": 12, "qty_produced": 108.0})],
        ]

        result = get_department_activity(branch="URY Branch")

        self.assertEqual(len(result["rows"]), 1)
        row = result["rows"][0]
        self.assertEqual(row["department"], "Kitchen")
        self.assertEqual(row["tickets_fired"], 10)
        self.assertEqual(row["tickets_served"], 6)
        self.assertEqual(row["work_orders_completed"], 12)
        self.assertEqual(row["qty_produced"], 108.0)

    @patch("ury.ury.api.ury_dashboard.frappe.cache")
    @patch("ury.ury.api.ury_dashboard.frappe.db.sql")
    @patch("ury.ury.api.ury_dashboard.frappe.db.get_value")
    def test_department_with_only_kot_activity_has_zeroed_production_fields(
        self, mock_get_value, mock_sql, mock_cache_obj
    ):
        """A department can fire/serve KOTs without a Work Order ever
        completing in the window (e.g. a DIRECT_RETAIL department) -- that
        must render as zero, not be dropped or crash on a missing key."""
        mock_cache_instance = MagicMock()
        mock_cache_obj.return_value = mock_cache_instance
        mock_cache_instance.get_value.return_value = None
        mock_get_value.return_value = None

        mock_sql.side_effect = [
            [frappe._dict({"department": "Bar", "tickets_fired": 3, "tickets_served": 1})],
            [],
        ]

        result = get_department_activity(branch="URY Branch")

        row = result["rows"][0]
        self.assertEqual(row["department"], "Bar")
        self.assertEqual(row["tickets_fired"], 3)
        self.assertEqual(row["work_orders_completed"], 0)
        self.assertEqual(row["qty_produced"], 0)

    @patch("ury.ury.api.ury_dashboard.frappe.cache")
    @patch("ury.ury.api.ury_dashboard.frappe.db.sql")
    @patch("ury.ury.api.ury_dashboard.frappe.db.get_value")
    def test_department_with_only_production_has_zeroed_kot_fields(self, mock_get_value, mock_sql, mock_cache_obj):
        mock_cache_instance = MagicMock()
        mock_cache_obj.return_value = mock_cache_instance
        mock_cache_instance.get_value.return_value = None
        mock_get_value.return_value = None

        mock_sql.side_effect = [
            [],
            [frappe._dict({"department": "Salad", "work_orders_completed": 4, "qty_produced": 40.0})],
        ]

        result = get_department_activity(branch="URY Branch")

        row = result["rows"][0]
        self.assertEqual(row["department"], "Salad")
        self.assertEqual(row["tickets_fired"], 0)
        self.assertEqual(row["tickets_served"], 0)
        self.assertEqual(row["work_orders_completed"], 4)

    @patch("ury.ury.api.ury_dashboard.frappe.cache")
    @patch("ury.ury.api.ury_dashboard.frappe.db.sql")
    @patch("ury.ury.api.ury_dashboard.frappe.db.get_value")
    def test_no_activity_returns_empty_rows_not_an_error(self, mock_get_value, mock_sql, mock_cache_obj):
        mock_cache_instance = MagicMock()
        mock_cache_obj.return_value = mock_cache_instance
        mock_cache_instance.get_value.return_value = None
        mock_get_value.return_value = None

        mock_sql.side_effect = [[], []]

        result = get_department_activity(branch="URY Branch")

        self.assertEqual(result["rows"], [])
        self.assertEqual(result["branch"], "URY Branch")

    @patch("ury.ury.api.ury_dashboard.frappe.cache")
    @patch("ury.ury.api.ury_dashboard.frappe.db.sql")
    @patch("ury.ury.api.ury_dashboard.frappe.db.get_value")
    def test_rows_are_sorted_by_department(self, mock_get_value, mock_sql, mock_cache_obj):
        mock_cache_instance = MagicMock()
        mock_cache_obj.return_value = mock_cache_instance
        mock_cache_instance.get_value.return_value = None
        mock_get_value.return_value = None

        mock_sql.side_effect = [
            [
                frappe._dict({"department": "Salad", "tickets_fired": 1, "tickets_served": 1}),
                frappe._dict({"department": "Bar", "tickets_fired": 2, "tickets_served": 2}),
            ],
            [],
        ]

        result = get_department_activity(branch="URY Branch")

        self.assertEqual([row["department"] for row in result["rows"]], ["Bar", "Salad"])


class TestGetBaseline(DashboardQueryTestCase):

    @patch("ury.ury.api.ury_dashboard.frappe.cache")
    @patch("ury.ury.api.ury_dashboard.frappe.db.sql")
    @patch("ury.ury.api.ury_dashboard.get_datetime")
    def test_empty_rows_returns_zeros(self, mock_get_datetime, mock_sql, mock_cache_obj):
        mock_cache_instance = MagicMock()
        mock_cache_obj.return_value = mock_cache_instance
        mock_cache_instance.get_value.return_value = None

        mock_get_datetime.return_value = MagicMock(weekday=MagicMock(return_value=2), hour=14)
        mock_get_datetime.return_value.weekday.return_value = 2
        mock_get_datetime.return_value.hour = 14

        mock_sql.return_value = []

        result = get_baseline(branch="URY Branch", weeks=6)

        self.assertEqual(result["sample_days"], 0)
        self.assertIsNone(result["median_sales"])
        self.assertEqual(result["median_covers"], 0)

    @patch("ury.ury.api.ury_dashboard.frappe.cache")
    @patch("ury.ury.api.ury_dashboard.frappe.db.sql")
    @patch("ury.ury.api.ury_dashboard.get_datetime")
    def test_three_rows_median_calculation(self, mock_get_datetime, mock_sql, mock_cache_obj):
        mock_cache_instance = MagicMock()
        mock_cache_obj.return_value = mock_cache_instance
        mock_cache_instance.get_value.return_value = None

        mock_get_datetime.return_value = MagicMock(weekday=MagicMock(return_value=3), hour=12)
        mock_get_datetime.return_value.weekday.return_value = 3
        mock_get_datetime.return_value.hour = 12

        mock_sql.return_value = [
            frappe._dict({"currency": "USD", "d": "2026-08-12", "sales": 100, "covers": 5}),
            frappe._dict({"currency": "USD", "d": "2026-08-05", "sales": 300, "covers": 15}),
            frappe._dict({"currency": "USD", "d": "2026-08-19", "sales": 200, "covers": 10}),
        ]

        result = get_baseline(branch=None, weeks=6)

        self.assertEqual(result["sample_days"], 3)
        self.assertEqual(result["median_sales"], 200)
        self.assertEqual(result["median_covers"], 10)

    @patch("ury.ury.api.ury_dashboard.frappe.cache")
    @patch("ury.ury.api.ury_dashboard.frappe.db.sql")
    @patch("ury.ury.api.ury_dashboard.get_datetime")
    def test_two_rows_median_average_of_two_middle_values(self, mock_get_datetime, mock_sql, mock_cache_obj):
        mock_cache_instance = MagicMock()
        mock_cache_obj.return_value = mock_cache_instance
        mock_cache_instance.get_value.return_value = None

        mock_get_datetime.return_value = MagicMock(weekday=MagicMock(return_value=1), hour=10)
        mock_get_datetime.return_value.weekday.return_value = 1
        mock_get_datetime.return_value.hour = 10

        mock_sql.return_value = [
            frappe._dict({"currency": "USD", "d": "2026-08-12", "sales": 100, "covers": 5}),
            frappe._dict({"currency": "USD", "d": "2026-08-05", "sales": 300, "covers": 15}),
        ]

        result = get_baseline(branch="URY Branch", weeks=6)

        self.assertEqual(result["sample_days"], 2)
        self.assertEqual(result["median_sales"], 200.0)
        self.assertEqual(result["median_covers"], 10.0)


class TestGetFloorLoad(DashboardQueryTestCase):

    @patch("ury.ury.api.ury_dashboard.frappe.cache")
    @patch("ury.ury.api.ury_dashboard.frappe.db.sql")
    def test_floor_load_returns_waiter_data(self, mock_sql, mock_cache_obj):
        mock_cache_instance = MagicMock()
        mock_cache_obj.return_value = mock_cache_instance
        mock_cache_instance.get_value.return_value = None

        mock_sql.return_value = [
            {"waiter": "John", "table_count": 3},
            {"waiter": "Jane", "table_count": 1},
        ]

        result = get_floor_load(branch="URY Branch")

        self.assertEqual(len(result), 2)
        self.assertEqual(result[0]["waiter"], "John")
        self.assertEqual(result[0]["table_count"], 3)
        mock_cache_instance.set_value.assert_called_once()

    @patch("ury.ury.api.ury_dashboard.frappe.cache")
    @patch("ury.ury.api.ury_dashboard.frappe.db.sql")
    def test_floor_load_cache_hit(self, mock_sql, mock_cache_obj):
        mock_cache_instance = MagicMock()
        mock_cache_obj.return_value = mock_cache_instance
        cached_data = [{"waiter": "Alice", "table_count": 2}]
        mock_cache_instance.get_value.return_value = cached_data

        result = get_floor_load(branch="URY Branch")

        self.assertEqual(result, cached_data)
        mock_sql.assert_not_called()


class TestDashboardScopedRows(TestCase):
    """Run the dashboard's real MariaDB queries against connection-local fixture rows."""

    def setUp(self):
        from datetime import datetime

        self.now = datetime(2026, 1, 16, 2)
        self.enterContext(patch("frappe.utils.data.now_datetime", return_value=self.now))
        self.enterContext(patch("ury.ury.api.ury_dashboard.today", return_value="2026-01-16"))
        self.enterContext(patch("frappe.session", frappe._dict(user="dashboard-fixture")))
        self.roles = self.enterContext(patch("frappe.get_roles", return_value=["URY Admin"]))
        self.grants = self.enterContext(patch("frappe.permissions.get_user_permissions", return_value={
            "Branch": [{"doc": "West"}], "Company": [{"doc": "A"}],
        }))
        self.enterContext(patch("ury.ury_pos.void_events.audit_access", return_value=False))
        self.entries = {}
        cache = frappe.cache()
        read, write = cache.get_value, cache.set_value
        self.enterContext(patch.object(cache, "get_value", side_effect=lambda key, *a, **kw:
            self.entries.get(key) if str(key).startswith("ury_dashboard_") else read(key, *a, **kw)))
        self.enterContext(patch.object(cache, "set_value", side_effect=lambda key, val, *a, **kw:
            self.entries.update({key: val}) if str(key).startswith("ury_dashboard_") else write(key, val, *a, **kw)))

        frappe.db.sql("SELECT 1")
        self.cursor = frappe.db._cursor
        for dt in ("Branch", "POS Profile", "POS Opening Entry", "POS Invoice", "URY KOT",
                   "URY Table", "URY KOT Error Log", "URY Report Settings", "Work Order",
                   "URY Item Production Configuration", "URY KOT Execution", "URY Production Unit",
                   "Production Plan", "URY Sales Plan", "URY Production Department", "URY Restaurant", "Item", "POS Invoice Item", "Bin"):
            self.cursor.execute(f"SHOW COLUMNS FROM `tab{dt}`")
            columns = ", ".join(f"`{row[0]}` {row[1]}" for row in self.cursor.fetchall())
            self.cursor.execute(f"CREATE TEMPORARY TABLE `tab{dt}` ({columns})")
            self.addCleanup(self.cursor.execute, f"DROP TEMPORARY TABLE IF EXISTS `tab{dt}`")
        for branch, company in [("West", "A"), ("North", "A"), ("East", "B")]:
            self.insert("Branch", branch, company=company)

    def insert(self, doctype, name, **values):
        if doctype == "POS Profile":
            values.setdefault("disabled", 0)
        columns = ", ".join(f"`{field}`" for field in ("name", *values))
        placeholders = ", ".join(["%s"] * (1 + len(values)))
        self.cursor.execute(f"INSERT INTO `tab{doctype}` ({columns}) VALUES ({placeholders})",
                            (name, *values.values()))

    def invoice(self, name, **overrides):
        values = dict(branch="West", company="A", currency="USD", docstatus=1, status="Paid",
                      posting_date="2026-01-16", posting_time="01:00", creation="2026-01-16 01:00",
                      no_of_pax=2, grand_total=40)
        self.insert("POS Invoice", name, **{**values, **overrides})

    def test_hourly_chart_returns_zero_padded_clock_labels(self):
        from ury.ury.api.dashboard import get_dashboard_charts
        self.cursor.execute("SELECT CURRENT_DATE")
        day = str(self.cursor.fetchone()[0])
        self.invoice("Morning", posting_date=day, posting_time="09:42:00")
        self.invoice("Afternoon", posting_date=day, posting_time="14:07:00")
        with patch("frappe.utils.today", return_value=day):
            chart = get_dashboard_charts()
        self.assertEqual([row.hour for row in chart["hourly_sales"]], ["09:00", "14:00"])

    def test_summary_counts_only_eligible_members_of_scoped_tills_and_menus(self):
        for dt in ("POS Profile User", "User", "Has Role", "Role Permitted", "URY Menu", "URY Menu Item"):
            self.cursor.execute(f"SHOW COLUMNS FROM `tab{dt}`")
            columns = ", ".join(f"`{row[0]}` {row[1]}" for row in self.cursor.fetchall())
            self.cursor.execute(f"CREATE TEMPORARY TABLE `tab{dt}` ({columns})")
            self.addCleanup(self.cursor.execute, f"DROP TEMPORARY TABLE `tab{dt}`")
        for till, branch in (("Main", "West"), ("Other", "North")):
            self.insert("POS Profile", till, branch=branch, company="A")
            self.insert("Role Permitted", till, parent=till, parenttype="POS Profile",
                        parentfield="role_allowed_for_billing", role="Cashier")
            self.insert("URY Menu", till, enabled=1, branch=branch)
        for user, till, role, enabled in (("First", "Main", "Cashier", 1), ("Second", "Other", "Cashier", 1),
                                         ("Third", "Main", "Cashier", 0), ("Fourth", "Main", "Waiter", 1)):
            self.insert("User", user, enabled=enabled)
            self.insert("Has Role", user, parent=user, parenttype="User", parentfield="roles", role=role)
            self.insert("POS Profile User", user, parent=till, parenttype="POS Profile",
                        parentfield="applicable_for_users", user=user)
        for item, menu, disabled in (("Tea", "Main", 0), ("Coffee", "Main", 0), ("Latte", "Main", 1),
                                     ("Cake", "Other", 0)):
            self.insert("Item", item, disabled=0, is_sales_item=1)
            self.insert("URY Menu Item", item, parenttype="URY Menu", parentfield="items",
                        parent=menu, item=item, disabled=disabled)
        with patch("ury.ury.api.dashboard.dashboard_stats_for_scope", return_value={"total_tables": 2}):
            summary = get_dashboard_summary()
        self.assertEqual((summary.get("active_cashiers"), summary.get("total_menu_items")), (1, 2))

    def test_company_filters_paid_pending_historical_and_cancelled_invoices(self):
        for company in ["A", "B"]:
            self.invoice(company, company=company)
            self.invoice(company + "-pending", company=company, docstatus=0)
            self.invoice(company + "-history", company=company, posting_date="2026-01-09")
            self.invoice(company + "-cancelled", company=company, docstatus=2)
        pending = next(i for i in get_needs_attention() if i["type"] == "pending_payment")
        for value, expected in [(pending["reference"]["names"], ["A-pending"]),
                                (get_shift_metrics()["sales"], 40), (get_baseline()["median_covers"], 2),
                                (get_cancelled_invoices_count(), 1)]:
            with self.subTest(expected=expected):
                self.assertEqual(value, expected)

    def test_opening_alert_uses_active_profile_entry_branch_and_company_even_after_cache_hit(self):
        self.roles.return_value = ["Custom Billing"]
        for till in ["Till A", "Till B"]:
            self.insert("POS Profile", till, branch="West", company="A")
        for name, till, branch, company in [("a", "Till A", "West", "A"), ("b", "Till B", "West", "A"),
                                            ("wrong-branch", "Till A", "East", "A"),
                                            ("wrong-company", "Till A", "West", "B")]:
            self.insert("POS Opening Entry", name, pos_profile=till, branch=branch, company=company,
                        status="Open", docstatus=1, posting_date="2026-01-15")
        profile = frappe._dict(role_allowed_for_billing=[frappe._dict(role="Custom Billing")])
        with patch("ury.ury_pos.outlet_context.resolve_active_pos_profile") as active, patch(
            "frappe.get_cached_doc", return_value=profile
        ):
            for till, expected in [("Till B", "b"), ("Till A", "a")]:
                active.return_value = {"branch": "West", "company": "A", "pos_profile": till}
                alerts = get_needs_attention()
                opening = next(i for i in alerts if i["type"] == "unclosed_pos_session")
                with self.subTest(till=till):
                    self.assertEqual(opening["reference"]["names"], [expected])

    def test_company_work_orders_credit_only_own_configuration(self):
        self.grants.return_value = {"Company": [{"doc": "A"}]}
        for company, branch in [("A", "West"), ("B", "East")]:
            department = company + " Kitchen"
            self.insert("URY Production Department", department, company=company, branch=branch)
            self.insert("URY Production Unit", company, branch=branch, department=department)
            self.insert("URY Item Production Configuration", company, branch=branch, department=department,
                        production_unit=company, item="Tea", active=1)
        self.insert("URY Sales Plan", "Plan", branch="West", company="A")
        self.insert("Production Plan", "PP", custom_ury_sales_plan="Plan", company="A")
        self.insert("Work Order", "WO-A", production_plan="PP", company="A", production_item="Tea", docstatus=1,
                    status="Completed", produced_qty=3, actual_end_date="2026-01-16 01:00")
        rows = get_department_activity(company="A")["rows"]
        self.assertEqual([(r["department"], r["qty_produced"]) for r in rows], [("A Kitchen", 3)])

    def test_each_outlets_cutoff_selects_its_current_shift(self):
        self.grants.return_value["Branch"].append({"doc": "North"})
        for branch in ["North", "West"]:
            self.insert("URY Report Settings", branch, branch=branch, hours=6)
            self.invoice(branch, branch=branch, posting_date="2026-01-15", posting_time="23:00")
        with self.subTest(cutoffs="both 6"):
            self.assertEqual(get_shift_metrics()["covers"], 4)
        self.entries.clear()
        self.cursor.execute("UPDATE `tabURY Report Settings` SET hours=0 WHERE branch='North'")
        with self.subTest(cutoffs="6 and 0"):
            self.assertEqual(get_shift_metrics()["covers"], 2)

    def test_shift_money_is_currency_scoped_and_hidden_for_operators(self):
        self.invoice("dollars")
        self.invoice("euros", currency="EUR", grand_total=12, no_of_pax=3)
        metrics = get_shift_metrics()
        with self.subTest(manager=True):
            self.assertIsNone(metrics["sales"])
            self.assertIsNone(metrics["avg_per_cover"])
            self.assertEqual({r["currency"]: (r["sales"], r["avg_per_cover"]) for r in metrics["currency_breakdown"]},
                             {"USD": (40, 20), "EUR": (12, 4)})
            self.assertFalse(metrics["figures_hidden"])
        self.roles.return_value = ["URY Cashier"]
        self.insert("POS Profile", "West Till", branch="West", company="A")
        self.cursor.execute("UPDATE `tabPOS Invoice` SET pos_profile='West Till'")
        with patch("ury.ury.api.ury_dashboard.getBranch", return_value="West"), patch(
            "ury.ury.api.ury_dashboard._billing_outlet", return_value={"branch": "West", "pos_profile": "West Till"}
        ):
            metrics = get_shift_metrics()
        self.assertEqual(metrics["covers"], 5)
        self.assertTrue(metrics.get("figures_hidden"))
        self.assertIsNone(metrics["sales"])
        self.assertIsNone(metrics["avg_per_cover"])
        self.assertEqual(metrics["currency_breakdown"], [])

    def test_till_grant_limits_recent_transactions_before_limiting_rows(self):
        self.insert("POS Profile", "Till A", branch="West", company="A")
        self.invoice("allowed", pos_profile="Till A")
        self.invoice("newer", pos_profile="Till B", creation="2026-01-16 01:30")
        self.grants.return_value["POS Profile"] = [{"doc": "Till A", "applicable_for": "POS Invoice"}]
        self.assertEqual([row.name for row in get_recent_transactions(limit=1)], ["allowed"])

    def test_till_grant_limits_cached_invoice_aggregates(self):
        for till, amount in [("Till A", 40), ("Till B", 60)]:
            self.insert("POS Profile", till, branch="West", company="A")
            self.invoice(till, pos_profile=till, grand_total=amount)
            self.invoice(till + " previous", pos_profile=till, grand_total=amount, posting_date="2026-01-09")
            self.invoice(till + " cancelled", pos_profile=till, docstatus=2)
            self.invoice(till + " pending", pos_profile=till, docstatus=0)
        for permission, amount, count in [(None, 100, 2), ("Till A", 40, 1), ("Till B", 60, 1)]:
            if permission:
                self.grants.return_value["POS Profile"] = [{"doc": permission, "applicable_for": "POS Invoice"}]
            pending = next(i for i in get_needs_attention() if i["type"] == "pending_payment")
            with self.subTest(till=permission):
                self.assertEqual((get_shift_metrics()["sales"], get_dashboard_stats()["todays_sales"],
                                  get_baseline()["median_sales"], get_cancelled_invoices_count(),
                                  len(pending["reference"]["names"])), (amount, amount, amount, count, count))

    def test_multiple_branch_grants_enforce_each_owning_company(self):
        self.grants.return_value = {"Branch": [{"doc": "West"}, {"doc": "North"}, {"doc": "East"}]}
        for name, branch, company in [("west", "West", "A"), ("north", "North", "A"), ("east", "East", "B"),
                                      ("wrong-west", "West", "B"), ("wrong-east", "East", "A")]:
            self.invoice(name, branch=branch, company=company)
            self.insert("POS Profile", name, branch=branch, company=company)
            self.insert("POS Opening Entry", name, pos_profile=name, branch=branch, company=company,
                        status="Open", docstatus=1, posting_date="2026-01-15")
        allowed = {"west", "north", "east"}
        with self.subTest(source="shift"):
            self.assertEqual(get_shift_metrics()["sales"], 120)
        with self.subTest(source="transactions"):
            self.assertEqual({row.name for row in get_recent_transactions()}, allowed)
        with self.subTest(source="openings"):
            alert = next(item for item in get_needs_attention() if item["type"] == "unclosed_pos_session")
            self.assertEqual(set(alert["reference"]["names"]), allowed)

    def test_baseline_sales_requires_one_historical_currency(self):
        for currencies, amount, currency, covers in [
            ([], None, None, 0), (["EUR"], 40, "EUR", 2), (["EUR", "USD"], None, None, 4)
        ]:
            if currencies:
                self.invoice(currencies[-1], currency=currencies[-1], posting_date="2026-01-09")
            self.entries.clear()
            baseline = get_baseline()
            with self.subTest(currencies=currencies):
                self.assertEqual((baseline["median_sales"], baseline.get("currency"), baseline["median_covers"]),
                                 (amount, currency, covers))

    def test_multi_branch_kitchen_rows_stay_with_their_profiles_outlet(self):
        self.grants.return_value = {"Branch": [{"doc": "West"}, {"doc": "East"}]}
        for name, branch, owner, minutes in [("west", "West", "A", 10), ("east", "East", "B", 20),
                                             ("wrong", "West", "B", 60)]:
            self.insert("POS Profile", name, branch=branch, company=owner)
            self.insert("URY KOT", name, branch=branch, pos_profile=name, docstatus=0, order_status="Served",
                        start_time_prep="00:00", start_time_serv=f"{minutes // 60:02}:{minutes % 60:02}",
                        creation="2026-01-16 01:10")
            self.insert("URY KOT Error Log", name, branch=branch, pos_profile=name, creation="2026-01-16 01:30")
        with self.subTest(source="shift"):
            self.assertEqual(get_shift_metrics()["avg_ticket_minutes"], 15)
        with self.subTest(source="summary"):
            self.assertEqual(get_dashboard_summary()["pending_kitchen_orders"], 2)
        with self.subTest(source="alerts"):
            alert = next(item for item in get_needs_attention() if item["type"] == "kot_errors")
            self.assertEqual(set(alert["reference"]["names"]), {"east", "west"})

    def test_legacy_dashboard_methods_apply_the_same_till_and_role_boundary(self):
        from ury.api import dashboard as legacy

        self.grants.return_value["POS Profile"] = [{"doc": "Till A", "applicable_for": "POS Invoice"}]
        for till, amount in [("Till A", 40), ("Till B", 200)]:
            self.insert("POS Profile", till, branch="West", company="A")
            self.invoice(till, pos_profile=till, grand_total=amount)
        with self.subTest(endpoint="transactions"):
            self.assertEqual([r.name for r in legacy.get_recent_transactions("West")], ["Till A"])
        with self.subTest(endpoint="summary"):
            self.assertEqual(legacy.get_dashboard_summary("West")["today_sales"], 40)
        self.roles.return_value = ["Employee"]
        for endpoint in [legacy.get_recent_transactions, legacy.get_dashboard_summary, legacy.get_dashboard_charts]:
            with self.subTest(endpoint=endpoint.__name__), self.assertRaises(frappe.PermissionError):
                endpoint("Empty")

    def test_service_panels_follow_till_grants_even_after_cache_is_warm(self):
        from ury.ury.api.ury_service_line import get_running_low, get_service_line

        self.insert("Item", "Tea", is_stock_item=1)
        self.insert("URY Table", "T1", branch="West", occupied=1, is_take_away=0)
        for till, qty, minute in [("Till A", 4, 10), ("Till B", 7, 40)]:
            self.insert("POS Profile", till, branch="West", company="A", warehouse=till)
            self.insert("Bin", till, warehouse=till, item_code="Tea", actual_qty=qty*2)
            self.invoice(till, pos_profile=till)
            self.invoice(till+" draft", pos_profile=till, restaurant_table="T1", docstatus=0,
                         creation=f"2026-01-16 01:{minute}")
            self.insert("POS Invoice Item", till, parent=till, item_code="Tea", item_name="Tea", qty=qty)
        self.invoice("wrong company", company="B", pos_profile="Till A")
        self.insert("POS Invoice Item", "bad", parent="wrong company", item_code="Tea", item_name="Tea", qty=20)
        for till, qty, minutes in [("Till A", 4, 50), ("Till B", 7, 20)]:
            self.grants.return_value["POS Profile"] = [{"doc": till}]
            low = get_running_low("West")
            with self.subTest(till=till, endpoint="running low"):
                self.assertEqual([(r["qty_sold_today"], r["remaining"]) for r in low], [(qty, qty*2)])
            with self.subTest(till=till, endpoint="service line"):
                self.assertEqual(get_service_line("West")[0]["minutes"], minutes)
        for endpoint in [get_running_low, get_service_line]:
            with self.subTest(endpoint=endpoint.__name__), self.assertRaises(frappe.PermissionError):
                endpoint("East")

    def test_fallback_owners_match_for_selected_and_combined_branches(self):
        self.cursor.execute("UPDATE `tabBranch` SET company=NULL WHERE name IN ('West', 'North')")
        self.insert("URY Restaurant", "West Restaurant", branch="West", company="A")
        self.insert("POS Profile", "North Till", branch="North", company="B")
        self.grants.return_value = {"Branch": [{"doc": "West"}, {"doc": "North"}]}
        for outlet, owner in [("West", "A"), ("North", "B")]:
            for company in ["A", "B"]:
                self.invoice(outlet+company, branch=outlet, company=company)
            with self.subTest(branch=outlet):
                self.assertEqual([r.name for r in get_recent_transactions(outlet)], [outlet+owner])
        with self.subTest(branch="both"):
            self.assertEqual({r.name for r in get_recent_transactions()}, {"WestA", "NorthB"})
        self.insert("Branch", "Unconfigured")
        self.grants.return_value = {"Branch": [{"doc": "Unconfigured"}]}
        for selected in ["Unconfigured", None]:
            with self.subTest(branch=selected), self.assertRaises(frappe.PermissionError):
                get_recent_transactions(selected)

    def test_single_branch_kitchen_rows_require_the_profiles_company(self):
        for till, company, minutes in [("good", "A", 10), ("bad", "B", 50)]:
            self.insert("POS Profile", till, branch="West", company=company)
            self.insert("URY KOT", till, branch="West", pos_profile=till, docstatus=0, order_status="Served",
                        start_time_prep="00:00", start_time_serv=f"00:{minutes}", creation="2026-01-16 01:10")
            self.insert("URY KOT Error Log", till, branch="West", pos_profile=till, creation="2026-01-16 01:30")
        for user in ["dashboard-fixture", "Administrator"]:
            frappe.session.user = user
            with self.subTest(user=user, source="tickets"):
                self.assertEqual(get_shift_metrics("West")["avg_ticket_minutes"], 10)
            with self.subTest(user=user, source="pending"):
                self.assertEqual(get_dashboard_summary("West")["pending_kitchen_orders"], 1)
            with self.subTest(user=user, source="errors"):
                alert = next(i for i in get_needs_attention("West") if i["type"] == "kot_errors")
                self.assertEqual(alert["reference"]["names"], ["good"])

    def test_comparison_requires_one_matching_currency_across_both_windows(self):
        self.invoice("today", grand_total=100)
        self.invoice("previous", grand_total=50, posting_date="2026-01-09")
        for name, updates, current, previous, pct in [
            ("same", [], "USD", "USD", 100), ("different", [("previous", "EUR")], "USD", "EUR", None),
            ("mixed history", [], "USD", None, None), ("mixed current", [], None, None, None),
        ]:
            for invoice, code in updates:
                self.cursor.execute("UPDATE `tabPOS Invoice` SET currency=%s WHERE name=%s", (code, invoice))
            if name == "mixed history":
                self.invoice("older", posting_date="2026-01-02", currency="USD")
            if name == "mixed current":
                self.invoice("today euros", currency="EUR")
            self.entries.clear()
            result = get_baseline_comparison("West")
            with self.subTest(window=name):
                self.assertEqual((result["delta"]["sales_pct"], result.get("currency"), result.get("baseline_currency")),
                                 (pct, current, previous))
                self.assertIsNotNone(result["delta"]["covers_pct"])
                if previous is None:
                    self.assertIsNone(result["baseline"]["sales"])
                if current is None:
                    self.assertIsNone(result["current"]["sales"])
