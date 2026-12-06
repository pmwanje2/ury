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
                             "is set up for &lt;Food&gt; at &lt;Branch&gt;, so nothing in this send went "
                             "to the kitchen. Remove &lt;Fish&gt; to send the rest, or ask a manager to "
                             "add &lt;Food&gt; to a kitchen station, then send again.")

    def test_offline_station_without_backup(self):
        self.error.reason_code = "PRODUCTION_UNIT_DISABLED"
        message = self.routing.routing_staff_message(self.error, item_name="Fish", station="<Grill>")
        self.assertEqual(message, "[POS-KOT-STATION-OFFLINE] Fish was not sent. The &lt;Grill&gt; station "
                         "is off and has no backup station, so nothing in this send went to the kitchen. "
                         "Ask a manager to switch &lt;Grill&gt; on or set a backup station, then send again.")

    def test_configured_backup_cannot_be_used(self):
        for reason in ("ROUTING_FAILOVER_CYCLE", "FAILOVER_TARGET_DISABLED"):
            with self.subTest(reason=reason):
                self.error.reason_code = reason
                message = self.routing.routing_staff_message(self.error, item_name="Fish", station="<Grill>")
                self.assertIn("[POS-KOT-STATION-OFFLINE]", message)
                self.assertIn("its backup route could not be used", message)
                self.assertIn("switch &lt;Grill&gt; on or fix its backup station setup", message)

    def test_disabled_backup_at_end_of_chain(self):
        self.framework.db.exists.side_effect = None
        self.framework.db.exists.return_value = True
        states = [{"enabled": 0, "custom_backup_production_unit": "Bakery"}, {"enabled": 0}]
        with patch.object(self.routing, "_doctype_fieldnames", return_value=set()), patch.object(
            self.routing, "_get_unit_failover_state", side_effect=states
        ), self.assertRaises(self.routing.RoutingError) as caught:
            self.routing._resolve_unit_with_failover("Grill")
        message = self.routing.routing_staff_message(caught.exception)
        self.assertIn("Grill station is off and its backup route could not be used", message)

    def test_conflict(self):
        self.error.reason_code = "ROUTING_AMBIGUOUS"
        self.assertEqual(self.routing.routing_staff_message(self.error, item_name="Fish"),
                         "[POS-KOT-ROUTE-CONFLICT] Fish was not sent. Multiple routing rules match Fish, so nothing in this send went to the kitchen. Ask a manager "
                         "to fix the routing rules, then send again.")

    def test_department_off_without_context(self):
        del self.error.context
        self.error.reason_code = "DEPARTMENT_DISABLED"
        message = self.routing.routing_staff_message(self.error)
        self.assertIn("[POS-KOT-DEPARTMENT-OFF]", message)
        self.assertIn("nothing in this send went to the kitchen", message)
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

    def test_zero_stations_staff_send(self):
        self.framework.db.get_all.return_value = []
        with self.assertRaises(ValueError) as caught:
            self.order.sync_order(
                items=[{"item": "Fish", "item_name": "Fish", "qty": 1}],
                cashier=None, owner=None, mode_of_payment="Cash", customer="Walk-in", no_of_pax=1,
                last_invoice=None, waiter="waiter@example.com", pos_profile="POS A", order_type="Take Away",
            )
        self.assertEqual(str(caught.exception), "[POS-KOT-NO-STATION] No kitchen stations are set up for "
                         "Branch A, so nothing in this send went to the kitchen. Ask a manager to set up "
                         "kitchen stations for Branch A, then send again.")

    def test_zero_stations_escapes_branch(self):
        self.error.context.update(no_branch_stations=True, branch="<Central>")
        message = self.routing.routing_staff_message(self.error)
        self.assertEqual(message.count("&lt;Central&gt;"), 2)
        self.assertNotIn("<Central>", message)

    def test_zero_stations_guest_server_messages(self):
        messages = self.framework.local.message_log = []

        def throw(message, exc=ValueError):
            messages.append({"message": message})
            raise exc(message)

        def no_stations(*args, **kwargs):
            messages.append({"message": "Looking for kitchen stations for POS A"})
            return []

        self.invoice.save.side_effect = lambda **kwargs: messages.append(
            {"message": "POS Profile POS A / Branch A / Grill station"}
        )
        self.framework.throw.side_effect = throw
        self.framework.db.get_all.side_effect = no_stations
        with self.assertRaises(ValueError):
            self.add()
        self.assertEqual(messages, [{"message": GUEST}])
        self.assertIn("POS A", self.framework.log_error.call_args.args[0])
