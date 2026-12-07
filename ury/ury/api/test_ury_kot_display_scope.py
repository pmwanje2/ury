import sqlite3
import unittest
from uuid import uuid4
from unittest.mock import MagicMock, patch

import frappe
from ury.ury.api import ury_kot_display as display


class ProductionScope(unittest.TestCase):
    def setUp(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.row_factory = sqlite3.Row
        db.executescript("""
            CREATE TABLE tabBranch (name, branch, company);
            CREATE TABLE tabCompany (name, company_name);
            CREATE TABLE `tabURY User` (parent, parenttype, user);
            INSERT INTO tabBranch VALUES ('B1','First','C1'),('B2','Other','C2'),('B3','Third','C1');
            INSERT INTO tabCompany VALUES ('C1','First Co'),('C2','Other Co');
            INSERT INTO `tabURY User` VALUES ('B1','Branch','kitchen'),('B3','Branch','kitchen'),
                ('B2','Branch','other'),('B2','Other','kitchen');
        """)
        def sql(query, values=(), as_dict=False):
            if isinstance(values, str):
                values = (values,)
            return [dict(row) for row in db.execute(query.replace("%s", "?"), values)]
        self.enterContext(patch.object(frappe, "db", MagicMock())).sql.side_effect = sql
        self.session = self.enterContext(patch.object(frappe, "session", MagicMock()))
        self.session.user = "kitchen"
        self.enterContext(patch("frappe.core.doctype.user_permission.user_permission.get_user_permissions", return_value={}))
        self.roles = self.enterContext(patch.object(frappe, "get_roles", return_value=["Restaurant Kitchen"]))

    def test_all_own_assignments_and_distinct_companies(self):
        self.assertEqual(display.get_production_scope(), {
            "companies": [{"name": "C1", "company_name": "First Co"}],
            "branches": [{"name": "B1", "branch": "First", "company": "C1"},
                         {"name": "B3", "branch": "Third", "company": "C1"}],
        })

    def test_station_selection_uses_all_and_only_assigned_branches(self):
        self.enterContext(patch.object(display, "getBranch", return_value="B1"))
        station = frappe._dict(name="Kitchen 3", branch="B3", company="C1", enabled=1)
        self.enterContext(patch("ury.ury.doctype.ury_production_unit.station_scope.station_company",
                                side_effect=lambda unit: unit.get("company")))
        stations = self.enterContext(patch.object(frappe, "get_all", return_value=[station]))
        self.assertEqual(display.get_production_units("C1", "B3"), [{"name": "Kitchen 3", "enabled": 1}])
        self.assertEqual(stations.call_args.kwargs["filters"], {"branch": "B3"})
        stations.reset_mock()
        self.assertEqual(display.get_production_units("C2", "B2"), [])
        stations.assert_not_called()

    def test_kitchen_admin(self):
        self.roles.return_value = ["URY Admin"]
        scope = display.get_production_scope()
        self.assertEqual([row["name"] for row in scope["branches"]], ["B1", "B2", "B3"])
        self.assertEqual([row["name"] for row in scope["companies"]], ["C1", "C2"])

    def test_guest(self):
        self.session.user = "Guest"
        with self.assertRaises(frappe.PermissionError):
            display.get_production_scope()


class InstalledKitchenScope(unittest.TestCase):
    """Exercise the KDS through Frappe's real role and document permission checks."""

    def setUp(self):
        if not getattr(frappe.local, "site", None):
            self.skipTest("Requires an installed Frappe site")
        from ury.ury.api.test_receipt_station_boundaries import row
        from ury.ury_pos.api import getBranch
        from werkzeug.wrappers import Request

        frappe.set_user("Administrator")
        self.addCleanup(frappe.db.rollback)
        self.addCleanup(frappe.set_user, "Administrator")
        self.enterContext(patch.object(frappe.local, "request", Request.from_values(method="POST"), create=True))
        prefix = "kds-" + uuid4().hex[:8]
        self.user = prefix + "@example.test"
        if not frappe.db.exists("Role", "Restaurant Kitchen"):
            frappe.get_doc({"doctype": "Role", "role_name": "Restaurant Kitchen", "desk_access": 1}).insert()
        user = frappe.get_doc({"doctype": "User", "email": self.user, "first_name": "Kitchen",
                               "enabled": 1, "user_type": "System User", "send_welcome_email": 0}).insert()
        user.add_roles("Restaurant Kitchen")
        self.c1, self.c2 = [row("Company", name=prefix + code, abbr=prefix[-6:] + code).name for code in ("a", "b")]
        self.b1, self.b2, self.b3 = [prefix + str(i) for i in range(1, 4)]
        self.units, self.kots, self.items, self.orders = {}, {}, {}, {}
        for branch in (self.b1, self.b2, self.b3):
            company = self.c2 if branch == self.b2 else self.c1
            row("Branch", name=branch, branch=branch, company=company)
            if branch != self.b2:
                row("URY User", parenttype="Branch", parentfield="user", parent=branch, user=self.user)
                row("User Permission", user=self.user, allow="Branch", for_value=branch,
                    apply_to_all_doctypes=1, is_default=int(branch == self.b1))
            self.units[branch] = row("URY Production Unit", name=branch + "-expo", branch=branch,
                                     production=branch + "-expo", company=company, enabled=1, custom_is_expo=1).name
            profile = row("POS Profile", name=branch + "-pos", branch=branch, company=company, ury_enable_hold_fire=1)
            order = row("POS Invoice", name=branch + "-order", branch=branch, company=company, pos_profile=profile.name)
            self.orders[branch] = order.name
            row("POS Invoice Item", name=branch + "-held", parenttype="POS Invoice", parentfield="items",
                parent=order.name, ury_held=1, fire_at=frappe.utils.now_datetime(), qty=1)
            kot = row("URY KOT", name=branch + "-kot", branch=branch, invoice=order.name, pos_profile=profile.name,
                      production=self.units[branch], type="New Order", order_status="Ready For Prepare",
                      docstatus=1, verified=0)
            item = row("URY KOT Items", parenttype="URY KOT", parentfield="kot_items", parent=kot.name, quantity=1)
            row("URY KOT Item Execution", kot=kot.name, kot_item=item.name, branch=branch, company=company,
                production_unit=self.units[branch], state="READY", revision_key=item.name, idempotency_key=item.name)
            self.kots[branch], self.items[branch] = kot.name, item.name
        frappe.clear_cache(user=self.user)
        frappe.set_user(self.user)
        self.assertEqual(getBranch(), self.b1)
        self.assertFalse(frappe.has_permission("URY Production Unit", "read"))
        self.assertFalse(frappe.has_permission("URY KOT", "read"))
        self.assertFalse(frappe.has_permission("URY KOT", "write"))

    def test_scoped_station_and_ticket_reads(self):
        self.assertEqual({r["name"] for r in display.get_production_scope()["branches"]}, {self.b1, self.b3})
        for branch in (self.b1, self.b3):
            with self.subTest(branch=branch):
                self.assertEqual([u["name"] for u in display.get_production_units(self.c1, branch)], [self.units[branch]])
                board = display.kot_list(self.units[branch])
                self.assertEqual([k["name"] for k in board["KOT"]], [self.kots[branch]])
                self.assertEqual(display.production_unit_counts([self.units[branch]])[self.units[branch]]["active_orders"], 1)
        self.assertEqual(display.get_production_units(self.c2, self.b3), [])
        self.assertEqual(display.get_production_units(self.c2, self.b2), [])
        with self.assertRaises(frappe.PermissionError):
            display.kot_list(self.units[self.b2])

    def test_kitchen_transitions_and_recall(self):
        from ury.ury.api.ury_kot_item_execution_service import serve_item_execution
        from ury.ury.api.ury_kot_execution_service import start_execution
        for branch in (self.b1, self.b3):
            with self.subTest(branch=branch):
                self.assertEqual(start_execution(self.kots[branch], "start")["state"], "IN_PREPARATION")
                self.assertEqual(serve_item_execution(self.items[branch], "serve")["state"], "SERVED")
                display.serve_kot(self.kots[branch])
                served = display.recent_served_kots(branch, self.units[branch])
                self.assertEqual([k.name for k in served["kots"]], [self.kots[branch]])
                display.recall_kot(self.kots[branch])
                self.assertEqual(frappe.db.get_value("URY KOT", self.kots[branch], "order_status"), "Ready For Prepare")
        for action in (display.serve_kot, display.recall_kot, lambda _: serve_item_execution(self.items[self.b2], "serve")):
            with self.subTest(action=action), self.assertRaises(frappe.PermissionError):
                action(self.kots[self.b2])
        with self.assertRaises(frappe.PermissionError):
            display.confirm_cancel_kot(self.kots[self.b1])
        with self.assertRaises(frappe.PermissionError):
            display.save_station_device_config(self.units[self.b1], {})

    def test_expo_bump_checks_invoice_station_and_ticket_scope(self):
        for branch in (self.b3, self.b2):
            args = (self.orders[branch], self.units[branch], [self.kots[branch]])
            if branch == self.b2:
                with self.assertRaises(frappe.PermissionError):
                    display.expo_bump_order(*args)
            else:
                self.assertEqual(display.expo_bump_order(*args)["served_kots"], [self.kots[branch]])

    def test_selector_respects_effective_branch_permission(self):
        frappe.set_user("Administrator")
        frappe.db.delete("User Permission", {"user": self.user, "allow": "Branch", "for_value": self.b3})
        frappe.clear_cache(user=self.user)
        frappe.set_user(self.user)
        self.assertEqual(display.get_production_units(self.c1, self.b3), [])
        scope = display.get_production_scope()
        self.assertEqual([branch["name"] for branch in scope["branches"]], [self.b1])
        self.assertEqual([company["name"] for company in scope["companies"]], [self.c1])

    def test_company_restriction_on_assigned_branch(self):
        from ury.ury.api.test_receipt_station_boundaries import row
        from ury.ury.api.ury_kot_item_execution_service import serve_item_execution
        frappe.set_user("Administrator")
        row("User Permission", user=self.user, allow="Company", for_value=self.c2, apply_to_all_doctypes=1)
        frappe.clear_cache(user=self.user)
        frappe.set_user(self.user)
        self.assertEqual(display.get_production_units(self.c1, self.b3), [])
        self.assertEqual(display.get_production_scope(), {"companies": [], "branches": []})
        for action in (lambda: display.kot_list(self.units[self.b3]),
                       lambda: display.serve_kot(self.kots[self.b3]),
                       lambda: display.recall_kot(self.kots[self.b3]),
                       lambda: serve_item_execution(self.items[self.b3], "serve")):
            with self.subTest(action=action), self.assertRaises(frappe.PermissionError):
                action()

    def test_retry_after_assignment_revocation(self):
        from ury.ury.api.ury_kot_execution_service import start_execution
        # A writer can create the original execution even before the KDS-specific grant.
        frappe.set_user("Administrator")
        frappe.get_doc("User", self.user).add_roles("System Manager")
        frappe.clear_cache(user=self.user)
        frappe.set_user(self.user)
        self.assertEqual(start_execution(self.kots[self.b3], "start")["started_by"], self.user)
        frappe.db.delete("URY User", {"parent": self.b3, "user": self.user})
        with self.assertRaises(frappe.PermissionError):
            start_execution(self.kots[self.b3], "start")

    def test_secondary_outlet_actions_respect_document_permissions(self):
        from ury.ury.api.test_receipt_station_boundaries import row
        with self.assertRaises(frappe.PermissionError):
            display.fire_held_kitchen_items(self.units[self.b3], self.orders[self.b3], self.b3 + "-held")
        with self.subTest(role="kitchen read"):
            self.assertEqual([r.line for r in display.list_held_kitchen_items(self.units[self.b3])], [self.b3 + "-held"])

        frappe.set_user("Administrator")
        frappe.get_doc("User", self.user).add_roles("System Manager", "Accounts Manager")
        row("User Permission", user=self.user, allow="Branch", for_value=self.b2, apply_to_all_doctypes=1)
        frappe.clear_cache(user=self.user)
        frappe.set_user(self.user)
        for branch in (self.b3, self.b2):
            actions = (
                lambda: display.list_held_kitchen_items(self.units[branch]),
                lambda: display.fire_held_kitchen_items(self.units[branch], self.orders[branch], branch + "-held"),
                lambda: display.set_check_priority(self.orders[branch], is_rush=1),
                lambda: display.save_station_device_config(self.units[branch], {}),
            )
            with patch("ury.ury.doctype.ury_order.ury_order._release_held_rows") as release:
                for index, action in enumerate(actions):
                    with self.subTest(branch=branch, action=index):
                        if branch == self.b2:
                            with self.assertRaises(frappe.PermissionError):
                                action()
                        else:
                            action()
                self.assertEqual(release.call_count, int(branch == self.b3))

    def test_branch_denial_precedes_cancellation(self):
        from ury.ury.api.ury_kot_item_execution_service import serve_item_execution
        from ury.ury.api.test_receipt_station_boundaries import row
        frappe.set_user("Administrator")
        frappe.get_doc("User", self.user).add_roles("System Manager")
        row("User Permission", user=self.user, allow="Branch", for_value=self.b2, apply_to_all_doctypes=1)
        frappe.db.set_value("URY KOT", self.kots[self.b2], "type", "Cancelled")
        frappe.clear_cache(user=self.user)
        frappe.set_user(self.user)
        self.assertTrue(frappe.has_permission("URY KOT", "write", doc=self.kots[self.b2]))
        with self.subTest(action="serve ticket"), self.assertRaises(frappe.PermissionError):
            display.serve_kot(self.kots[self.b2])
        with self.subTest(action="serve item"), self.assertRaises(frappe.PermissionError):
            serve_item_execution(self.items[self.b2], "serve")
