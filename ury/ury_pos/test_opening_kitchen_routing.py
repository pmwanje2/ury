import importlib
import sys
from unittest.mock import MagicMock, patch

from ury.ury_pos.test_add_check_and_tenders import Loaded


class OpeningRoutingTests(Loaded):
    def setUp(self):
        super().setUp()
        self.coverage = MagicMock()
        self.enterContext(patch.dict(sys.modules, {"ury.ury.api.ury_kot_routing_coverage": self.coverage}))
        self.enterContext(patch.object(self.api, "getPosProfile", return_value={"pos_profile": "Till", "branch": "East"}))
        self.enterContext(patch.object(self.api, "_get_allowed_pos_profiles", return_value=[{"name": "Till"}]))
        self.frappe.db.get_value.side_effect = lambda dt, name, *a, **k: f"Dish {name}" if dt == "Item" else None
        self.outlets = MagicMock(assert_outlet_access=MagicMock())
        self.outlets.assert_outlet_access.return_value = {"branch": "East"}
        self.enterContext(patch.dict(sys.modules, {"ury.ury_pos.outlet_context": self.outlets}))
        self.visibility = MagicMock()
        self.enterContext(patch.dict(sys.modules, {"ury.ury.api.ury_menu_visibility": self.visibility}))
        self.report = self.frappe.get_doc.return_value
        self.report.disabled = 0

    def result(self):
        return self.api.get_pos_opening_kitchen_routing("Till")

    def test_opening_context_never_starts_scan(self):
        self.api.get_pos_opening_screen_data()
        self.visibility.visible_served_menus.assert_not_called()
        self.coverage.routing_status.assert_not_called()

    def test_unavailable_outlet_skips_scan(self):
        self.outlets.assert_outlet_access.side_effect = PermissionError()
        self.assertEqual(self.result(), dict(status="unknown", unrouted_count=0, items=[], report=None))
        self.visibility.visible_served_menus.assert_not_called()

    def test_gaps_count_and_five_samples(self):
        self.coverage.routing_status.return_value = [
            dict(item_code=str(i), item_group="Food", routed=False, reason_code="ROUTING_NOT_CONFIGURED")
            for i in range(7)
        ]
        self.assertEqual(self.result(), dict(status="ok", unrouted_count=7, report="Unrouted Menu Items",
                         items=[dict(item_name=f"Dish {i}", item_group="Food", reason_code="ROUTING_NOT_CONFIGURED")
                                for i in range(5)]))
        self.coverage.routing_status.assert_called_once_with("East", self.frappe.get_all.return_value)

    def test_all_routed_and_no_report_access(self):
        self.report.is_permitted.return_value = False
        self.coverage.routing_status.return_value = [dict(item_code="Tea", routed=True)]
        self.assertEqual(self.result(), dict(status="ok", unrouted_count=0, items=[], report=None))

    def test_exception_preserves_opening_screen(self):
        self.coverage.routing_status.side_effect = RuntimeError("routing unavailable")
        self.assertEqual(self.result(), dict(status="unknown", unrouted_count=0, items=[], report=None))

class ServingMenuVisibilityTests(Loaded):
    def setUp(self):
        super().setUp()
        from ury.ury.api import test_kot_routing_coverage as fixtures

        # Use the setup guard's real serving-period lookup and its in-memory tables.
        store = fixtures.OperationalMenuTests()
        self.addCleanup(store.doCleanups)
        store.setUp()
        self.store = store
        self.visible = True
        self.item_queries = []
        store.tables["URY Menu Item"][0].update(parentfield="items", idx=1)

        def get_all(doctype, **kwargs):
            if doctype == "URY Menu Item":
                self.item_queries.append(kwargs["filters"]["parent"])
            return store.get_all(doctype, **kwargs)

        def get_list(doctype, filters, **kwargs):
            if doctype == "URY Menu" and not self.visible:
                return []
            rows = store.get_all(doctype, filters=filters)
            alternatives = kwargs.get("or_filters") or {}
            if alternatives:
                def matches(row):
                    return any(row[k] in v[1] if isinstance(v, (list, tuple)) else row[k] == v
                               for k, v in alternatives.items())
                rows = [r for r in rows if matches(r)]
            return [r[kwargs["pluck"]] for r in rows] if kwargs.get("pluck") else rows

        store.f.get_all.side_effect = get_all
        store.f.get_list.side_effect = get_list
        store.c.routing_status.side_effect = lambda branch, codes: [
            dict(item_code=i, item_group="Food", routed=branch != "East", tier=None,
                 units=[], reason_code="ROUTING_NOT_CONFIGURED") for i in codes
        ]
        self.enterContext(patch.object(self.api, "frappe", store.f))
        outlet = MagicMock(assert_outlet_access=lambda _: {"branch": "East"})
        self.enterContext(patch.dict(sys.modules, {"ury.ury_pos.outlet_context": outlet}))
        self.report = importlib.import_module("ury.ury.report.unrouted_menu_items.unrouted_menu_items")

    def check_results(self, items):
        summary = self.api.get_pos_opening_kitchen_routing("East Till")
        self.assertEqual(summary["status"], "ok")
        self.assertEqual(summary["unrouted_count"], len(items))
        self.assertEqual([r["item_name"] for r in summary["items"]], items)
        _, rows = self.report.execute({"branch": "East"})
        self.assertEqual([(r["branch"], r["item"]) for r in rows], [("East", i) for i in items])

    def test_enabled_remote_daypart_menu(self):
        self.check_results(["Eggs"])

    def test_disabled_serving_period(self):
        self.store.period["enabled"] = 0
        self.check_results([])

    def test_disabled_parent_menu(self):
        self.store.menu["enabled"] = 0
        self.check_results([])

    def test_private_menu_excluded_before_item_lookup(self):
        self.visible = False
        self.check_results([])
        self.assertFalse(self.item_queries)
