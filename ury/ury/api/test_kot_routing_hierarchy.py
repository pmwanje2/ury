"""Branch station routing through Item Group ancestors, without a Frappe site."""

import importlib.util
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch


class TestKOTRoutingHierarchy(unittest.TestCase):
    def setUp(self):
        self.frappe = MagicMock()
        path = Path(__file__).with_name("ury_kot_routing.py")
        spec = importlib.util.spec_from_file_location("routing_under_test", path)
        self.routing = importlib.util.module_from_spec(spec)
        utils = SimpleNamespace(cint=lambda value: int(value or 0), get_datetime=MagicMock())
        with patch.dict(sys.modules, {"frappe": self.frappe, "frappe.utils": utils}):
            spec.loader.exec_module(self.routing)

        self.group = "Breakfast"
        self.units = {"Kitchen": ["Food"]}
        self.bounds = {"lft": 4, "rgt": 5}
        self.ancestors = ["Food", "Menu"]
        self.overrides = []
        self.enabled = 1
        self.frappe.db.exists.side_effect = lambda dt, name: (
            dt == "URY Production Unit" or name == "URY Routing Override"
        )
        self.frappe.get_meta.return_value.fields = [
            SimpleNamespace(fieldname=f) for f in ("item_group", "target_production_unit", "enabled")
        ]
        self.frappe.db.get_value.side_effect = self.get_value
        self.frappe.get_all.side_effect = self.get_all

    def get_value(self, dt, name, fields, as_dict=False):
        if dt == "Item":
            return self.group
        if dt == "Item Group":
            self.assertEqual((name, fields, as_dict), (self.group, ["lft", "rgt"], True))
            return self.bounds
        self.assertEqual((dt, fields), ("URY Production Unit", "enabled"))
        return self.enabled

    def get_all(self, dt, filters, **kwargs):
        if dt == "URY Routing Override":
            return self.overrides
        if dt == "Item Group":
            conditions = ([(k, *v) for k, v in filters.items()] if isinstance(filters, dict) else filters)
            self.assertIn(["lft", "<", self.bounds["lft"]], [list(c) for c in conditions])
            self.assertIn(["rgt", ">", self.bounds["rgt"]], [list(c) for c in conditions])
            self.assertEqual(kwargs["order_by"], "lft desc")
            if kwargs.get("pluck"):
                return self.ancestors
            return [dict(name=name, lft=i, rgt=12-i) for i, name in
                    zip(range(len(self.ancestors), 0, -1), self.ancestors, strict=True)]
        self.assertEqual(dt, "URY Production Item Groups")
        return [SimpleNamespace(item_group=g) for g in self.units[filters["parent"]]]

    def resolve(self):
        self.frappe.db.get_all.return_value = [SimpleNamespace(name=u) for u in self.units]
        return self.routing.resolve_production_units("SKU", "Company", "Downtown")

    def test_child_group_inherits_parent_station(self):
        self.assertEqual(self.resolve(), ["Kitchen"])

    def test_nearest_ancestor_wins(self):
        self.group = "Cakes"
        self.ancestors = ["Desserts", "Food", "Menu"]
        self.units["Pastry"] = ["Desserts"]
        self.assertEqual(self.resolve(), ["Pastry"])

    def test_unmapped_lineage_fails_closed_with_context(self):
        self.ancestors = ["Menu"]
        with self.assertRaises(self.routing.RoutingError) as caught:
            self.resolve()
        self.assertEqual(caught.exception.reason_code, "ROUTING_NOT_CONFIGURED")
        self.assertEqual(caught.exception.context, {
            "item_code": "SKU", "item_group": "Breakfast", "branch": "Downtown",
        })

    def test_disabled_unit_carries_production_unit_context(self):
        self.group = "Food"
        self.enabled = 0
        with self.assertRaises(self.routing.RoutingError) as caught:
            self.resolve()
        self.assertEqual(caught.exception.reason_code, "PRODUCTION_UNIT_DISABLED")
        self.assertEqual(caught.exception.context, {
            "production_unit": "Kitchen", "item_code": "SKU", "item_group": "Food", "branch": "Downtown",
        })

    def test_exact_group_fans_out_without_loading_ancestors(self):
        self.units.update({"Unit A": ["Breakfast"], "Unit B": ["Breakfast"]})
        self.assertEqual(self.resolve(), ["Unit A", "Unit B"])
        self.assertFalse(any(c.args[0] == "Item Group" for c in self.frappe.db.get_value.call_args_list))

    def test_missing_group_record_fails_closed(self):
        self.bounds = None
        with self.assertRaises(self.routing.RoutingError) as caught:
            self.resolve()
        self.assertEqual(caught.exception.reason_code, "ROUTING_NOT_CONFIGURED")

    def test_parent_group_override_does_not_match(self):
        self.overrides = [{"item_group": "Food", "target_production_unit": "Override station"}]
        self.units["Breakfast station"] = ["Breakfast"]
        self.assertEqual(self.resolve(), ["Breakfast station"])

    def test_malformed_bounds_skip_ancestor_lookup(self):
        for lft, rgt in ((8, 2), (4, 4), (-1, 5), (0, 5), (False, True), (True, 5), (3, 3), ("4", 5), (4, 5.5)):
            with self.subTest(lft=lft, rgt=rgt):
                self.bounds = {"lft": lft, "rgt": rgt}
                self.frappe.get_all.reset_mock()
                with self.assertRaises(self.routing.RoutingError) as caught:
                    self.resolve()
                self.assertEqual(caught.exception.reason_code, "ROUTING_NOT_CONFIGURED")
                self.assertEqual(caught.exception.context, {
                    "item_code": "SKU", "item_group": "Breakfast", "branch": "Downtown",
                })
                self.assertFalse(any(c.args[0] == "Item Group" for c in self.frappe.get_all.call_args_list))

    def test_incomplete_exact_mapping_includes_item_group(self):
        with patch.object(self.routing, "_get_exact_mappings", return_value=[{"name": "CFG-1"}]):
            with self.assertRaises(self.routing.RoutingError) as caught:
                self.resolve()
        self.assertEqual(caught.exception.reason_code, "ROUTING_NOT_CONFIGURED")
        self.assertEqual(caught.exception.context, {
            "item_code": "SKU", "item_group": "Breakfast", "branch": "Downtown",
        })

    def test_bad_ancestor_candidate_cannot_supply_a_station(self):
        self.bounds = {"lft": 2, "rgt": 5}
        for left, right in ((-1, 10), (8, 2), (4, 4), (0, 10), (True, 8)):
            with self.subTest(candidate=(left, right)):
                def read(dt, filters, **kw):
                    if dt == "Item Group":
                        if kw.get("pluck"):
                            return ["Food"]
                        return [dict(name="Food", lft=left, rgt=right)]
                    return self.get_all(dt, filters, **kw)
                self.frappe.get_all.side_effect = read
                with self.assertRaises(self.routing.RoutingError) as caught:
                    self.resolve()
                self.assertEqual(caught.exception.reason_code, "ROUTING_NOT_CONFIGURED")
