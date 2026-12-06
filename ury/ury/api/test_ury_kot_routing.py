from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from unittest.mock import patch
from uuid import uuid4

import frappe as real_frappe
from frappe.tests.utils import FrappeTestCase

frappe_dict = real_frappe._dict

from ury.ury.api.ury_kot_routing import (
    DEPARTMENT_DISABLED,
    PRODUCTION_UNIT_DISABLED,
    ROUTING_AMBIGUOUS,
    ROUTING_NOT_CONFIGURED,
    RoutingError,
    resolve_production_units,
)

MODULE = "ury.ury.api.ury_kot_routing"


class TestResolveProductionUnits(FrappeTestCase):
    """Static, mock-based tests for the additive V3-51 routing module.

    These do not require a running bench/site — all `frappe.db` / `frappe.get_all`
    / `frappe.get_meta` calls are mocked. Validated by hand-tracing the mocked
    call sequences against `resolve_production_units()`'s logic (no bench
    available in this environment to execute pytest).
    """

    def _no_item_production_config_fields(self, doctype):
        # helper: default doctype-fieldnames stub used by most tests
        if doctype == "URY Item Production Configuration":
            return {"item", "branch", "department", "production_unit", "production_policy", "active"}
        if doctype == "URY Production Department":
            return {"name"}
        if doctype == "URY Production Unit":
            return {"name", "branch", "item_groups"}
        return {"name"}

    @patch(f"{MODULE}._doctype_fieldnames")
    @patch(f"{MODULE}.frappe")
    def test_exact_item_mapping_routes_correctly(self, mock_frappe, mock_fieldnames):
        mock_frappe.db.exists.side_effect = lambda *a, **k: True
        mock_fieldnames.side_effect = self._no_item_production_config_fields
        mock_frappe.get_all.return_value = [
            {"name": "CFG-1", "production_unit": "Grill Unit", "department": None}
        ]

        result = resolve_production_units(
            item_code="ITEM-1", company="URY Co", branch="Main Branch"
        )

        self.assertEqual(result, ["Grill Unit"])

    @patch(f"{MODULE}._doctype_fieldnames")
    @patch(f"{MODULE}.frappe")
    def test_item_group_fallback_mirrors_legacy_and_returns_multiple_units(
        self, mock_frappe, mock_fieldnames
    ):
        # No exact mapping doctype present -> exact-match path returns [].
        def exists_side_effect(*args, **kwargs):
            if args and args[0] == "DocType" and args[1] == "URY Item Production Configuration":
                return False
            return True

        mock_frappe.db.exists.side_effect = exists_side_effect
        mock_fieldnames.side_effect = self._no_item_production_config_fields
        mock_frappe.db.get_value.return_value = "Grills"

        # _legacy_item_group_fallback() looks up Production Units via
        # frappe.db.get_all(...) but Production Item Groups rows via
        # frappe.get_all(...) -- mock each on the attribute the real code
        # actually calls it on.
        def db_get_all_side_effect(doctype, filters=None, fields=None, order_by=None):
            if doctype == "URY Production Unit":
                return [frappe_dict({"name": "Unit A"}), frappe_dict({"name": "Unit B"})]
            return []

        def get_all_side_effect(doctype, filters=None, fields=None, order_by=None):
            if doctype == "URY Production Item Groups":
                if filters.get("parent") == "Unit A":
                    return [frappe_dict({"item_group": "Grills"})]
                if filters.get("parent") == "Unit B":
                    return [frappe_dict({"item_group": "Grills"}), frappe_dict({"item_group": "Drinks"})]
                return []
            return []

        mock_frappe.db.get_all.side_effect = db_get_all_side_effect
        mock_frappe.get_all.side_effect = get_all_side_effect

        result = resolve_production_units(
            item_code="ITEM-1", company="URY Co", branch="Main Branch"
        )

        # Same "one unit per Item Group match" shape as the legacy loop in
        # ury_kot_generate.py's process_items_for_kot(): both units match.
        self.assertEqual(result, ["Unit A", "Unit B"])

    @patch(f"{MODULE}._doctype_fieldnames")
    @patch(f"{MODULE}.frappe")
    def test_missing_mapping_for_controlled_item_fails_closed(self, mock_frappe, mock_fieldnames):
        def exists_side_effect(*args, **kwargs):
            if args and args[0] == "DocType" and args[1] == "URY Item Production Configuration":
                return False
            return True

        mock_frappe.db.exists.side_effect = exists_side_effect
        mock_fieldnames.side_effect = self._no_item_production_config_fields
        mock_frappe.db.get_value.return_value = "Unmapped Group"

        def get_all_side_effect(doctype, filters=None, fields=None, order_by=None):
            if doctype == "URY Production Unit":
                return [{"name": "Unit A"}]
            if doctype == "URY Production Item Groups":
                return []
            return []

        mock_frappe.get_all.side_effect = get_all_side_effect

        with self.assertRaises(RoutingError) as ctx:
            resolve_production_units(item_code="ITEM-1", company="URY Co", branch="Main Branch")

        self.assertEqual(ctx.exception.reason_code, ROUTING_NOT_CONFIGURED)

    @patch(f"{MODULE}._doctype_fieldnames")
    @patch(f"{MODULE}.frappe")
    def test_ambiguous_exact_mappings_fail_closed_no_partial_result(
        self, mock_frappe, mock_fieldnames
    ):
        mock_frappe.db.exists.side_effect = lambda *a, **k: True
        mock_fieldnames.side_effect = self._no_item_production_config_fields
        mock_frappe.get_all.return_value = [
            {"name": "CFG-1", "production_unit": "Unit A", "department": None},
            {"name": "CFG-2", "production_unit": "Unit B", "department": None},
        ]

        with self.assertRaises(RoutingError) as ctx:
            resolve_production_units(item_code="ITEM-1", company="URY Co", branch="Main Branch")

        self.assertEqual(ctx.exception.reason_code, ROUTING_AMBIGUOUS)

    @patch(f"{MODULE}._doctype_fieldnames")
    @patch(f"{MODULE}.frappe")
    def test_disabled_department_blocks_routing(self, mock_frappe, mock_fieldnames):
        mock_frappe.db.exists.side_effect = lambda *a, **k: True

        def fieldnames_side_effect(doctype):
            if doctype == "URY Production Department":
                return {"name", "enabled"}
            return self._no_item_production_config_fields(doctype)

        mock_fieldnames.side_effect = fieldnames_side_effect
        mock_frappe.get_all.return_value = [
            {"name": "CFG-1", "production_unit": "Unit A", "department": "Hot Kitchen"}
        ]
        mock_frappe.db.get_value.return_value = 0  # department.enabled == 0

        with self.assertRaises(RoutingError) as ctx:
            resolve_production_units(item_code="ITEM-1", company="URY Co", branch="Main Branch")

        self.assertEqual(ctx.exception.reason_code, DEPARTMENT_DISABLED)

    @patch(f"{MODULE}._doctype_fieldnames")
    @patch(f"{MODULE}.frappe")
    def test_disabled_production_unit_blocks_routing(self, mock_frappe, mock_fieldnames):
        mock_frappe.db.exists.side_effect = lambda *a, **k: True

        def fieldnames_side_effect(doctype):
            if doctype == "URY Production Unit":
                return {"name", "enabled"}
            return self._no_item_production_config_fields(doctype)

        mock_fieldnames.side_effect = fieldnames_side_effect
        mock_frappe.get_all.return_value = [
            {"name": "CFG-1", "production_unit": "Unit A", "department": None}
        ]
        mock_frappe.db.get_value.return_value = 0  # production_unit.enabled == 0

        with self.assertRaises(RoutingError) as ctx:
            resolve_production_units(item_code="ITEM-1", company="URY Co", branch="Main Branch")

        self.assertEqual(ctx.exception.reason_code, PRODUCTION_UNIT_DISABLED)

    @patch(f"{MODULE}._doctype_fieldnames")
    @patch(f"{MODULE}.frappe")
    def test_direct_retail_item_returns_empty_without_explicit_config(
        self, mock_frappe, mock_fieldnames
    ):
        def exists_side_effect(*args, **kwargs):
            if args and args[0] == "DocType" and args[1] == "URY Item Production Configuration":
                return False
            return True

        mock_frappe.db.exists.side_effect = exists_side_effect
        mock_fieldnames.side_effect = self._no_item_production_config_fields

        result = resolve_production_units(
            item_code="ITEM-1",
            company="URY Co",
            branch="Main Branch",
            production_policy="DIRECT_RETAIL",
        )

        self.assertEqual(result, [])
        # Must never touch the legacy Item Group fallback for an unmapped
        # direct-retail item.
        mock_frappe.get_all.assert_not_called()

    @patch(f"{MODULE}._doctype_fieldnames")
    @patch(f"{MODULE}.frappe")
    def test_direct_retail_item_routes_when_explicitly_configured(
        self, mock_frappe, mock_fieldnames
    ):
        mock_frappe.db.exists.side_effect = lambda *a, **k: True
        mock_fieldnames.side_effect = self._no_item_production_config_fields
        mock_frappe.get_all.return_value = [
            {"name": "CFG-1", "production_unit": "Retail Prep Unit", "department": None}
        ]

        result = resolve_production_units(
            item_code="ITEM-1",
            company="URY Co",
            branch="Main Branch",
            production_policy="DIRECT_RETAIL",
        )

        self.assertEqual(result, ["Retail Prep Unit"])

    @patch(f"{MODULE}._doctype_fieldnames")
    @patch(f"{MODULE}.frappe")
    def test_direct_retail_item_with_explicit_config_and_no_production_unit_returns_empty(
        self, mock_frappe, mock_fieldnames
    ):
        mock_frappe.db.exists.side_effect = lambda *a, **k: True
        mock_fieldnames.side_effect = self._no_item_production_config_fields
        mock_frappe.get_all.return_value = [
            {"name": "UIPC-BTRSCP-URY", "production_unit": "", "department": "Beverages", "production_policy": "DIRECT_RETAIL"}
        ]

        # Case 1: Caller supplies production_policy="DIRECT_RETAIL"
        result = resolve_production_units(
            item_code="BTRSCP",
            company="URY Co",
            branch="URY",
            production_policy="DIRECT_RETAIL",
        )
        self.assertEqual(result, [])

        # Case 2: Caller does not supply production_policy, resolved from row
        result2 = resolve_production_units(
            item_code="BTRSCP",
            company="URY Co",
            branch="URY",
        )
        self.assertEqual(result2, [])

    @patch(f"{MODULE}._doctype_fieldnames")
    @patch(f"{MODULE}.frappe")
    def test_manufactured_item_with_explicit_config_and_no_production_unit_raises(
        self, mock_frappe, mock_fieldnames
    ):
        mock_frappe.db.exists.side_effect = lambda *a, **k: True
        mock_fieldnames.side_effect = self._no_item_production_config_fields
        mock_frappe.get_all.return_value = [
            {"name": "CFG-MTO-1", "production_unit": None, "department": None, "production_policy": "MADE_TO_ORDER"}
        ]

        with self.assertRaises(RoutingError) as ctx:
            resolve_production_units(
                item_code="ITEM-MTO",
                company="URY Co",
                branch="Main Branch",
                production_policy="MADE_TO_ORDER",
            )
        self.assertEqual(ctx.exception.reason_code, ROUTING_NOT_CONFIGURED)

    @patch(f"{MODULE}.frappe")
    def test_missing_branch_or_company_fails_closed(self, mock_frappe):
        with self.assertRaises(RoutingError) as ctx:
            resolve_production_units(item_code="ITEM-1", company=None, branch="Main Branch")
        self.assertEqual(ctx.exception.reason_code, ROUTING_NOT_CONFIGURED)

        with self.assertRaises(RoutingError) as ctx2:
            resolve_production_units(item_code="ITEM-1", company="URY Co", branch=None)
        self.assertEqual(ctx2.exception.reason_code, ROUTING_NOT_CONFIGURED)


class StationRoutingTestCase(FrappeTestCase):
    """Save a station against real menu rows and the same group tree used by KOT."""

    def setUp(self):
        super().setUp()
        real_frappe.db.savepoint("station_group_addition")
        self.addCleanup(real_frappe.db.rollback, save_point="station_group_addition")
        self.company = real_frappe.db.get_value("Company", {}, "name")
        self.branch = "_Test Group Addition"
        self.food, self.breakfast, self.eggs = ("_Test Route Food", "_Test Route Breakfast", "_Test Route Eggs")
        self.kitchen, self.station, self.backup = ("_Test Parent Kitchen", "_Test Closed Kitchen", "_Test Relief Kitchen")
        self.insert("Branch", self.branch, branch=self.branch, company=self.company)
        self.insert("URY Production Department", self.branch, branch=self.branch, company=self.company)
        left = real_frappe.db.sql("select coalesce(max(rgt), 0) + 1 from `tabItem Group`")[0][0]
        self.insert("Item Group", self.food, lft=left, rgt=left + 5)
        self.insert("Item Group", self.breakfast, parent_item_group=self.food, lft=left + 1, rgt=left + 4)
        self.insert("Item Group", self.eggs, parent_item_group=self.breakfast, lft=left + 2, rgt=left + 3)
        self.item = "_Test Breakfast Plate"
        self.insert("Item", self.item, item_code=self.item, item_group=self.eggs)
        self.insert("URY Menu", self.branch, enabled=1, branch=self.branch)
        self.insert("URY Menu Item", self.item, parent=self.branch, parenttype="URY Menu",
                    parentfield="items", item=self.item, disabled=0)
        for name in (self.kitchen, self.station, self.backup):
            self.insert("URY Production Unit", name, production=name, enabled=int(name != self.station),
                        branch=self.branch, department=self.branch)
        self.insert("URY Production Item Groups", self.food, parent=self.kitchen,
                    parenttype="URY Production Unit", parentfield="item_groups", item_group=self.food)

    @staticmethod
    def insert(doctype, name, **fields):
        fields.update(name=name, modified=real_frappe.utils.now())
        real_frappe.db.bulk_insert(doctype, list(fields), [tuple(fields.values())])


class TestDisabledStationGroupAddition(StationRoutingTestCase):
    def add_mapping(self, group, target=None):
        self.assertEqual(resolve_production_units(self.item, self.company, self.branch), [self.kitchen])
        doc = real_frappe.get_doc("URY Production Unit", self.station)
        if target:
            # The failover is already configured before the mapping edit.
            real_frappe.db.set_value(doc.doctype, doc.name, "custom_failover_production_unit", target)
            doc.reload()
        doc.append("item_groups", {"item_group": group})
        doc.save()

    def test_block_more_specific_mapping_without_failover(self):
        real_frappe.db.set_single_value("URY Production Settings", "unrouted_menu_item_guard", "Block")
        with self.assertRaisesRegex(real_frappe.ValidationError, "MENU-ITEM-NO-STATION.*Breakfast Plate"):
            self.add_mapping(self.eggs)

    def test_block_more_specific_mapping_with_disabled_backup(self):
        real_frappe.db.set_single_value("URY Production Settings", "unrouted_menu_item_guard", "Block")
        real_frappe.db.set_value("URY Production Unit", self.backup, "enabled", 0)
        with self.assertRaisesRegex(real_frappe.ValidationError, "MENU-ITEM-NO-STATION.*Breakfast Plate"):
            self.add_mapping(self.eggs, self.backup)

    def test_cyclic_backup_is_rejected_on_station_save(self):
        real_frappe.db.set_value("URY Production Unit", self.backup,
                                 {"enabled": 0, "custom_failover_production_unit": self.station})
        with self.assertRaisesRegex(real_frappe.ValidationError, "ROUTING-FAILOVER-CYCLE"):
            self.add_mapping(self.eggs, self.backup)

    def check_warning(self, target=None):
        real_frappe.db.set_single_value("URY Production Settings", "unrouted_menu_item_guard", "Warn")
        start = len(real_frappe.local.message_log)
        self.add_mapping(self.breakfast, target)
        self.assertTrue(any(message.get("indicator") == "orange" and
                            "MENU-ITEM-NO-STATION" in message.get("message", "")
                            for message in real_frappe.local.message_log[start:]))
        with self.assertRaises(RoutingError) as error:
            resolve_production_units(self.item, self.company, self.branch)
        self.assertEqual(error.exception.reason_code, PRODUCTION_UNIT_DISABLED)

    def test_warn_nearer_mapping_without_failover(self):
        self.check_warning()

    def test_warn_nearer_mapping_with_disabled_backup(self):
        real_frappe.db.set_value("URY Production Unit", self.backup, "enabled", 0)
        self.check_warning(self.backup)

    def check_working_backup(self, mode):
        real_frappe.db.set_single_value("URY Production Settings", "unrouted_menu_item_guard", mode)
        start = len(real_frappe.local.message_log)
        self.add_mapping(self.eggs, self.backup)
        self.assertEqual(resolve_production_units(self.item, self.company, self.branch), [self.backup])
        self.assertFalse(any("MENU-ITEM-NO-STATION" in message.get("message", "")
                             for message in real_frappe.local.message_log[start:]))

    def test_block_allows_working_backup(self):
        self.check_working_backup("Block")

    def test_warn_allows_working_backup_without_warning(self):
        self.check_working_backup("Warn")


class TestStationOverrideAndDeletion(StationRoutingTestCase):
    def route(self, **scope):
        return resolve_production_units(self.item, self.company, self.branch, **scope)

    def override(self, target, **scope):
        self.insert("URY Routing Override", "_Test Scoped Route", active=1, priority=10,
                    branch=self.branch, item=self.item, target_production_unit=target, **scope)
        self.assertEqual(self.route(), [self.kitchen])
        self.assertEqual(self.route(**scope), [target])

    def disable(self, station, backup=None):
        doc = real_frappe.get_doc("URY Production Unit", station)
        doc.enabled = 0
        doc.custom_failover_production_unit = backup
        doc.save()

    def check_guard(self, mode, action, loses_route=True):
        real_frappe.db.set_single_value("URY Production Settings", "unrouted_menu_item_guard", mode)
        start = len(real_frappe.local.message_log)
        if loses_route and mode == "Block":
            with self.assertRaisesRegex(real_frappe.ValidationError, "MENU-ITEM-NO-STATION.*Breakfast Plate"):
                action()
        else:
            action()
            messages = [m for m in real_frappe.local.message_log[start:]
                        if "MENU-ITEM-NO-STATION" in m.get("message", "")]
            if loses_route:
                self.assertTrue(any(m.get("indicator") == "orange" and self.item in m["message"] for m in messages))
            else:
                self.assertEqual(messages, [])

    def test_block_disabling_delivery_override_station(self):
        self.override(self.backup, order_type="Delivery")
        self.check_guard("Block", lambda: self.disable(self.backup))

    def test_warn_disabling_scoped_override_station(self):
        scope = dict(room="Patio", pos_profile="Takeaway", order_type="Delivery")
        self.override(self.backup, **scope)
        self.check_guard("Warn", lambda: self.disable(self.backup))
        self.assertEqual(self.route(), [self.kitchen])
        with self.assertRaises(RoutingError) as error:
            self.route(**scope)
        self.assertEqual(error.exception.reason_code, PRODUCTION_UNIT_DISABLED)

    def check_scoped_backup(self, mode):
        self.override(self.backup, room="Patio")
        self.check_guard(mode, lambda: self.disable(self.backup, self.kitchen), loses_route=False)
        self.assertEqual(self.route(room="Patio"), [self.kitchen])

    def test_block_allows_scoped_failover(self):
        self.check_scoped_backup("Block")

    def test_warn_allows_scoped_failover(self):
        self.check_scoped_backup("Warn")

    def test_block_changing_backup_of_scoped_override(self):
        self.override(self.backup, pos_profile="Takeaway")
        self.disable(self.backup, self.kitchen)
        self.assertEqual(self.route(pos_profile="Takeaway"), [self.kitchen])
        self.check_guard("Block", lambda: self.disable(self.backup, self.station))

    def test_block_deleting_scoped_override_target(self):
        self.override(self.backup, order_type="Delivery")
        self.check_guard("Block", lambda: real_frappe.delete_doc("URY Production Unit", self.backup))
        self.assertEqual(self.route(order_type="Delivery"), [self.backup])

    def test_warn_deleting_scoped_override_target(self):
        self.override(self.backup, order_type="Delivery")
        # A forced delete bypasses Frappe's separate backlink restriction and still invokes on_trash.
        self.check_guard("Warn", lambda: real_frappe.delete_doc("URY Production Unit", self.backup, force=True))
        self.assertEqual(self.route(), [self.kitchen])
        with self.assertRaises(RoutingError) as error:
            self.route(order_type="Delivery")
        self.assertEqual(error.exception.reason_code, ROUTING_NOT_CONFIGURED)

    def test_block_deleting_only_group_station(self):
        self.assertEqual(self.route(), [self.kitchen])
        self.check_guard("Block", lambda: real_frappe.delete_doc("URY Production Unit", self.kitchen))
        self.assertEqual(self.route(), [self.kitchen])

    def test_warn_deleting_only_group_station(self):
        self.assertEqual(self.route(), [self.kitchen])
        self.check_guard("Warn", lambda: real_frappe.delete_doc("URY Production Unit", self.kitchen))
        with self.assertRaises(RoutingError) as error:
            self.route()
        self.assertEqual(error.exception.reason_code, ROUTING_NOT_CONFIGURED)

    def check_delete_with_remaining_mapping(self, mode, group):
        self.insert("URY Production Item Groups", "_Test Second Mapping", parent=self.backup,
                    parenttype="URY Production Unit", parentfield="item_groups", item_group=group)
        self.assertIn(self.backup, self.route())
        self.check_guard(mode, lambda: real_frappe.delete_doc("URY Production Unit", self.backup), loses_route=False)
        self.assertEqual(self.route(), [self.kitchen])

    def test_block_allows_deletion_with_parent_group_fallback(self):
        self.check_delete_with_remaining_mapping("Block", self.eggs)

    def test_warn_allows_deletion_with_other_station_on_same_group(self):
        self.check_delete_with_remaining_mapping("Warn", self.food)

    def retail_config(self):
        self.insert("URY Item Production Configuration", "_Test Retail Policy", active=1, item=self.item,
                    branch=self.branch, production_policy="DIRECT_RETAIL")
        self.assertEqual(self.route(), [])

    def scoped_retail(self):
        self.override(self.backup, order_type="Delivery")
        self.retail_config()
        self.assertEqual(self.route(order_type="Delivery"), [self.backup])

    def test_block_disabling_explicit_retail_override(self):
        self.scoped_retail()
        self.check_guard("Block", lambda: self.disable(self.backup))

    def test_warn_deleting_explicit_retail_override(self):
        self.scoped_retail()
        self.check_guard("Warn", lambda: real_frappe.delete_doc("URY Production Unit", self.backup, force=True))

    def check_reenable(self, mode, retail=False):
        self.insert("URY Routing Override", "_Test Closed Route", active=1, branch=self.branch,
                    target_production_unit=self.station, item=self.item, order_type="Delivery")
        if retail:
            self.retail_config()
        else:
            self.assertEqual(self.route(), [self.kitchen])
        with self.assertRaises(RoutingError) as error:
            self.route(order_type="Delivery")
        self.assertEqual(error.exception.reason_code, PRODUCTION_UNIT_DISABLED)
        real_frappe.db.set_value("URY Menu", self.branch, "enabled", 0)
        menu = real_frappe.get_doc("URY Menu", self.branch)
        menu.enabled = 1
        with patch.object(type(menu), "make_price_list"):
            self.check_guard(mode, menu.save)

    def test_block_reenable_with_broken_delivery(self):
        self.check_reenable("Block")

    def test_warn_reenable_with_broken_retail_delivery(self):
        self.check_reenable("Warn", retail=True)

    def test_unchanged_row_with_broken_delivery_warns_on_price_edit(self):
        self.insert("URY Routing Override", "_Test Closed Route", active=1, branch=self.branch,
                    target_production_unit=self.station, item=self.item, order_type="Delivery")
        menu = real_frappe.get_doc("URY Menu", self.branch)
        menu.items[0].rate = 55
        real_frappe.db.set_single_value("URY Production Settings", "unrouted_menu_item_guard", "Block")
        start = len(real_frappe.local.message_log)
        with patch.object(type(menu), "make_price_list"):
            menu.save()
        self.assertTrue(any(m.get("indicator") == "orange" and "MENU-ITEM-NO-STATION" in m["message"]
                            for m in real_frappe.local.message_log[start:]))

    def check_override_activation(self, mode):
        self.retail_config()
        self.insert("URY Routing Override", "_Test Closed Route", active=0, branch=self.branch,
                    target_production_unit=self.station, item=self.item, order_type="Delivery")
        override = real_frappe.get_doc("URY Routing Override", "_Test Closed Route")
        override.active = 1
        self.check_guard(mode, override.save)

    def test_block_activate_broken_retail_override(self):
        self.check_override_activation("Block")

    def test_warn_activate_broken_retail_override(self):
        self.check_override_activation("Warn")

    def test_scoped_retail_with_working_backup(self):
        self.scoped_retail()
        self.check_guard("Block", lambda: self.disable(self.backup, self.kitchen), loses_route=False)
        self.assertEqual(self.route(), [])
        self.assertEqual(self.route(order_type="Delivery"), [self.kitchen])

    def test_reenable_with_shadowed_group_override(self):
        self.override(self.backup, order_type="Delivery")
        self.insert("URY Routing Override", "_Test Shadowed Rule", active=1, branch=self.branch,
                    target_production_unit=self.station, item_group=self.eggs, order_type="Delivery")
        real_frappe.db.set_value("URY Menu", self.branch, "enabled", 0)
        menu = real_frappe.get_doc("URY Menu", self.branch)
        menu.enabled = 1
        with patch.object(type(menu), "make_price_list"):
            self.check_guard("Block", menu.save, loses_route=False)
        self.assertEqual(self.route(order_type="Delivery"), [self.backup])


class TestStationTransactions(FrappeTestCase):
    def setUp(self):
        super().setUp()
        self.branch = f"_Test Station Transaction {uuid4().hex[:12]}"
        self.company = real_frappe.db.get_value("Company", {}, "name")
        self.group = real_frappe.db.get_value("Item Group", {}, "name")
        self.stations = [self.branch + suffix for suffix in (" A", " B")]
        self.records = []
        self.addCleanup(self.clean_committed_records)
        self.insert("Branch", self.branch, branch=self.branch, company=self.company)
        self.insert("URY Production Department", self.branch, branch=self.branch, company=self.company)
        self.insert("Item", self.branch, item_code=self.branch, item_group=self.group)
        self.insert("URY Menu", self.branch, branch=self.branch, enabled=1)
        self.insert("URY Menu Item", self.branch, parent=self.branch, parenttype="URY Menu",
                    parentfield="items", item=self.branch, disabled=0)
        for name in self.stations:
            self.insert("URY Production Unit", name, production=name, enabled=1, branch=self.branch,
                        department=self.branch)
            self.insert("URY Production Item Groups", name, parent=name, parenttype="URY Production Unit",
                        parentfield="item_groups", item_group=self.group)
        real_frappe.db.commit()

    def insert(self, doctype, name, **fields):
        StationRoutingTestCase.insert(doctype, name, **fields)
        self.records.append((doctype, name))

    def clean_committed_records(self):
        with self.primary_connection():
            real_frappe.db.rollback()
            for doctype, name in reversed(self.records):
                real_frappe.db.delete(doctype, {"name": name})
            real_frappe.db.commit()

    def create_destination(self):
        self.destination = self.branch + " West"
        self.insert("Branch", self.destination, branch=self.destination, company=self.company)
        self.insert("URY Production Department", self.destination, branch=self.destination, company=self.company)
        real_frappe.db.commit()

    def mutate(self, index, operation):
        name = self.stations[index]
        if operation == "delete":
            real_frappe.delete_doc("URY Production Unit", name, delete_permanently=True)
        else:
            doc = real_frappe.get_doc("URY Production Unit", name)
            if operation == "disable":
                doc.enabled = 0
            elif operation == "move":
                doc.branch = self.destination
                doc.department = self.destination
            elif operation == "link":
                doc.custom_failover_production_unit = self.stations[1 - index]
            else:
                doc.set("item_groups", [])
            doc.save(ignore_version=True)

    def initial_routes(self, operation):
        if operation != "disable":
            return self.stations
        # Either disabled station is harmless on its own. Disabling both loses the one-way route.
        primary, backup = self.stations
        real_frappe.db.delete("URY Production Item Groups", {"parent": backup, "parenttype": "URY Production Unit"})
        real_frappe.db.set_value("URY Production Unit", primary, "custom_failover_production_unit", backup)
        real_frappe.db.commit()
        return [primary]

    def check_overlap(self, operation):
        initial = self.initial_routes(operation)
        # B establishes its consistent read before A changes the first station and commits.
        with self.primary_connection(), self.secondary_connection():
            real_frappe.db.sql("SET SESSION TRANSACTION ISOLATION LEVEL REPEATABLE READ")
            real_frappe.db.rollback()
            self.assertCountEqual(resolve_production_units(self.branch, self.company, self.branch), initial)
            with self.primary_connection():
                self.mutate(0, operation)
                real_frappe.db.commit()
            real_frappe.db.set_single_value("URY Production Settings", "unrouted_menu_item_guard", "Block")
            with self.assertRaisesRegex(real_frappe.ValidationError, "MENU-ITEM-NO-STATION|ROUTING-FAILOVER-CYCLE"):
                self.mutate(1, operation)
            real_frappe.db.rollback()
            self.assertEqual(resolve_production_units(self.branch, self.company, self.branch), [self.stations[1]])

    def test_overlapping_deletes(self):
        self.check_overlap("delete")

    def test_overlapping_disables(self):
        self.check_overlap("disable")

    def test_overlapping_unmappings(self):
        self.check_overlap("unmap")

    def check_simultaneous(self, operation, mode):
        from ury.ury.api import ury_kot_routing_coverage as coverage

        initial = self.initial_routes(operation)
        if operation == "link_move":
            self.create_destination()
        site = real_frappe.local.site
        sites_path = str(Path(real_frappe.local.sites_path).resolve())
        barrier = Barrier(2, timeout=15)
        hook = "check_station_deletion" if operation == "delete" else "stash_station"
        guard = getattr(coverage, hook)

        def meet_at_guard(doc):
            # Frappe has locked each worker's own document before entering this hook.
            barrier.wait()
            return guard(doc)

        def worker(index):
            real_frappe.init(site, sites_path=sites_path)
            try:
                real_frappe.connect()
                real_frappe.db.sql("SET SESSION TRANSACTION ISOLATION LEVEL REPEATABLE READ")
                real_frappe.db.rollback()
                self.assertCountEqual(resolve_production_units(self.branch, self.company, self.branch), initial)
                try:
                    action = ("link", "move")[index] if operation == "link_move" else operation
                    self.mutate(index, action)
                except real_frappe.ValidationError as exc:
                    real_frappe.db.rollback()
                    code = {"link": "ROUTING-FAILOVER-CYCLE", "link_move": "ROUTING-FAILOVER-BRANCH-MISMATCH"}.get(
                        operation, "MENU-ITEM-NO-STATION"
                    )
                    self.assertIn(code, str(exc))
                    return "blocked"
                real_frappe.db.commit()
                warnings = [m for m in real_frappe.local.message_log if m.get("indicator") == "orange"
                            and "MENU-ITEM-NO-STATION" in m.get("message", "")]
                return "warned" if warnings else "committed"
            finally:
                real_frappe.destroy()

        db_class = type(real_frappe.local.db)
        connect = db_class.get_connection
        connection_ids = []

        def track_connection(db):
            conn = connect(db)
            connection_ids.append(conn.thread_id())
            return conn

        with (patch.object(db_class, "get_connection", track_connection), patch.object(coverage, hook, meet_at_guard), patch.object(coverage, "guard_mode", return_value=mode),
              ThreadPoolExecutor(max_workers=2) as pool):
            results = list(pool.map(worker, (0, 1)))
        open_ids = {row["Id"] for row in real_frappe.db.sql("SHOW PROCESSLIST", as_dict=True)}
        self.assertGreaterEqual(len(connection_ids), 2)
        self.assertFalse(open_ids.intersection(connection_ids), "worker or coverage reader still connected")
        real_frappe.db.rollback()
        if operation == "link_move":
            self.assertCountEqual(results, ["committed", "blocked"])
            primary, backup = self.stations
            target = real_frappe.db.get_value("URY Production Unit", primary, "custom_failover_production_unit")
            owner = real_frappe.db.get_value("URY Production Unit", backup, "branch")
            self.assertEqual((target or None, owner), (backup, self.branch) if results[0] == "committed"
                             else (None, self.destination))
            return
        if operation == "link":
            links = {name: real_frappe.db.get_value("URY Production Unit", name, "custom_failover_production_unit")
                     for name in self.stations}
            self.assertCountEqual(results, ["committed", "blocked"], f"Persisted failover links: {links}")
            winner = results.index("committed")
            self.assertEqual(links[self.stations[winner]], self.stations[1 - winner])
            self.assertFalse(links[self.stations[1 - winner]])
            return
        self.assertCountEqual(results, ["committed", "blocked" if mode == "Block" else "warned"])
        if mode == "Block":
            winner = results.index("committed")
            self.assertEqual(resolve_production_units(self.branch, self.company, self.branch), [self.stations[1 - winner]])

    def test_simultaneous_deletes_block(self):
        self.check_simultaneous("delete", "Block")

    def test_simultaneous_disables_block(self):
        self.check_simultaneous("disable", "Block")

    def test_simultaneous_unmappings_block(self):
        self.check_simultaneous("unmap", "Block")

    def test_simultaneous_deletes_warn(self):
        self.check_simultaneous("delete", "Warn")

    def test_simultaneous_disables_warn(self):
        self.check_simultaneous("disable", "Warn")

    def test_simultaneous_unmappings_warn(self):
        self.check_simultaneous("unmap", "Warn")

    def test_prior_uncommitted_deletion_is_visible(self):
        self.mutate(0, "delete")
        with self.assertRaisesRegex(real_frappe.ValidationError, "MENU-ITEM-NO-STATION"):
            self.mutate(1, "delete")

    def test_prior_uncommitted_unmapping_is_visible(self):
        self.mutate(0, "unmap")
        with self.assertRaisesRegex(real_frappe.ValidationError, "MENU-ITEM-NO-STATION"):
            self.mutate(1, "delete")

    def test_prior_uncommitted_insert_can_cover_both_deletes(self):
        doc = real_frappe.new_doc("URY Production Unit")
        doc.update(dict(production=self.branch + " C", enabled=1, branch=self.branch, department=self.branch))
        doc.append("item_groups", {"item_group": self.group})
        doc.insert()
        self.mutate(0, "delete")
        self.mutate(1, "delete")
        self.assertEqual(resolve_production_units(self.branch, self.company, self.branch), [doc.name])

    def test_rolled_back_unmapping_does_not_hide_station(self):
        real_frappe.db.savepoint("before_station_edit")
        self.mutate(0, "unmap")
        real_frappe.db.rollback(save_point="before_station_edit")
        self.mutate(1, "delete")
        self.assertEqual(resolve_production_units(self.branch, self.company, self.branch), [self.stations[0]])

    def test_prior_uncommitted_reenable_restores_coverage(self):
        real_frappe.db.set_value("URY Production Unit", self.stations[0], "enabled", 0)
        real_frappe.db.commit()
        first = real_frappe.get_doc("URY Production Unit", self.stations[0])
        first.enabled = 1
        first.save(ignore_version=True)
        self.mutate(1, "delete")
        self.assertEqual(resolve_production_units(self.branch, self.company, self.branch), [self.stations[0]])

    def test_simultaneous_reciprocal_links_block(self):
        self.check_simultaneous("link", "Block")

    def test_simultaneous_reciprocal_links_warn(self):
        self.check_simultaneous("link", "Warn")

    def test_reciprocal_link_sees_uncommitted_peer_edit(self):
        self.mutate(0, "link")
        with self.assertRaisesRegex(real_frappe.ValidationError, "ROUTING-FAILOVER-CYCLE"):
            self.mutate(1, "link")

    def check_referenced_backup_move(self, mode):
        self.create_destination()
        self.mutate(0, "link")
        real_frappe.db.commit()
        real_frappe.db.set_single_value("URY Production Settings", "unrouted_menu_item_guard", mode)
        with self.assertRaisesRegex(real_frappe.ValidationError, "ROUTING-FAILOVER-BRANCH-MISMATCH"):
            self.mutate(1, "move")
        self.assertEqual(real_frappe.db.get_value("URY Production Unit", self.stations[1], "branch"), self.branch)

    def test_move_referenced_backup_block(self):
        self.check_referenced_backup_move("Block")

    def test_move_referenced_backup_warn(self):
        self.check_referenced_backup_move("Warn")

    def test_link_after_committed_move_reports_current_owner(self):
        self.create_destination()
        with self.primary_connection(), self.secondary_connection():
            real_frappe.db.sql("SET SESSION TRANSACTION ISOLATION LEVEL REPEATABLE READ")
            real_frappe.db.rollback()
            self.assertEqual(real_frappe.db.get_value("URY Production Unit", self.stations[1], "branch"), self.branch)
            with self.primary_connection():
                self.mutate(1, "move")
                real_frappe.db.commit()
            with self.assertRaisesRegex(real_frappe.ValidationError, "ROUTING-FAILOVER-BRANCH-MISMATCH"):
                self.mutate(0, "link")

    def test_simultaneous_link_and_move_block(self):
        self.check_simultaneous("link_move", "Block")

    def test_simultaneous_link_and_move_warn(self):
        self.check_simultaneous("link_move", "Warn")

    def test_move_sees_uncommitted_incoming_link(self):
        self.create_destination()
        self.mutate(0, "link")
        with self.assertRaisesRegex(real_frappe.ValidationError, "ROUTING-FAILOVER-BRANCH-MISMATCH"):
            self.mutate(1, "move")

    def test_move_after_uncommitted_unlink(self):
        self.create_destination()
        self.mutate(0, "link")
        real_frappe.db.commit()
        primary = real_frappe.get_doc("URY Production Unit", self.stations[0])
        primary.custom_failover_production_unit = None
        primary.save(ignore_version=True)
        self.mutate(1, "move")
        self.assertEqual(real_frappe.db.get_value("URY Production Unit", self.stations[1], "branch"), self.destination)

    def test_link_after_uncommitted_move_reports_pending_owner(self):
        self.create_destination()
        self.mutate(1, "move")
        with self.assertRaisesRegex(real_frappe.ValidationError, "ROUTING-FAILOVER-BRANCH-MISMATCH"):
            self.mutate(0, "link")

    def test_deleted_target_in_stale_snapshot_reports_missing(self):
        with self.primary_connection(), self.secondary_connection():
            real_frappe.db.sql("SET SESSION TRANSACTION ISOLATION LEVEL REPEATABLE READ")
            real_frappe.db.rollback()
            self.assertEqual(real_frappe.db.get_value("URY Production Unit", self.stations[1], "branch"), self.branch)
            with self.primary_connection():
                self.mutate(1, "delete")
                real_frappe.db.commit()
            with self.assertRaisesRegex(real_frappe.ValidationError, "ROUTING-NOT-CONFIGURED"):
                self.mutate(0, "link")
