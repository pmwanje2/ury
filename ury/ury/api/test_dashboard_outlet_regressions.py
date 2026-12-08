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
            with patch("frappe.utils.today", return_value="2026-01-01"):
                chart = legacy.get_dashboard_charts()
        self.assertEqual(chart["sales_trend"][-1], self.sql.return_value[0])
        self.assertEqual(len(chart["sales_trend"]), 7)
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
            manager, operational = [call for call in self.cache.get_value.call_args_list
                                    if call.args[0].startswith("ury_dashboard_")][-2:]
            self.assertNotEqual(manager, operational)

    def test_cashier_without_active_till_retains_both_authorized_tills(self):
        tills = [frappe._dict(name=name, branch="East", company="A") for name in ("One", "Two")]
        self.roles.return_value = ["URY Cashier"]
        self.rows.side_effect = lambda dt, **kw: {
            "POS Profile User": [], "POS Profile": tills, "Branch": [frappe._dict(name="East", company="A")],
        }[dt]
        with patch("ury.ury_pos.outlet_context.get_authorized_outlets",
                   return_value=[{"pos_profile": till.name} for till in tills]), patch.object(dash, "_can_bill", return_value=True):
            self.assertEqual(dash.dashboard_scope().pos_profiles, ("One", "Two"))

    def test_waiter_profile_membership_is_independent_of_billing_roles(self):
        self.roles.return_value = ["URY Waiter"]
        self.rows.side_effect = lambda dt, **kw: ["Till"] if dt == "POS Profile User" else self.outlets(dt, **kw)
        with patch.object(dash, "_can_bill", return_value=False):
            scope = dash.dashboard_scope()
        self.assertEqual((scope.tier, scope.branch, scope.pos_profiles), ("ops", "East", "Till"))
        self.billing.assert_not_called()

    def test_all_outlet_work_orders_include_inferred_branch_owners(self):
        self.scope = dash.DashboardScope("mgr", None, None)
        self.rows.side_effect = lambda dt, **kw: {
            "Branch": [frappe._dict(name="East", company=None)],
            "URY Restaurant": [frappe._dict(branch="East", company="A")],
        }[dt]
        query, params = self.department_query(1)
        self.assertIn(("East", "A"), params.get("branch_companies", ()))
        self.assertIn("%(branch_companies)s", query)

    def test_empty_shift_reports_verified_till_currency(self):
        self.sql.side_effect = [[], [frappe._dict(avg_ticket_minutes=None)]]
        self.rows.return_value = [frappe._dict(currency="USD", company="A")]
        self.rows.side_effect = None
        with patch.object(dash, "resolve_scope_currency", return_value="EUR"):
            shift = dash._shift_metrics(self.scope)
        self.assertEqual((shift.get("currency"), shift["sales"], shift["avg_per_cover"]), ("USD", 0, 0))

    def test_all_charts_bind_one_site_date(self):
        with patch.object(legacy, "dashboard_scope", return_value=self.scope), patch(
            "frappe.utils.today", return_value="2031-02-01"
        ) as today:
            legacy.get_dashboard_charts()
        today.assert_called_once_with()
        self.assertEqual(len(self.sql.call_args_list), 7)
        for call in self.sql.call_args_list:
            query, params = call.args
            self.assertNotIn("CURRENT_DATE", query.upper())
            self.assertIn("2031-02-01", params.values())

    def test_catalog_scope_checks_branch_and_inferred_owner_grants(self):
        with patch.object(dash, "branch_owner", return_value="A"), patch("frappe.has_permission", return_value=True):
            self.roles.return_value = ["System Manager"]
            for field in ("Company", "Branch"):
                with self.subTest(field=field), patch("frappe.permissions.get_user_permissions",
                        return_value={field: [{"doc": "Other"}]}), self.assertRaises(frappe.PermissionError):
                    dash._validate_comparable_history_access("East", None)

    def test_billing_scope_includes_branch_membership_and_prefers_active(self):
        self.roles.return_value = ["URY Cashier"]
        tills = [frappe._dict(pos_profile=name, branch="East", company="A") for name in ("Listed", "Branch till")]
        self.rows.side_effect = lambda dt, **kw: ["Listed"] if dt == "POS Profile User" else []
        with patch("ury.ury_pos.outlet_context.get_authorized_outlets", return_value=tills), patch.object(
            dash, "_can_bill", return_value=True
        ), patch.object(dash, "_outlet_scope", side_effect=dash.DashboardScope):
            for active, expected in ((None, ("Branch till", "Listed")), (tills[1], "Branch till")):
                with self.subTest(active=active):
                    self.billing.return_value = active
                    self.assertEqual(dash.dashboard_scope().pos_profiles, expected)
            self.billing.return_value = None
            with patch("frappe.permissions.get_user_permissions", return_value={"POS Profile": [{"doc": "Listed"}]}):
                self.assertEqual(dash.dashboard_scope().pos_profiles, "Listed")

    def test_profile_only_waiter_uses_common_branch(self):
        self.roles.return_value = ["URY Waiter"]
        names = ["East A", "East B"]
        tills = [frappe._dict(name=n, pos_profile=n, branch="East", company="A") for n in names]
        self.rows.side_effect = lambda dt, **kw: {"POS Profile User": names, "POS Profile": tills,
                                                  "Branch": [frappe._dict(name="East", company="A")]}[dt]
        with patch.object(dash, "getBranch", side_effect=frappe.ValidationError), patch(
            "ury.ury_pos.outlet_context.resolve_active_pos_profile", return_value=None
        ), patch("ury.ury_pos.outlet_context.get_authorized_outlets", return_value=tills):
            scope = dash.dashboard_scope()
        self.assertEqual((scope.branch, scope.pos_profiles), ("East", tuple(names)))

    def test_active_cashiers_respect_candidate_grants(self):
        candidates = [frappe._dict(user=user, branch="East", company="A", pos_profile="Till",
                                   outlets=1, members=4) for user in ("ok", "Branch", "Company", "POS Profile")]
        self.sql.side_effect = [candidates, []]
        with patch("ury.ury_pos.outlet_context._get_user_permissions_safe",
                   side_effect=lambda user, **kw: {} if user == "ok" else {user: [{"doc": "Other"}]}):
            self.assertEqual(legacy._outlet_counts(self.scope)["active_cashiers"], 1)

    def test_service_panels_follow_only_their_branch_versions(self):
        versions = {}
        self.cache.get_value.side_effect = lambda key, **kw: versions.get(key)
        west = dash.DashboardScope("mgr", "West", "A", None, (("West", "A"),))
        scopes = [self.scope, self.scope._replace(tier="ops"), west, dash.DashboardScope("mgr", None, None)]
        def panel_keys():
            keys = []
            for scope in scopes:
                with patch.object(line, "dashboard_scope", return_value=scope), patch("frappe.get_all", return_value=[]):
                    line.get_service_line()
                keys.append(self.cache.set_value.call_args.args[0])
            return keys
        before = panel_keys()
        versions.update({"ury:service_line:ver:East": "changed", "ury:service_line:all_version": "changed"})
        self.assertEqual([a != b for a, b in zip(before, panel_keys())], [True, True, False, True])

    def test_catalog_menu_grant_checked_before_menu_read(self):
        self.roles.return_value = ["System Manager"]
        self.rows.side_effect = None
        self.rows.return_value = [frappe._dict(item="Meal")]
        with patch.object(dash, "branch_owner", return_value="A"), patch("frappe.has_permission", return_value=True), patch(
            "frappe.permissions.get_user_permissions", return_value={"Branch": [{"doc": "West", "applicable_for": "URY Menu"}]}
        ), patch("ury.ury.api.ury_production_settings.require_active_menu_for_planning", return_value=True), patch(
            "frappe.get_all", return_value=[]
        ) as read:
            with self.assertRaises(frappe.PermissionError):
                dash.search_branch_items("East")
            read.assert_not_called()

    def test_department_sources_narrow_both_queries_and_cache(self):
        self.roles.return_value = ["System Manager"]
        outlets = ["East", "West"]

        def branches(doctype, filters, fields):
            selected = filters.get("name")
            return [frappe._dict(name=b, company=owner) for b, owner in zip(outlets, ("A", "B"))
                    if not selected or selected == b or selected == ["in", outlets]]

        def department_rows(query, params, as_dict):
            return [dict(department=b, tickets_fired=1, tickets_served=1,
                         work_orders_completed=1, qty_produced=1) for b in outlets
                    if b in (params.get("branch") or outlets)]

        self.rows.side_effect = branches
        self.sql.side_effect = department_rows
        unrestricted = dash.get_department_activity()
        self.assertEqual(len(unrestricted["rows"]), 2)
        unrestricted_key = self.cache.get_value.call_args
        for source in ("URY Production Department", "URY Sales Plan"):
            for field, value in (("Branch", "East"), ("Company", "A")):
                with self.subTest(source=source, field=field), patch("frappe.permissions.get_user_permissions",
                        return_value={field: [{"doc": value, "applicable_for": source}]}):
                    self.assertEqual(dash.dashboard_scope("West").branch, "West")
                    activity = dash.get_department_activity()
                    self.assertEqual([(r["department"], r["tickets_fired"], r["work_orders_completed"])
                                      for r in activity["rows"]], [("East", 1, 1)])
                    self.assertNotEqual(self.cache.get_value.call_args, unrestricted_key)

    def test_history_hides_out_of_scope_production_configuration(self):
        self.roles.return_value = ["System Manager"]
        self.sql.return_value = [dict(item_code="Meal", posting_date="2026-01-07", net_qty=3)]
        config = dict(item="Meal", department="Kitchen", production_unit="Oven", production_policy="Bake", bom="Recipe")
        self.rows.side_effect = lambda dt, **kw: [config] if dt == "URY Item Production Configuration" else []
        for field, value in (("Branch", "West"), ("Company", "B")):
            with self.subTest(field=field), patch.object(dash, "branch_owner", return_value="A"), patch(
                "frappe.has_permission", return_value=True
            ), patch("frappe.permissions.get_user_permissions", return_value={field: [
                {"doc": value, "applicable_for": "URY Item Production Configuration"}
            ]}):
                self.rows.reset_mock()
                item, = dash.get_comparable_weekday_history("2026-01-14", "East")["items"]
                self.assertEqual((item["item_code"], item["total_qty"]), ("Meal", 3))
                self.assertTrue(all(item[key] is None for key in ("department", "production_unit", "production_policy", "bom")))
                self.assertNotIn("URY Item Production Configuration", [call.args[0] for call in self.rows.call_args_list])

    def test_east_menu_count_respects_menu_grants(self):
        def counts(query, params, as_dict):
            if "tabURY Menu" in query:
                return [frappe._dict(outlets=1, members=4 if "East" in params["branches"] else 0)]
            return [frappe._dict(user="staff", branch="East", company="A", pos_profile="Till")]
        self.sql.side_effect = counts
        for field, value in (("Branch", "West"), ("Company", "B")):
            with self.subTest(field=field), patch("frappe.permissions.get_user_permissions",
                    return_value={field: [{"doc": value, "applicable_for": "URY Menu"}]}), patch.object(
                    legacy, "outlet_permission_limits"), patch.object(legacy, "outlet_permitted", return_value=True):
                self.assertEqual(legacy._outlet_counts(self.scope), {"total_menu_items": 0, "active_cashiers": 1})

    def test_catalog_ignores_table_grant(self):
        self.roles.return_value = ["System Manager"]
        self.rows.side_effect = [[dict(item="Meal")], [dict(item_code="Meal")]]
        with patch.object(dash, "branch_owner", return_value="A"), patch("frappe.has_permission", return_value=True), patch(
            "frappe.permissions.get_user_permissions", return_value={"Branch": [{"doc": "West", "applicable_for": "URY Table"}]}
        ), patch("ury.ury.api.ury_production_settings.require_active_menu_for_planning", return_value=False):
            self.assertEqual([row["item_code"] for row in dash.search_branch_items("East")], ["Meal"])

    def test_menu_grant_allows_east_invoice_history(self):
        self.roles.return_value = ["System Manager"]
        with patch.object(dash, "branch_owner", return_value="A"), patch("frappe.has_permission", return_value=True), patch(
            "frappe.permissions.get_user_permissions", return_value={"Branch": [
                {"doc": "East", "applicable_for": "POS Invoice"}, {"doc": "West", "applicable_for": "URY Menu"}]}
        ):
            history = dash.get_comparable_weekday_history("2026-01-07", "East")
        self.assertEqual(history["branch"], "East")
        self.assertEqual(self.sql.call_args.args[1]["branch"], "East")

    def test_restaurant_scope_only_applies_to_inferred_history_owner(self):
        permissions = {"Branch": [
            {"doc": "East", "applicable_for": "POS Invoice"},
            {"doc": "West", "applicable_for": "URY Restaurant"},
        ]}
        self.rows.side_effect = lambda dt, **kw: {
            "Branch": [frappe._dict(name="East", company=None)],
            "URY Restaurant": [frappe._dict(branch="East", company="A")],
        }[dt]
        with patch("frappe.permissions.get_user_permissions", return_value=permissions), patch(
            "frappe.has_permission", return_value=True
        ), patch("frappe.db.get_value", return_value=None) as direct_owner:
            with self.assertRaises(frappe.PermissionError):
                dash.get_comparable_weekday_history("2026-01-14", "East")
            self.sql.assert_not_called()
            self.rows.reset_mock()
            direct_owner.return_value = "A"
            history = dash.get_comparable_weekday_history("2026-01-14", "East")
            self.assertEqual(history["company"], "A")
            self.rows.assert_not_called()

    def test_cashier_count_uses_billing_grants(self):
        self.sql.side_effect = [[frappe._dict(user="cashier", branch="East", company="A", pos_profile="Till")], []]
        with patch("ury.ury_pos.outlet_context._get_user_permissions_safe", return_value={"Branch": [
            {"doc": "West", "applicable_for": "POS Invoice"}, {"doc": "East", "applicable_for": "Stock Entry"},
        ]}):
            self.assertEqual(legacy._outlet_counts(self.scope)["active_cashiers"], 0)

    def test_disjoint_void_profiles_have_no_currency_row(self):
        with patch.object(void_reporting, "report_scope", return_value={"branch": ["in", ["East"]], "pos_profile": "Other"}):
            summary = void_reporting.day_summary("East", "2026-01-01", pos_profiles="Till")
        self.assertEqual(summary["currency_breakdown"], [])
        self.assertEqual(summary["total_void_value"], 0)

class TestLegacyChartPeriods(TestCase):
    def setUp(self):
        self.scope = dash.DashboardScope("mgr", "East", "A", "Till", (("East", "A"),))
        # Shadow just the three chart sources on this connection.
        self.addCleanup(frappe.db.rollback)
        tables = {
            "POS Invoice": """name varchar(40), branch varchar(40), company varchar(40), pos_profile varchar(40),
                currency varchar(3), docstatus int, status varchar(20), posting_date date, posting_time time,
                grand_total decimal(12,2), order_type varchar(40)""",
            "Sales Invoice Payment": "parent varchar(40), parenttype varchar(40), mode_of_payment varchar(40), amount decimal",
            "POS Invoice Item": """parent varchar(40), parenttype varchar(40), item_name varchar(40), qty int,
                amount decimal, custom_course varchar(40)""",
        }
        for table, columns in tables.items():
            frappe.db.sql(f"CREATE TEMPORARY TABLE `tab{table}` ({columns})")
            self.addCleanup(frappe.db._cursor.execute, f"DROP TEMPORARY TABLE `tab{table}`")

    def test_history_units_come_from_invoice_rows_when_item_is_hidden(self):
        frappe.db.sql("ALTER TABLE `tabPOS Invoice` ADD is_return int DEFAULT 0")
        frappe.db.sql("""ALTER TABLE `tabPOS Invoice Item`
            ADD item_code varchar(40), ADD uom varchar(20), ADD stock_uom varchar(20), ADD stock_qty int""")
        frappe.db.sql("""INSERT INTO `tabPOS Invoice` (name, branch, company, status, posting_date, docstatus)
            VALUES ('Sale', 'East', 'A', 'Paid', '2026-01-07', 1)""")
        frappe.db.sql("""INSERT INTO `tabPOS Invoice Item` (parent, item_code, qty, uom, stock_qty, stock_uom)
            VALUES ('Sale', 'Flour', 2, 'Bag', 10, 'Kg'), ('Sale', 'Rice', 3, 'Kg', NULL, NULL),
                   ('Sale', 'Unknown', 4, NULL, NULL, NULL), ('Sale', 'Mixed', 1, 'Box', NULL, NULL),
                   ('Sale', 'Mixed', 2, 'Pack', NULL, NULL)""")
        with patch("frappe.session", frappe._dict(user="manager")), patch.object(dash, "getBranch", return_value="East"), patch(
            "frappe.get_roles", return_value=[]
        ), patch("frappe.db.get_value", return_value="A"), patch("frappe.has_permission", return_value=True), patch(
            "frappe.permissions.get_user_permissions", return_value={"Branch": [{"doc": "West", "applicable_for": "Item"}]}
        ), patch("frappe.db.get_all", return_value=[]) as metadata:
            items = dash.get_comparable_weekday_history("2026-01-14", "East")["items"]
        self.assertNotIn("Item", [call.args[0] for call in metadata.call_args_list])
        self.assertEqual({row["item_code"]: (row["average_qty"], row["stock_uom"]) for row in items},
                         {"Flour": (10, "Kg"), "Rice": (3, "Kg"), "Unknown": (4, ""), "Mixed": (3, "")})

    def test_only_todays_scoped_invoices_contribute_to_hourly_sales(self):
        for day, till, amount in [("2026-01-06", "Till", 30), ("2026-01-07", "Till", 10), ("2026-01-07", "Other", 90)]:
            frappe.db.sql("""INSERT INTO `tabPOS Invoice` VALUES
                (%s, 'East', 'A', %s, 'USD', 1, 'Paid', %s, '09:42:00', %s, 'Dine In')""",
                (day + till, till, day, amount))
        with patch.object(legacy, "dashboard_scope", return_value=self.scope), patch("frappe.utils.today", return_value="2026-01-07"):
            charts = legacy.get_dashboard_charts()
        self.assertEqual([(r.hour, r.sales) for r in charts["hourly_sales"]], [("09:00", 10)])
        self.assertEqual([(str(r["date"]), r["sales"]) for r in charts["sales_trend"]],
                         [(f"2026-01-{i:02}", amount) for i, amount in enumerate([0, 0, 0, 0, 0, 30, 10], start=1)])

    def test_submitted_partial_refund_nets_to_eighty(self):
        for status, amount, docstatus in [("Credit Note Issued", 100, 1), ("Return", -20, 1), ("Draft", 40, 0)]:
            frappe.db.sql("""INSERT INTO `tabPOS Invoice` VALUES
                (%s, 'East', 'A', 'Till', 'USD', %s, %s, '2026-01-07', '09:42:00', %s, 'Dine In')""",
                (status, docstatus, status, amount))
        with patch.object(legacy, "dashboard_scope", return_value=self.scope), patch("frappe.utils.today", return_value="2026-01-07"):
            charts = legacy.get_dashboard_charts()
        self.assertEqual(charts["sales_trend"][-1]["sales"], 80)
