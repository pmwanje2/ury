"""Setup coverage contracts, exercised without a site or installed Frappe."""
import importlib
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace as Doc
from unittest.mock import MagicMock, patch


class CoverageTests(unittest.TestCase):
    def setUp(self):
        self.f = MagicMock()
        self.f.flags = {}
        self.f.db.get_single_value.return_value = None
        self.f.throw.side_effect = lambda msg: self.fail_guard(msg)
        utils = MagicMock()
        utils.cint.side_effect = lambda n: int(n or 0)
        self.enter_patcher(patch.dict(sys.modules, {"frappe": self.f, "frappe.utils": utils}))
        self.c = importlib.import_module("ury.ury.api.ury_kot_routing_coverage")
        self.enter_patcher(patch.object(self.c, "frappe", self.f))
        self.routed = False
        self.live = ["Eggs"]
        self.real_status = self.c.routing_status
        self.status = self.enter_patcher(patch.object(self.c, "routing_status", side_effect=self.rows))
        self.enter_patcher(patch.object(self.c, "live_menu_items", side_effect=lambda b: self.live))
        self.f.get_all.return_value = ["East"]

    def enter_patcher(self, patcher):
        self.addCleanup(patcher.stop)
        return patcher.start()

    @staticmethod
    def fail_guard(msg):
        raise ValueError(msg)

    def rows(self, branch, codes, **kwargs):
        return [dict(item_code=c, item_group="Breakfast", routed=self.routed,
                     units=["Kitchen"] if self.routed else [], tier=None,
                     matched_group=None, reason_code=None) for c in codes]

    def doc(self, before=None, **fields):
        return Doc(flags=Doc(), get_doc_before_save=lambda: before, **fields)

    def menu(self, enabled=True, old=None):
        return self.doc(old, branch="East", enabled=enabled,
                        items=[Doc(name="row1", item="Eggs", disabled=0)])

    def test_new_menu_row(self):
        old = self.menu()
        old.items = []
        with self.assertRaisesRegex(ValueError, "MENU-ITEM-NO-STATION.*Breakfast.*Eggs"):
            self.c.validate_menu(self.menu(old=old))

    def test_disabled_menu(self):
        self.c.validate_menu(self.menu(False))
        self.status.assert_not_called()

    def test_warn_mode(self):
        self.f.db.get_single_value.return_value = "Warn"
        self.c.validate_menu(self.menu())
        self.assertEqual(self.f.msgprint.call_args.kwargs["indicator"], "orange")

    def test_old_gap_allows_price_change(self):
        self.c.validate_menu(self.menu(old=self.menu()))
        self.assertEqual(self.f.msgprint.call_args.kwargs["indicator"], "orange")

    def test_reenabled_menu(self):
        with self.assertRaisesRegex(ValueError, "MENU-ITEM-NO-STATION"):
            self.c.validate_menu(self.menu(old=self.menu(False)))

    def station(self, old, new):
        def unit(groups, before=None):
            return self.doc(before, branch="East", name="Kitchen", enabled=1,
                            item_groups=[Doc(item_group=g) for g in groups])
        doc = unit(new, unit(old))
        self.routed = True
        self.c.stash_station(doc)
        return doc

    def test_remove_used_group(self):
        doc = self.station(["Food"], [])
        self.routed = False
        with self.assertRaisesRegex(ValueError, "MENU-ITEM-NO-STATION"):
            self.c.check_stashed(doc)

    def test_remove_unused_group(self):
        doc = self.station(["Food", "Unused"], ["Food"])
        self.c.check_stashed(doc)

    def test_add_group(self):
        doc = self.station(["Food"], ["Food", "Unused"])
        self.c.check_stashed(doc)
        self.status.assert_not_called()

    def item_change(self):
        doc = self.doc(Doc(item_group="Food"), name="Eggs", item_group="Breakfast")
        self.c.stash_item(doc)
        self.c.check_stashed(doc)

    def test_live_item_group_change(self):
        with self.assertRaisesRegex(ValueError, "MENU-ITEM-NO-STATION"):
            self.item_change()

    def test_off_menu_item_change(self):
        self.live = []
        self.item_change()

    def test_move_breakfast_subtree(self):
        doc = self.doc(Doc(parent_item_group="Food", lft=2, rgt=5), name="Breakfast",
                       parent_item_group="Menu")
        self.f.get_all.side_effect = lambda dt, **kw: {
            "Branch": ["East"], "Item Group": [dict(name="Breakfast", lft=2, rgt=5)], "Item": ["Eggs"]}[dt]
        self.routed = True
        self.c.stash_item_group(doc)
        self.routed = False
        with self.assertRaisesRegex(ValueError, "MENU-ITEM-NO-STATION"):
            self.c.check_stashed(doc)

    def test_stale_station_is_configured(self):
        with patch.object(self.c, "resolve_configured_units", return_value=(["Kitchen"], "item_group", "Food")):
            self.f.db.get_value.side_effect = lambda dt, *args, **kw: {
                "Item": "Breakfast", "Branch": "Co", "URY Production Unit":
                dict(enabled=1, branch="East", custom_last_heartbeat=None, custom_failover_active=1)}[dt]
            # Exercise the real projector without the menu test double.
            result = self.real_status("East", ["Eggs"])
            self.assertTrue(result[0]["routed"])
            self.assertEqual(result[0]["matched_group"], "Food")

    def test_direct_retail(self):
        with patch.object(self.c, "resolve_configured_units", return_value=([], "direct_retail", None)):
            rows = self.real_status("East", ["Bottle"])
            self.assertFalse(any(not row["routed"] for row in rows))

    def test_wizard_defers_until_stations_exist(self):
        source = (Path(__file__).parent / "minimal/business_setup.py").read_text()
        wizard = source.split("def _run_configure_data(")[1]
        self.assertLess(wizard.index("skip_kitchen_routing_check"), wizard.index("menu_doc.insert()"))
        self.assertLess(wizard.index("prod_doc.insert()"), wizard.index("check_branch_coverage("))
        self.assertLess(wizard.index("check_branch_coverage("), wizard.rindex("frappe.db.commit()"))
        menu = self.menu()
        menu.flags.skip_kitchen_routing_check = True
        self.c.validate_menu(menu)
        self.routed = True
        self.c.check_branch_coverage("East")
        self.routed = False
        with self.assertRaisesRegex(ValueError, "MENU-ITEM-NO-STATION"):
            self.c.check_branch_coverage("East")

    def test_migration_flags_and_data_import(self):
        for flag in ("in_install", "in_migrate", "in_patch"):
            self.f.flags = {flag: True}
            self.assertEqual(self.c.guard_mode(), "Warn")
        self.f.flags = {"in_import": True}
        with self.assertRaisesRegex(ValueError, "MENU-ITEM-NO-STATION"):
            self.c.validate_menu(self.menu())

    def test_invalid_subtree_bounds_check_exact_group_only(self):
        for lft, rgt in ((8, 2), (4, 4), (0, 5), (-1, 5), (False, True), (True, 5),
                         (1, True), (1.0, 5), (None, 5), (1, None), ("1", 5)):
            with self.subTest(lft=lft, rgt=rgt):
                doc = self.doc(Doc(parent_item_group="Food", lft=lft, rgt=rgt),
                               name="Breakfast", parent_item_group="Menu")
                def get_all(doctype, **kw):
                    if doctype == "Item Group":
                        self.fail("Invalid bounds must never trigger a subtree query")
                    if doctype == "Item":
                        groups = kw["filters"]["item_group"]
                        if isinstance(groups, (tuple, list)):
                            self.assertEqual(list(groups[1]), ["Breakfast"])
                        else:
                            self.assertEqual(groups, "Breakfast")
                        return ["Eggs"]
                    self.assertEqual(doctype, "Branch")
                    return ["East"]
                self.f.get_all.side_effect = get_all
                self.c.stash_item_group(doc)
                with self.assertRaisesRegex(ValueError, "MENU-ITEM-NO-STATION"):
                    self.c.check_stashed(doc)

    def test_bad_subtree_candidates_do_not_stash_unrelated_live_items(self):
        bounds = [(-1, 10), (8, 2), (4, 4), (0, 10), (True, 8)]
        bad = [dict(name=f"Other{i}", lft=lft, rgt=rgt) for i, (lft, rgt) in enumerate(bounds)]
        candidates = [dict(name="Child", lft=3, rgt=4), *bad]
        def query(dt, **kw):
            if dt == "Item Group":
                return [r["name"] for r in candidates] if kw.get("pluck") else candidates
            if dt == "Item":
                self.assertEqual(set(kw["filters"]["item_group"][1]), {"Breakfast", "Child"})
                return ["Eggs"]
            return ["East"]
        doc = self.doc(Doc(parent_item_group="Food", lft=2, rgt=5), name="Breakfast", parent_item_group="Menu")
        self.f.get_all.side_effect = query
        self.c.stash_item_group(doc)
        self.assertEqual(doc.flags.routing_items["East"], {"Eggs"})

    def test_failover_topology_changes_enforce_mode(self):
        for mode in ("Block", "Warn"):
            for edited, primary_enabled, backup_enabled in (("Kitchen", 1, 0), ("Backup", 0, 1)):
                with self.subTest(mode=mode, station=edited):
                    states = {
                        "Kitchen": dict(branch="East", enabled=primary_enabled, custom_failover_production_unit="Backup"),
                        "Backup": dict(branch="East", enabled=backup_enabled, custom_failover_production_unit=None),
                    }
                    self.f.db.get_value.side_effect = lambda dt, name, *a, **k: (
                        states[name] if dt == "URY Production Unit" else "Food" if dt == "Item" else "Co"
                    )
                    self.f.db.get_single_value.return_value = mode
                    self.f.msgprint.reset_mock()
                    old = Doc(item_groups=[], **states[edited])
                    doc = self.doc(old, name=edited, item_groups=[], **{**states[edited], "enabled": 0})
                    with (patch.object(self.c, "routing_status", self.real_status),
                          patch.object(self.c, "resolve_configured_units", return_value=(["Kitchen"], "exact", None))):
                        self.c.stash_station(doc)
                        states[edited]["enabled"] = 0
                        if mode == "Block":
                            with self.assertRaisesRegex(ValueError, "MENU-ITEM-NO-STATION"):
                                self.c.check_stashed(doc)
                        else:
                            self.c.check_stashed(doc)
                            self.f.msgprint.assert_called_once()
                            self.assertEqual(self.f.msgprint.call_args.kwargs["indicator"], "orange")

    def test_disabled_failover_cycle_and_enabled_terminal(self):
        states = {
            "Kitchen": dict(enabled=0, branch="East", custom_failover_production_unit="Backup"),
            "Backup": dict(enabled=0, branch="East", custom_failover_production_unit="Kitchen"),
        }
        self.f.db.get_value.side_effect = lambda dt, name, *a, **k: states[name] if dt == "URY Production Unit" else "Food"
        with (patch.object(self.c, "routing_status", self.real_status),
              patch.object(self.c, "resolve_configured_units", return_value=(["Kitchen"], "exact", None))):
            row, = self.c.routing_status("East", ["Eggs"])
            self.assertEqual((row["routed"], row["reason_code"]), (False, "ROUTING_FAILOVER_CYCLE"))
            with self.assertRaisesRegex(ValueError, "MENU-ITEM-NO-STATION"):
                self.c.enforce("East", ["Eggs"])
            self.f.db.get_single_value.return_value = "Warn"
            self.c.enforce("East", ["Eggs"])
            self.assertEqual(self.f.msgprint.call_args.kwargs["indicator"], "orange")
            states["Backup"]["enabled"] = 1
            self.assertTrue(self.real_status("East", ["Eggs"])[0]["routed"])


class OperationalMenuTests(unittest.TestCase):
    def setUp(self):
        self.f = MagicMock()
        self.f.flags = {}
        self.f.db.get_single_value.return_value = "Block"
        self.f.throw.side_effect = lambda msg: CoverageTests.fail_guard(msg)
        modules = {"frappe": self.f, "frappe.utils": MagicMock()}
        modules["frappe.utils"].cint.side_effect = lambda value: int(value or 0)
        for name in ("ury_bom_compiler", "ury_production_context", "ury_inventory_projection",
                     "ury_projection_service", "ury_sales_plan_commit", "ury_stock_policy", "ury_reservation_service"):
            modules["ury.ury.api." + name] = MagicMock()
        self.enterContext(patch.dict(sys.modules, modules))
        self.c = importlib.import_module("ury.ury.api.ury_kot_routing_coverage")
        availability = importlib.import_module("ury.ury.api.ury_availability")
        self.enterContext(patch.object(self.c, "frappe", self.f))
        self.enterContext(patch.object(availability, "frappe", self.f))
        self.menu = dict(name="Breakfast", branch="West", enabled=1)
        self.restaurant = dict(name="Cafe", branch="East", active_menu=None,
                               room_wise_menu=0, order_type_wise_menu=0)
        self.period = dict(parent="Cafe", parenttype="URY Restaurant", menu="Breakfast", enabled=1)
        self.tables = {
            "Branch": [dict(name="East"), dict(name="West")],
            "URY Restaurant": [self.restaurant], "URY Menu": [self.menu],
            "URY Restaurant Serving Period": [self.period], "Menu for Room": [], "Order Type Menu": [],
            "URY Menu Item": [dict(parent="Breakfast", parenttype="URY Menu", item="Eggs", item_name="Eggs", disabled=0)],
        }
        self.f.get_all.side_effect = self.get_all
        self.f.db.get_value.side_effect = lambda dt, name, field: self.menu[field] if dt == "URY Menu" else None
        self.enterContext(patch.object(self.c, "routing_status", side_effect=lambda branch, codes: [
            dict(item_code=i, item_group="Breakfast", routed=branch == "West") for i in codes
        ]))

    def get_all(self, dt, filters=None, pluck=None, **kw):
        rows = self.tables[dt]
        for field, value in (filters or {}).items():
            if isinstance(value, (tuple, list)):
                self.assertEqual(value[0], "in")
                rows = [r for r in rows if r[field] in value[1]]
            else:
                rows = [r for r in rows if r[field] == value]
        return [r[pluck] for r in rows] if pluck else rows

    def test_disabled_parent_menu_cannot_block_item_change(self):
        self.menu["enabled"] = 0
        self.restaurant["active_menu"] = "Breakfast"
        doc = Doc(name="Eggs", item_group="Drinks", flags=Doc(),
                  get_doc_before_save=lambda: Doc(item_group="Food"))
        self.c.stash_item(doc)
        self.c.check_stashed(doc)
        self.assertEqual(self.c.live_menu_items("East"), [])
        self.assertEqual(self.c.live_menu_items("West"), [])
        self.assertFalse(self.c._serving_branches("Breakfast"))

    def test_enabled_daypart_menu_checks_serving_branch(self):
        self.assertEqual(self.c.live_menu_items("East"), ["Eggs"])
        self.assertEqual(self.c._serving_branches("Breakfast"), {"East"})
        old = Doc(enabled=1, branch="West", items=[])
        doc = Doc(name="Breakfast", enabled=1, branch="West", flags=Doc(),
                  get_doc_before_save=lambda: old, items=[Doc(name="row1", item="Eggs", disabled=0)])
        with self.assertRaisesRegex(ValueError, "MENU-ITEM-NO-STATION.*East"):
            self.c.validate_menu(doc)

    def test_disabled_period_does_not_serve_enabled_menu(self):
        self.period["enabled"] = 0
        self.assertEqual(self.c.live_menu_items("East"), [])
        self.assertEqual(self.c.live_menu_items("West"), ["Eggs"])
        self.assertFalse(self.c._serving_branches("Breakfast"))

    def test_reenabling_daypart_menu_validates_its_remote_branch(self):
        self.menu["enabled"] = 0
        row = Doc(name="row1", item="Eggs", disabled=0)
        old = Doc(enabled=0, branch="West", items=[row])
        doc = Doc(name="Breakfast", enabled=1, branch="West", flags=Doc(),
                  get_doc_before_save=lambda: old, items=[row])
        with self.assertRaisesRegex(ValueError, "MENU-ITEM-NO-STATION.*East"):
            self.c.validate_menu(doc)

    def test_restaurant_validate_uses_pending_menu_selections(self):
        modules = {"frappe.model.document": Doc(Document=object), "ury.ury_pos.dayparts": MagicMock()}
        self.enterContext(patch.dict(sys.modules, modules))
        controller = importlib.import_module("ury.ury.doctype.ury_restaurant.ury_restaurant").URYRestaurant
        for mode in ("Block", "Warn"):
            for selection in ({"active_menu": "Breakfast"},
                              {"room_wise_menu": 1, "menu_for_room": [Doc(menu="Breakfast")]},
                              {"order_type_wise_menu": 1, "order_type_menu": [Doc(menu="Breakfast")]},
                              {"custom_serving_periods": [Doc(menu="Breakfast", enabled=1)]}):
                with self.subTest(mode=mode, selection=selection):
                    self.f.db.get_single_value.return_value = mode
                    self.f.msgprint.reset_mock()
                    old = Doc(branch="East", custom_serving_periods=[Doc(menu="Breakfast", enabled=0)])
                    old.get = lambda key: getattr(old, key, None)
                    doc = Doc(branch="East", dine_in_invoice_series=None, flags=Doc(),
                              get_doc_before_save=lambda: old, **selection)
                    doc.get = lambda key: getattr(doc, key, None)
                    if mode == "Block":
                        with self.assertRaisesRegex(ValueError, "MENU-ITEM-NO-STATION.*East"):
                            controller.validate(doc)
                    else:
                        controller.validate(doc)
                        self.f.msgprint.assert_called_once()
                        self.assertEqual(self.f.msgprint.call_args.kwargs["indicator"], "orange")
