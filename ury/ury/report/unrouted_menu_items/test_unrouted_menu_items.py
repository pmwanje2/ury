import importlib
import sys
import unittest
from unittest.mock import MagicMock, patch


class MenuReportTests(unittest.TestCase):
    def setUp(self):
        self.frappe = MagicMock()
        self.coverage = MagicMock()
        self.availability = MagicMock()
        self.enterContext(patch.dict(sys.modules, {
            "ury.ury.api.ury_availability": self.availability,
            "frappe": self.frappe,
            "ury.ury.api.ury_kot_routing_coverage": self.coverage,
        }))
        self.report = importlib.import_module("ury.ury.report.unrouted_menu_items.unrouted_menu_items")
        self.owner = "East"
        self.availability.branch_operational_menus.return_value = set()

        def visible(doctype, filters, **kwargs):
            if doctype == "Branch":
                return ["East"] if filters.get("name", "East") == "East" else []
            self.assertEqual(doctype, "URY Menu")
            if filters.get("branch", self.owner) != self.owner:
                return []
            alternatives = kwargs["or_filters"]
            return ["Brunch"] if (alternatives["branch"] == self.owner
                                  or "Brunch" in alternatives.get("name", ["in", []])[1]) else []

        self.frappe.get_list.side_effect = visible
        self.frappe.get_all.return_value = [
            {"idx": idx, "parent": "Brunch", "item": code, "item_name": code}
            for idx, code in enumerate(["Eggs", "Tea"], 1)
        ]
        self.coverage.routing_status.return_value = [
            dict(item_code="Eggs", item_group="Breakfast", routed=True, tier="item_group",
                 matched_group="Food", units=["Stove"], reason_code=None),
            dict(item_code="Tea", item_group="Drinks", routed=False, tier=None,
                 matched_group=None, units=[], reason_code="ROUTING_NOT_CONFIGURED"),
        ]

    def test_gap_in_selected_menu_has_action(self):
        _, rows = self.report.execute({"branch": "East", "menu": "Brunch"})
        self.assertEqual([row["item"] for row in rows], ["Tea"])
        self.assertRegex(rows[0]["fix"], "(?i)(map|assign).*production unit")
        query = self.frappe.get_list.call_args
        self.assertEqual(query.args, ("URY Menu",))
        self.assertEqual(query.kwargs["filters"]["name"], "Brunch")

    def test_shared_menu_routes_in_visible_serving_branch(self):
        self.owner = "West"
        self.availability.branch_operational_menus.return_value = {"Brunch", "Private"}
        _, rows = self.report.execute({"branch": "East"})
        self.assertEqual([(r["branch"], r["menu"], r["item"]) for r in rows], [("East", "Brunch", "Tea")])
        self.coverage.routing_status.assert_called_once_with("East", ["Eggs", "Tea"])

    def test_invisible_branch_is_excluded(self):
        _, rows = self.report.execute({"branch": "Hidden"})
        self.assertEqual(rows, [])
        self.coverage.routing_status.assert_not_called()

    def test_show_routed_includes_inherited_group(self):
        _, rows = self.report.execute({"show_routed": 1})
        self.assertEqual(rows[0]["routed_by"], "Item Group Breakfast, inherited from Food")
        self.assertEqual(rows[0]["stations"], "Stove")
