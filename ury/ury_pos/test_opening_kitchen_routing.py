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
        self.report = self.frappe.get_doc.return_value
        self.report.disabled = 0

    def result(self):
        return self.api.get_pos_opening_kitchen_routing("Till")

    def test_opening_context_never_starts_scan(self):
        self.api.get_pos_opening_screen_data()
        self.coverage.live_menu_items.assert_not_called()
        self.coverage.routing_status.assert_not_called()

    def test_unavailable_outlet_skips_scan(self):
        self.outlets.assert_outlet_access.side_effect = PermissionError()
        self.assertEqual(self.result(), dict(status="unknown", unrouted_count=0, items=[], report=None))
        self.coverage.live_menu_items.assert_not_called()

    def test_gaps_count_and_five_samples(self):
        self.coverage.routing_status.return_value = [
            dict(item_code=str(i), item_group="Food", routed=False, reason_code="ROUTING_NOT_CONFIGURED")
            for i in range(7)
        ]
        self.assertEqual(self.result(), dict(status="ok", unrouted_count=7, report="Unrouted Menu Items",
                         items=[dict(item_name=f"Dish {i}", item_group="Food", reason_code="ROUTING_NOT_CONFIGURED")
                                for i in range(5)]))
        self.coverage.routing_status.assert_called_once_with("East", self.coverage.live_menu_items.return_value)

    def test_all_routed_and_no_report_access(self):
        self.report.is_permitted.return_value = False
        self.coverage.routing_status.return_value = [dict(item_code="Tea", routed=True)]
        self.assertEqual(self.result(), dict(status="ok", unrouted_count=0, items=[], report=None))

    def test_exception_preserves_opening_screen(self):
        self.coverage.routing_status.side_effect = RuntimeError("routing unavailable")
        self.assertEqual(self.result(), dict(status="unknown", unrouted_count=0, items=[], report=None))
