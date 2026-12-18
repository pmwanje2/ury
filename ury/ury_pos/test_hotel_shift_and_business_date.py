"""RED->GREEN tests for URY Hotel Night Audit business-date unification and
configurable shift modes / durations (Single Shift per Business Day vs Multi-Shift)."""

from __future__ import annotations

import json
import sys
import types
import unittest
from datetime import datetime, time, timedelta
from unittest.mock import Mock, patch


def _install_frappe_stub():
	if "frappe" in sys.modules:
		return None

	class _Dict(dict):
		def __getattr__(self, key):
			try:
				return self[key]
			except KeyError as exc:
				raise AttributeError(key) from exc

		def __setattr__(self, key, value):
			self[key] = value

	class _ValidationError(Exception):
		pass

	class _PermissionError(Exception):
		pass

	frappe_mod = types.ModuleType("frappe")
	frappe_mod.__path__ = []
	frappe_mod._dict = _Dict
	frappe_mod._ = lambda text, *a, **kw: text
	frappe_mod.ValidationError = _ValidationError
	frappe_mod.PermissionError = _PermissionError

	def _throw(msg, exc=None, title=None):
		raise (exc or _ValidationError)(msg)

	frappe_mod.throw = _throw
	frappe_mod.whitelist = lambda *a, **kw: (lambda fn: fn) if not a or not callable(a[0]) else a[0]
	frappe_mod.local = types.SimpleNamespace(db=None, response={}, lang="en")
	frappe_mod.session = types.SimpleNamespace(user="cashier@example.com", sid="sid-1")
	frappe_mod.flags = types.SimpleNamespace()
	frappe_mod.conf = {}
	frappe_mod.db = types.SimpleNamespace(
		exists=lambda *a, **kw: False,
		get_value=lambda *a, **kw: None,
		get_single_value=lambda *a, **kw: None,
		set_value=lambda *a, **kw: None,
		count=lambda *a, **kw: 0,
		sql=lambda *a, **kw: [],
	)
	frappe_mod.get_meta = lambda *a, **kw: types.SimpleNamespace(has_field=lambda *_: True)
	frappe_mod.get_cached_value = lambda *a, **kw: None
	frappe_mod.get_all = lambda *a, **kw: []
	frappe_mod.get_doc = lambda *a, **kw: _Dict()
	frappe_mod.get_roles = lambda *a, **kw: ["URY Cashier"]
	frappe_mod.has_permission = lambda *a, **kw: True
	frappe_mod.publish_realtime = lambda *a, **kw: None
	frappe_mod.log_error = lambda *a, **kw: None
	frappe_mod.cache = lambda: types.SimpleNamespace(
		get_value=lambda *a, **kw: None,
		set_value=lambda *a, **kw: None,
		delete_value=lambda *a, **kw: None,
	)

	utils_mod = types.ModuleType("frappe.utils")
	utils_mod.flt = lambda v, p=None: round(float(v or 0), p) if p is not None else float(v or 0)
	utils_mod.cint = lambda v: int(float(v or 0))
	utils_mod.cstr = lambda v: "" if v is None else str(v)

	def _get_datetime(v=None):
		if isinstance(v, datetime):
			return v
		if not v:
			return datetime(2026, 12, 18, 12, 0, 0)
		return datetime.fromisoformat(str(v))

	def _get_time(v):
		if isinstance(v, time):
			return v
		if isinstance(v, timedelta):
			secs = int(v.total_seconds()) % 86400
			return time(secs // 3600, (secs % 3600) // 60, secs % 60)
		parts = [int(p) for p in str(v).split(":")]
		while len(parts) < 3:
			parts.append(0)
		return time(parts[0], parts[1], parts[2])

	utils_mod.get_datetime = _get_datetime
	utils_mod.get_time = _get_time
	utils_mod.getdate = lambda v=None: _get_datetime(v).date()
	utils_mod.now_datetime = lambda: datetime(2026, 12, 18, 12, 0, 0)
	utils_mod.nowdate = lambda: "2026-12-18"
	utils_mod.add_to_date = lambda dt, **kw: _get_datetime(dt) + timedelta(days=kw.get("days", 0))
	utils_mod.get_system_timezone = lambda: "Africa/Kampala"
	utils_mod.nestedset = types.SimpleNamespace(get_descendants_of=lambda *a, **kw: [])
	utils_mod.validate_phone_number = lambda *a, **kw: True
	utils_mod.time_diff_in_seconds = lambda a, b: 0.0
	utils_mod.today = lambda: "2026-12-18"
	utils_mod.now = lambda: "2026-12-18 12:00:00"
	utils_mod.escape_html = lambda s: str(s)
	frappe_mod.parse_json = lambda s: json.loads(s) if isinstance(s, str) else s
	frappe_mod.as_json = lambda o, **kw: json.dumps(o, default=str)
	frappe_mod.logger = lambda *a, **kw: types.SimpleNamespace(
		info=lambda *x, **k: None, warning=lambda *x, **k: None, error=lambda *x, **k: None
	)

	frappe_mod.utils = utils_mod
	sys.modules["frappe"] = frappe_mod
	sys.modules["frappe.utils"] = utils_mod
	return ("frappe", "frappe.utils")


_PRE_EXISTING_URY = {k for k in sys.modules if k == "ury" or k.startswith("ury.")}
_INSTALLED = _install_frappe_stub()

import frappe  # noqa: E402
from ury.ury_pos import business_date as bd  # noqa: E402
from ury.ury_pos import outlet_context as oc  # noqa: E402


def tearDownModule():
	if _INSTALLED:
		for key in _INSTALLED:
			sys.modules.pop(key, None)
		ury_pkg = sys.modules.get("ury")
		for key in list(sys.modules):
			if key.startswith("ury.") and key not in _PRE_EXISTING_URY:
				sys.modules.pop(key, None)
				sub = key.split(".", 2)[1]
				if ury_pkg is not None and hasattr(ury_pkg, sub):
					delattr(ury_pkg, sub)


class TestConfigurableShiftModesAndHotelBusinessDate(unittest.TestCase):
	def test_profile_shift_policy_defaults_and_custom_overrides(self):
		self.assertTrue(hasattr(bd, "profile_shift_policy"))

		# When custom fields are absent on POS Profile, preserve exact 24h / 60m Multi-Shift defaults
		with patch.object(frappe, "get_meta", return_value=Mock(has_field=lambda f: False)):
			policy = bd.profile_shift_policy("Tankhill Grill Room POS")
		self.assertEqual(policy["shift_mode"], "Multi-Shift (Timed)")
		self.assertEqual(policy["max_shift_hours"], 24)
		self.assertEqual(policy["warning_minutes"], 60)

		# When Single Shift per Business Day + 0 max hours + 0 warning minutes are configured
		values = {
			"custom_shift_mode": "Single Shift per Business Day",
			"custom_max_shift_hours": 0,
			"custom_shift_expiry_warning_minutes": 0,
			"custom_business_date_source": "Hotel Night Audit",
		}
		with (
			patch.object(frappe, "get_meta", return_value=Mock(has_field=lambda f: True)),
			patch.object(frappe, "get_cached_value", side_effect=lambda dt, name, field: values.get(field)),
		):
			policy = bd.profile_shift_policy("Tankhill Grill Room POS")
		self.assertEqual(policy["shift_mode"], "Single Shift per Business Day")
		self.assertEqual(policy["max_shift_hours"], 0)
		self.assertEqual(policy["warning_minutes"], 0)
		self.assertEqual(policy["business_date_source"], "Hotel Night Audit")

	def test_shift_window_untimed_single_shift_waits_for_night_audit(self):
		start = datetime(2026, 12, 18, 6, 0, 0)
		# Hotel shift in Single Shift per Business Day with max_shift_hours=0 has no 24h deadline
		win = bd.shift_window(
			start, "2026-12-18", time(4), "2026-12-18", False,
			max_shift_hours=0, shift_mode="Single Shift per Business Day",
		)
		self.assertIsNone(win["closed"])
		self.assertIsNone(win["deadline"])
		self.assertIsNone(win["reason"])

		# Once Hotel Night Audit rolls business_date forward, the shift still closes cleanly!
		closed_win = bd.shift_window(
			start, "2026-12-18", time(4), "2026-12-19", False,
			max_shift_hours=0, shift_mode="Single Shift per Business Day",
		)
		self.assertEqual(closed_win["closed"], "night_audit")
		self.assertIsNone(closed_win["deadline"])
		self.assertEqual(closed_win["reason"], "night_audit")

		# Multi-Shift with custom 12h cap sets deadline to start + 12h + 1us
		timed_win = bd.shift_window(
			start, "2026-12-18", time(4), "2026-12-18", False,
			max_shift_hours=12, shift_mode="Multi-Shift (Timed)",
		)
		self.assertIsNone(timed_win["closed"])
		self.assertEqual(timed_win["deadline"], start + timedelta(hours=12, microseconds=1))
		self.assertEqual(timed_win["reason"], "max_duration")

	def test_outlet_context_shift_state_honors_single_shift_and_custom_warning_window(self):
		opening = frappe._dict(
			name="POS-OPE-1",
			pos_profile="Tankhill Grill Room POS",
			user="cashier@example.com",
			period_start_date=datetime(2026, 12, 17, 7, 0, 0),
			custom_business_date="2026-12-18",
		)
		single_policy = {
			"shift_mode": "Single Shift per Business Day",
			"max_shift_hours": 0,
			"warning_minutes": 0,
			"business_date_source": "Hotel Night Audit",
		}
		# 30 hours after start, still same hotel business_date -> stays current (NOT expired!)
		with (
			patch.object(frappe.utils, "now_datetime", return_value=datetime(2026, 12, 18, 13, 0, 0)),
			patch.object(bd, "property_business_date", return_value="2026-12-18"),
			patch.object(bd, "profile_property", return_value="Tankhill Inn By SEB"),
			patch.object(bd, "done_audit", return_value=None),
			patch.object(bd, "shift_has_postings", return_value=True),
			patch.object(bd, "profile_shift_policy", return_value=single_policy),
			patch.object(frappe.db, "get_value", return_value=None),
			patch.object(frappe.db, "count", return_value=0),
		):
			st = oc.shift_state("Tankhill Grill Room POS", "cashier@example.com", opening=opening)
		self.assertEqual(st["business_date_state"], "current")
		self.assertIsNone(st["shift_post_until"])
		self.assertEqual(st["shift_mode"], "Single Shift per Business Day")
		self.assertEqual(st["shift_max_hours"], 0)
		self.assertEqual(st["shift_expiry_warning_minutes"], 0)

		# Custom timed 12h shift with 30m warning window: at 11h40m -> expiring
		timed_policy = {
			"shift_mode": "Multi-Shift (Timed)",
			"max_shift_hours": 12,
			"warning_minutes": 30,
			"business_date_source": "Hotel Night Audit",
		}
		opening_timed = frappe._dict(
			name="POS-OPE-2",
			pos_profile="Tankhill Grill Room POS",
			user="cashier@example.com",
			period_start_date=datetime(2026, 12, 18, 6, 0, 0),
			custom_business_date="2026-12-18",
		)
		with (
			patch.object(frappe.utils, "now_datetime", return_value=datetime(2026, 12, 18, 17, 40, 0)),
			patch.object(bd, "property_business_date", return_value="2026-12-18"),
			patch.object(bd, "profile_property", return_value="Tankhill Inn By SEB"),
			patch.object(bd, "done_audit", return_value=None),
			patch.object(bd, "shift_has_postings", return_value=False),
			patch.object(bd, "profile_shift_policy", return_value=timed_policy),
			patch.object(frappe.db, "get_value", return_value=None),
			patch.object(frappe.db, "count", return_value=0),
		):
			st_exp = oc.shift_state("Tankhill Grill Room POS", "cashier@example.com", opening=opening_timed)
		self.assertEqual(st_exp["business_date_state"], "expiring")
		self.assertEqual(st_exp["shift_max_hours"], 12)
		self.assertEqual(st_exp["shift_expiry_warning_minutes"], 30)

	def test_closing_entry_stamps_custom_business_date_from_opening_without_altering_posting_date(self):
		from ury.ury.hooks import ury_pos_closing_entry as closing_hook

		self.assertTrue(hasattr(closing_hook, "stamp_closing_business_date"))
		closing_doc = frappe._dict(
			pos_opening_entry="POS-OPE-2026-00099",
			pos_profile="Tankhill Grill Room POS",
			posting_date="2026-12-19",
			custom_business_date=None,
		)
		opening_row = frappe._dict(
			name="POS-OPE-2026-00099",
			period_start_date=datetime(2026, 12, 18, 22, 0, 0),
			custom_business_date="2026-12-18",
		)
		with (
			patch.object(frappe, "get_meta", return_value=Mock(has_field=lambda f: True)),
			patch.object(frappe.db, "get_value", return_value=opening_row),
		):
			closing_hook.stamp_closing_business_date(closing_doc)
		self.assertEqual(closing_doc.custom_business_date, "2026-12-18")
		# Statutory VAT posting_date stays untouched!
		self.assertEqual(closing_doc.posting_date, "2026-12-19")

	def test_validate_pos_close_uses_hotel_night_audit_shift_state_instead_of_5am_clock(self):
		from ury.ury_pos import api as pos_api

		open_shift = frappe._dict(
			name="POS-OPE-HOTEL-1",
			pos_profile="Tankhill Grill Room POS",
			user="cashier@example.com",
			period_start_date=datetime(2026, 12, 18, 1, 0, 0),
			posting_date="2026-12-18",
			custom_business_date="2026-12-18",
		)
		# At 06:00 AM on 2026-12-18, a shift opened at 01:00 AM on the SAME hotel business date
		# MUST pass validate_pos_close (must NOT be flagged overdue by hardcoded default_hours=5!)
		with (
			patch.object(frappe.db, "get_value", side_effect=lambda dt, name, field=None, **kw: (
				1 if (dt == "POS Profile" and field == "custom_daily_pos_close") else "Tankhill Muyenga"
			)),
			patch.object(frappe.db, "exists", return_value="POS-OPE-HOTEL-1"),
			patch.object(frappe, "get_all", return_value=[open_shift]),
			patch.object(bd, "property_business_date", return_value="2026-12-18"),
			patch.object(bd, "profile_shift_policy", return_value={
				"shift_mode": "Single Shift per Business Day",
				"max_shift_hours": 0,
				"warning_minutes": 0,
				"business_date_source": "Hotel Night Audit",
			}),
			patch.object(oc, "shift_state", return_value={"business_date_state": "current"}),
		):
			self.assertEqual(pos_api.validate_pos_close("Tankhill Grill Room POS"), "Success")

		# Once hotel Night Audit closes that business_date -> shift_state is 'closed' -> Failed!
		with (
			patch.object(frappe.db, "get_value", side_effect=lambda dt, name, field=None, **kw: (
				1 if (dt == "POS Profile" and field == "custom_daily_pos_close") else "Tankhill Muyenga"
			)),
			patch.object(frappe, "get_all", return_value=[open_shift]),
			patch.object(bd, "property_business_date", return_value="2026-12-19"),
			patch.object(bd, "profile_shift_policy", return_value={
				"shift_mode": "Single Shift per Business Day",
				"max_shift_hours": 0,
				"warning_minutes": 0,
				"business_date_source": "Hotel Night Audit",
			}),
			patch.object(oc, "shift_state", return_value={"business_date_state": "closed"}),
		):
			self.assertEqual(pos_api.validate_pos_close("Tankhill Grill Room POS"), "Failed")

	def test_r2_p0_validate_pos_close_include_business_day_end_hotel_untimed_and_timed(self):
		from ury.ury_pos import api as pos_api

		open_shift = frappe._dict(
			name="POS-OPE-HOTEL-1",
			pos_profile="Tankhill Grill Room POS",
			user="cashier@example.com",
			period_start_date=datetime(2026, 12, 18, 6, 0, 0),
			posting_date="2026-12-18",
			custom_business_date="2026-12-18",
		)
		# Untimed hotel shift: must NOT emit business_day_end_ms: None (or must emit night_audit_controlled=True with no null deadline)
		with (
			patch.object(frappe.db, "get_value", side_effect=lambda dt, name, field=None, **kw: (
				1 if (dt == "POS Profile" and field == "custom_daily_pos_close") else "Tankhill Muyenga"
			)),
			patch.object(frappe, "get_all", return_value=[open_shift]),
			patch.object(bd, "property_business_date", return_value="2026-12-18"),
			patch.object(bd, "profile_shift_policy", return_value={
				"shift_mode": "Single Shift per Business Day",
				"max_shift_hours": 0,
				"warning_minutes": 0,
				"business_date_source": "Hotel Night Audit",
			}),
			patch.object(oc, "shift_state", return_value={
				"business_date_state": "current",
				"shift_post_until": None,
			}),
		):
			res = pos_api.validate_pos_close("Tankhill Grill Room POS", include_business_day_end=True)
		self.assertEqual(res["status"], "Success")
		self.assertTrue(res.get("night_audit_controlled"))
		self.assertNotIn("business_day_end_ms", res)

		# Timed hotel shift with shift_post_until: returns numeric business_day_end_ms in ms
		with (
			patch.object(frappe.db, "get_value", side_effect=lambda dt, name, field=None, **kw: (
				1 if (dt == "POS Profile" and field == "custom_daily_pos_close") else "Tankhill Muyenga"
			)),
			patch.object(frappe, "get_all", return_value=[open_shift]),
			patch.object(bd, "property_business_date", return_value="2026-12-18"),
			patch.object(bd, "profile_shift_policy", return_value={
				"shift_mode": "Multi-Shift (Timed)",
				"max_shift_hours": 12,
				"warning_minutes": 60,
				"business_date_source": "Hotel Night Audit",
			}),
			patch.object(oc, "shift_state", return_value={
				"business_date_state": "current",
				"shift_post_until": "2026-12-18 18:00:00.000001",
			}),
		):
			res_timed = pos_api.validate_pos_close("Tankhill Grill Room POS", include_business_day_end=True)
		self.assertEqual(res_timed["status"], "Success")
		self.assertTrue(res_timed.get("night_audit_controlled"))
		self.assertIsInstance(res_timed.get("business_day_end_ms"), int)

	def test_r2_p1_multishift_zero_and_nonfinite_max_hours_fall_back_to_24h(self):
		# MariaDB defaults newly added Int/Float custom fields to 0 on existing POS Profiles!
		# In Multi-Shift (Timed) mode, max_shift_hours=0 MUST NOT create a 1-microsecond cap.
		values = {
			"custom_shift_mode": "Multi-Shift (Timed)",
			"custom_max_shift_hours": 0,
			"custom_shift_expiry_warning_minutes": 60,
			"custom_business_date_source": "",
		}
		with (
			patch.object(frappe, "get_meta", return_value=Mock(has_field=lambda f: True)),
			patch.object(frappe, "get_cached_value", side_effect=lambda dt, name, field: values.get(field)),
			patch.object(frappe.db, "get_value", side_effect=AssertionError("profile_shift_policy must not break 3-arg db.get_value mocks with as_dict=True")),
		):
			policy = bd.profile_shift_policy("Legacy Multi-Shift POS")
		self.assertEqual(policy["shift_mode"], "Multi-Shift (Timed)")
		self.assertEqual(policy["max_shift_hours"], 24)

		# Direct shift_window call with Multi-Shift + max_shift_hours=0 must also fall back to 24h (never 1us!)
		start = datetime(2026, 12, 18, 6, 0, 0)
		win = bd.shift_window(
			start, "2026-12-18", time(4), "2026-12-18", False,
			max_shift_hours=0, shift_mode="Multi-Shift (Timed)",
		)
		self.assertEqual(win["deadline"], start + timedelta(hours=24, microseconds=1))

		# Non-finite custom_max_shift_hours ("inf" / "nan") must fall back to 24h safely
		for bad in ("inf", "nan", float("inf")):
			bad_vals = {"custom_shift_mode": "Multi-Shift (Timed)", "custom_max_shift_hours": bad}
			with (
				patch.object(frappe, "get_meta", return_value=Mock(has_field=lambda f: True)),
				patch.object(frappe, "get_cached_value", side_effect=lambda dt, name, field: bad_vals.get(field)),
			):
				pol = bd.profile_shift_policy("Bad Float POS")
			self.assertEqual(pol["max_shift_hours"], 24)

	def test_r2_p2_posting_deadline_roll_and_void_return_reopen_honor_shift_policy_and_pos_cutoff(self):
		start = datetime(2026, 12, 17, 6, 0, 0)
		# posting_deadline honors untimed Single Shift (returns None, not start!)
		self.assertIsNone(
			bd.posting_deadline(
				start, "2026-12-18", time(4), "2026-12-18",
				max_shift_hours=0, shift_mode="Single Shift per Business Day",
			)
		)

		# _roll rolls an untimed Single Shift even past 24h when no postings exist
		opening = frappe._dict(
			name="POS-OPE-ROLL-1",
			pos_profile="Tankhill Grill Room POS",
			docstatus=1,
			status="Open",
			period_start_date=start,
			custom_business_date="2026-12-17",
		)
		single_policy = {
			"shift_mode": "Single Shift per Business Day",
			"max_shift_hours": 0,
			"warning_minutes": 0,
			"business_date_source": "Hotel Night Audit",
		}
		with (
			patch.object(frappe.utils, "now_datetime", return_value=datetime(2026, 12, 18, 12, 0, 0)),
			patch.object(bd, "profile_shift_policy", return_value=single_policy),
			patch.object(bd, "shift_has_postings", return_value=False),
			patch.object(frappe.db, "set_value"),
			patch.object(frappe, "get_all", return_value=[]),
			patch.object(frappe, "get_doc", return_value=Mock(insert=Mock())),
		):
			self.assertTrue(bd._roll(opening, "2026-12-17", "2026-12-18"))

		# void_return_reopen._shift_context respects business_date_source == "POS Cutoff" and returns shift policy
		from ury.ury_pos import void_return_reopen as vrr

		cutoff_policy = {
			"shift_mode": "Single Shift per Business Day",
			"max_shift_hours": 0,
			"warning_minutes": 0,
			"business_date_source": "POS Cutoff",
		}
		with (
			patch.object(bd, "profile_property", return_value="Tankhill Inn By SEB"),
			patch.object(bd, "profile_day_cutoff", return_value=time(4)),
			patch.object(bd, "hotel_business_date", return_value="2026-12-18"),
			patch.object(bd, "profile_shift_policy", return_value=cutoff_policy),
		):
			ctx = vrr._shift_context("Tankhill Grill Room POS")
		self.assertIsNone(ctx["hotel_date"])
		self.assertEqual(ctx["shift_mode"], "Single Shift per Business Day")
		self.assertEqual(ctx["max_shift_hours"], 0)

	def test_r2_p3_closing_entry_null_meta_is_safe(self):
		from ury.ury.hooks import ury_pos_closing_entry as closing_hook

		closing_doc = frappe._dict(pos_opening_entry="POS-OPE-1", custom_business_date=None)
		with patch.object(frappe, "get_meta", return_value=None):
			closing_hook.stamp_closing_business_date(closing_doc)
		self.assertIsNone(closing_doc.custom_business_date)

	def test_r2_p3_check_business_date_zero_pads_single_digit_hour_posting_time(self):
		"""R2 P3: single-digit string hour posting_time ('0:10:00', '9:05:00') parses cleanly under strict ISO get_datetime."""
		inv_post_midnight = frappe._dict(
			posting_date="2026-12-19",
			posting_time="0:10:00",
			custom_business_date=None,
		)
		inv_morning = frappe._dict(
			posting_date="2026-12-19",
			posting_time="9:05:00",
			custom_business_date=None,
		)
		with patch.object(frappe, "get_meta", return_value=Mock(has_field=lambda f: True)):
			self.assertEqual(bd.check_business_date(inv_post_midnight, cutoff=time(4, 0, 0)), "2026-12-18")
			self.assertEqual(bd.check_business_date(inv_morning, cutoff=time(4, 0, 0)), "2026-12-19")


if __name__ == "__main__":
	unittest.main()
