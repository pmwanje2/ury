from contextlib import closing
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch
from zoneinfo import ZoneInfo

import frappe

from ury.ury.api import ury_kot_display as display


class TestStationOutput(TestCase):
    def setUp(self):
        self.api = self.enterContext(patch.object(display, "frappe"))
        self.enterContext(patch.object(display, "_", side_effect=str))
        self.api.PermissionError = frappe.PermissionError
        self.api.ValidationError = frappe.ValidationError
        self.api.throw.side_effect = lambda msg, exc=frappe.ValidationError: self.fail_with(exc, msg)
        self.station = frappe._dict(name="Kitchen", custom_output_queue="Q")
        self.read = self.enterContext(patch.object(display, "_readable_station", return_value=self.station))
        self.api.request.method = "POST"
        self.api.has_permission.return_value = True
        self.api.db.exists.return_value = True
        self.api.utils.get_system_timezone.return_value = "America/New_York"
        self.clock = self.enterContext(patch.object(display, "datetime", create=True))
        self.now = datetime(2026, 12, 6, 10, tzinfo=timezone.utc)
        self.set_clock(self.now)
        self.queue = frappe._dict(status="Active", last_heartbeat_at=self.now, heartbeat_timeout_seconds=60,
                                  device_uri="private")
        self.item = frappe._dict(name="I", queue="Q", reference_doctype="URY KOT", reference_name="K",
                                 status="UNCONFIRMED", attempts=2, failure_code="paper_out",
                                 lease_token_hash="private", failure_detail="private")
        self.api.get_doc.side_effect = lambda dt, name: {
            "Output Queue": self.queue, "Output Queue Item": self.item,
            "URY KOT": frappe._dict(production="Kitchen"),
        }[dt]
        self.api.get_installed_apps.return_value = ["ury", "maximus_core"]
        self.api.get_list.side_effect = self.rows

    @staticmethod
    def fail_with(exc, msg):
        raise exc(msg)

    def rows(self, dt, **kwargs):
        if dt == "URY KOT":
            return ["K"]
        if kwargs.get("group_by"):
            return [frappe._dict(status="UNCONFIRMED", total=2), frappe._dict(status="DEAD_LETTER", total=1)]
        return [self.item, frappe._dict(self.item, name="older", status="PRINTED")]

    def test_summary_and_latest_safe_projection(self):
        result = display.get_station_output_queue_status("Kitchen", kot_names=["K"])
        self.read.assert_called_once_with("Kitchen")
        self.assertEqual(result["queue"], "Q")
        self.assertEqual(result["counts"], dict(queued=0, leased=0, printing=0, failed=0, dead_letter=1, unconfirmed=2))
        self.assertEqual(result["needs_attention"], 3)
        self.assertEqual(result["delivery_by_kot"]["K"], dict(item_name="I", status="UNCONFIRMED",
                         attempt_count=2, failure_code="paper_out", reprint_allowed=True))
        self.assertNotIn("private", str(result))

    def set_clock(self, now_utc):
        self.clock.now.return_value = now_utc
        site_zone = ZoneInfo("America/New_York")
        self.api.utils.now_datetime.return_value = now_utc.astimezone(site_zone).replace(tzinfo=None)

    def test_health(self):
        for status, age, online in [("Active", 10, True), ("Active", 61, False), ("Paused", 5, True)]:
            self.queue.update(status=status, last_heartbeat_at=self.now - timedelta(seconds=age))
            result = display.get_station_output_queue_status("Kitchen")
            self.assertEqual((result["queue_status"], result["agent_online"]), (status, online))

    def assert_heartbeat_online(self, heartbeat, now_utc, expected):
        self.queue.last_heartbeat_at = heartbeat
        self.set_clock(now_utc)
        result = display.get_station_output_queue_status("Kitchen")
        self.assertEqual(result["agent_online"], expected)

    def test_naive_utc_across_spring_forward(self):
        # 01:59:50 EST to 03:00:10 EDT.
        self.assert_heartbeat_online("2026-03-08 06:59:50", datetime(2026, 3, 8, 7, 0, 10, tzinfo=timezone.utc), True)

    def test_naive_utc_across_fall_back(self):
        # First 01:59:50 (EDT) to second 01:00:10 (EST).
        self.assert_heartbeat_online(datetime(2026, 11, 1, 5, 59, 50),
                                     datetime(2026, 11, 1, 6, 0, 10, tzinfo=timezone.utc), True)

    def test_naive_utc_during_second_fall_back_hour(self):
        self.assert_heartbeat_online(datetime(2026, 11, 1, 6, 30),
                                     datetime(2026, 11, 1, 6, 30, 10, tzinfo=timezone.utc), True)

    def test_second_fall_back_hour_mariadb_datetime_round_trip(self):
        db = getattr(frappe.local, "db", None)
        if db is None or db.db_type != "mariadb":
            self.skipTest("Requires an initialized MariaDB site")
        # A connection-local table exercises the actual DATETIME encoder and decoder
        # without requiring maximus_core or modifying the site's queue records.
        written = datetime(2026, 11, 1, 6, 30)
        with closing(db.get_connection()) as connection, closing(connection.cursor()) as cursor:
            cursor.execute("CREATE TEMPORARY TABLE heartbeat_test (last_heartbeat_at DATETIME(6))")
            cursor.execute("INSERT INTO heartbeat_test VALUES (%s)", (written,))
            cursor.execute("SELECT last_heartbeat_at FROM heartbeat_test")
            stored, = cursor.fetchone()
        self.assertEqual(stored, written)
        self.assertIsNone(stored.tzinfo)
        self.assert_heartbeat_online(stored, datetime(2026, 11, 1, 6, 30, 10, tzinfo=timezone.utc), True)

    def test_heartbeat_timeout_boundaries(self):
        for age, expected in ((0, True), (59, True), (-1, False), (60, False), (61, False)):
            with self.subTest(age=age):
                stored = (self.now - timedelta(seconds=age)).replace(tzinfo=None)
                self.assert_heartbeat_online(stored, self.now, expected)

    def test_aware_heartbeat_preserves_its_offset(self):
        value = "2026-11-01T01:30:00-05:00"
        for heartbeat in (value, datetime.fromisoformat(value)):
            with self.subTest(heartbeat=heartbeat):
                self.assert_heartbeat_online(heartbeat, datetime(2026, 11, 1, 6, 30, 10, tzinfo=timezone.utc), True)

    def test_legacy_and_missing_doctypes(self):
        self.station.custom_output_queue = ""
        self.assertIsNone(display.get_station_output_queue_status("Kitchen"))
        self.station.custom_output_queue = "Q"
        for missing in ("Output Queue", "Output Queue Item"):
            self.api.db.exists.side_effect = lambda dt, name: name != missing
            self.assertIsNone(display.get_station_output_queue_status("Kitchen"))
        self.api.get_list.assert_not_called()

    def reprint(self, confirmed=True, token="req"):
        return display.reprint_kot_output_item("Kitchen", "I", token, confirmed)

    def test_reprint_requires_check_token_and_station_ownership(self):
        for confirmed, token in [(False, "req"), ("false", "req"), (True, " ")]:
            with self.assertRaises(frappe.ValidationError):
                self.reprint(confirmed, token)
        self.item.queue = "Elsewhere"
        with self.assertRaises(frappe.PermissionError):
            self.reprint()
        self.item.queue = "Q"
        self.api.get_doc.side_effect = lambda dt, name: self.item if dt == "Output Queue Item" else frappe._dict(production="Other")
        with self.assertRaises(frappe.PermissionError):
            self.reprint()

    def test_idempotency_token_reaches_platform(self):
        api = SimpleNamespace(reprint=Mock(return_value={"item": "child", "lease_token_hash": "private"}))
        with patch.dict("sys.modules", {"maximus_core.output.api": api}):
            for _ in range(2):
                self.assertEqual(self.reprint(), {"item": "child"})
        for invocation in api.reprint.call_args_list:
            self.assertEqual(invocation.kwargs["item"], "I")
            self.assertEqual(invocation.kwargs["request_id"], "req")
            self.assertTrue(invocation.kwargs["reason"])

    def test_missing_platform_reprint(self):
        self.api.get_installed_apps.return_value = ["ury"]
        with self.assertRaises(frappe.ValidationError):
            self.reprint()

    def test_allowed_states_and_untrusted_failure_code(self):
        for state in ("QUEUED", "LEASED", "PRINTING", "CANCELLED", "REDIRECTED",
                      "UNCONFIRMED", "FAILED", "DEAD_LETTER", "PRINTED"):
            self.item.update(status=state, failure_code="Authorization: Bearer private")
            result = display.get_station_output_queue_status("Kitchen", kot_names=["K"])
            item = result["delivery_by_kot"]["K"]
            self.assertEqual(item["reprint_allowed"], state in {"UNCONFIRMED", "FAILED", "DEAD_LETTER", "PRINTED"})
            self.assertNotIn("private", str(result))

    def test_board_reports_denied_queue_status_only_for_configured_stations(self):
        self.api.get_doc.side_effect = None
        self.api.get_doc.return_value = self.station
        config = {"output_queue": "Q"}
        with (
            patch.object(display, "authorized_kitchen_branches", return_value=None),
            patch.object(display, "_require_station_scope"),
            patch.object(display, "_can_read_station", return_value=True),
            patch.object(display, "_extract_station_device_config", return_value=config),
            patch.object(display, "_read_kds_tickets", return_value=[]),
            patch.object(display, "_has_output_tables", return_value=True),
            patch.object(display, "_queue_projection", side_effect=frappe.PermissionError) as project,
        ):
            config["output_queue"] = ""
            board = display.kot_list("Kitchen")
            self.assertNotIn("queue_status_unavailable", board)
            self.assertNotIn("queue_status_reason", board)
            project.assert_not_called()
            config["output_queue"] = "Q"
            board = display.kot_list("Kitchen")
            self.assertEqual(board["KOT"], [])
            self.assertIs(board.get("queue_status_unavailable"), True)
            self.assertEqual(board["queue_status_reason"], "permission_denied")
            self.assertNotIn("queue_status", board)
            self.assertNotIn("delivery_by_kot", board)

    def test_missing_queue_and_permission_denial(self):
        self.api.db.exists.side_effect = lambda dt, name: dt == "DocType"
        self.assertEqual(display.get_station_output_queue_status("Kitchen")["queue_status"], "Missing")
        self.api.db.exists.side_effect = None
        self.api.has_permission.return_value = False
        with self.assertRaises(frappe.PermissionError):
            display.get_station_output_queue_status("Kitchen")
        with self.assertRaises(frappe.PermissionError):
            self.reprint()
