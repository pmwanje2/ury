"""Kitchen refusal copy at the staff and guest ordering boundaries."""

import html
import sys
from unittest import TestCase
from unittest.mock import patch

from ury.ury.api.test_ury_kot_notes import OrderingCases


class Refusal(Exception):
    reason_code = "ROUTING_NOT_CONFIGURED"


GUEST = "[POS-KOT-NOT-SENT] We couldn't send your order to the kitchen. Please ask a member of staff."


class TestRoutingCopy(OrderingCases, TestCase):
    def setUp(self):
        super().setUp()
        self.routing = sys.modules["ury.ury.api.ury_kot_routing"]
        self.framework.utils = sys.modules["frappe.utils"]
        self.framework.utils.escape_html = html.escape
        self.error = Refusal("Internal rule 42: Branch A / Food / Grill")
        self.error.context = {"item_code": "Fish", "item_group": "Food", "branch": "Branch A"}

    def test_missing_station_and_unknown_reason(self):
        for reason in ("ROUTING_NOT_CONFIGURED", "UNKNOWN"):
            self.error.reason_code = reason
            message = self.routing.routing_staff_message(
                self.error, item_name="<Fish>", item_group="<Food>", branch="<Branch>"
            )
            self.assertEqual(message, "[POS-KOT-NO-STATION] &lt;Fish&gt; was not sent. No kitchen station "
                             "is set up for &lt;Food&gt; at &lt;Branch&gt;, so nothing on this order went "
                             "to the kitchen. Remove &lt;Fish&gt; to send the rest, or ask a manager to "
                             "add &lt;Food&gt; to a kitchen station, then send again.")

    def test_offline_station_and_failover(self):
        for reason in ("PRODUCTION_UNIT_DISABLED", "ROUTING_FAILOVER_CYCLE", "FAILOVER_TARGET_DISABLED"):
            self.error.reason_code = reason
            message = self.routing.routing_staff_message(self.error, item_name="Fish", station="<Grill>")
            self.assertEqual(message, "[POS-KOT-STATION-OFFLINE] Fish was not sent. The &lt;Grill&gt; station "
                             "is off and has no backup station, so nothing on this order went to the kitchen. "
                             "Ask a manager to switch &lt;Grill&gt; on or set a backup station, then send again.")

    def test_conflict(self):
        self.error.reason_code = "ROUTING_AMBIGUOUS"
        self.assertEqual(self.routing.routing_staff_message(self.error, item_name="Fish"),
                         "[POS-KOT-ROUTE-CONFLICT] Fish was not sent. Two routing rules send Fish to "
                         "different stations, so nothing on this order went to the kitchen. Ask a manager "
                         "to fix the routing rules, then send again.")

    def test_department_off_without_context(self):
        del self.error.context
        self.error.reason_code = "DEPARTMENT_DISABLED"
        message = self.routing.routing_staff_message(self.error)
        self.assertIn("[POS-KOT-DEPARTMENT-OFF]", message)
        self.assertNotIn("None", message)

    def test_guest_copy(self):
        self.assertEqual(self.routing.routing_guest_message(), GUEST)

    def test_guest_request_logs_detail_and_throws_public_copy(self):
        with patch.object(self.guest, "kot_execute", side_effect=self.error), self.assertRaises(ValueError) as caught:
            self.add()
        self.framework.log_error.assert_called_once_with(f"Self-order KOT creation failed: {self.error}", "KOT Error")
        self.assertEqual(str(caught.exception), GUEST)

    def test_staff_request_logs_detail_and_identifies_failed_line(self):
        with patch.object(self.order, "kot_execute", side_effect=self.error), self.assertRaises(ValueError) as caught:
            self.order.sync_order(
                items=[{"item": code, "item_name": code, "qty": 1} for code in ("Tea", "Fish")],
                cashier=None, owner=None, mode_of_payment="Cash", customer="Walk-in", no_of_pax=1,
                last_invoice=None, waiter="waiter@example.com", pos_profile="POS A", order_type="Take Away",
            )
        self.framework.log_error.assert_called_once_with(f"KOT Creation Failed: {self.error}", "KOT Error")
        self.assertIn("[POS-KOT-NO-STATION] Fish was not sent.", str(caught.exception))
        self.assertIn("Food at Branch A", str(caught.exception))
        self.assertNotIn(str(self.error), str(caught.exception))
