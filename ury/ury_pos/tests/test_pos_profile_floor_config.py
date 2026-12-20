"""Site-less tests for getPosProfileFull floor-login configuration & permission metadata (URY-3).

Verifies that getPosProfileFull returns:
- `can_configure_floor_login` gated by native permlevel-1 write access on `custom_floor_pin_login`
  (True for Accounts Manager / URY Admin / System Manager; False for URY Manager / URY Captain / URY Cashier),
- `can_configure_floor_locks` requires document write and write access to both lock fields,
- `can_write_pos_profile` and `can_unpair_all_tablets` gated by permlevel-0 write permission on POS Profile
  (so URY Manager can still bump `custom_floor_device_epoch` while unable to toggle `custom_floor_pin_login`),
- current native floor field values (`floor_pin_login`, `floor_idle_signout_seconds`,
  `floor_signout_after_send`, `floor_device_epoch`).
"""

import importlib
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from ury.ury_pos.test_floor_pin import Denied, Doc


# Matches hospitality-restaurant.json permlevel configuration for POS Profile.
_FIELD_PERMLEVELS = {
	"custom_floor_pin_login": 1,
	"custom_floor_pin_roles": 1,
	"custom_floor_stay_signed_in_roles": 1,
	"custom_floor_device_epoch": 0,
	"custom_floor_idle_signout_seconds": 0,
	"custom_floor_signout_after_send": 0,
}

_ROLE_WRITE_PERMLEVELS = {
	"System Manager": {0, 1},
	"Accounts Manager": {0, 1},
	"URY Admin": {0, 1},
	"URY Manager": {0},
	"URY Captain": set(),
	"URY Cashier": set(),
}


class _PermAwareProfile(Doc):
	"""Fake POS Profile document modeling Frappe's native has_permlevel_access_to."""

	def __init__(self, role_getter, **kwargs):
		super().__init__(**kwargs)
		self._role_getter = role_getter
		self.permlevel_calls = []

	def has_permlevel_access_to(self, fieldname, df=None, permission_type="read"):
		self.permlevel_calls.append((fieldname, permission_type))
		if permission_type != "write":
			return True
		field_level = _FIELD_PERMLEVELS.get(fieldname, 0)
		granted = set()
		for role in self._role_getter():
			granted.update(_ROLE_WRITE_PERMLEVELS.get(role, set()))
		return field_level in granted


class TestPosProfileFloorConfig(unittest.TestCase):
	def setUp(self):
		self.current_roles = ["Accounts Manager"]
		self.doc_write_allowed = None  # None = derive from role permlevel 0; bool = override

		self.frappe = MagicMock()
		self.frappe.whitelist.side_effect = lambda *args, **kwargs: (lambda fn: fn)
		self.frappe._ = lambda text, *args, **kwargs: text
		self.frappe.PermissionError = Denied
		self.frappe.session = SimpleNamespace(user="owner@example.test", data={})
		self.frappe.utils.flt.side_effect = lambda value=0, precision=None: (
			round(float(value or 0), precision) if precision is not None else float(value or 0)
		)
		self.frappe.utils.cint.side_effect = lambda value=0: int(float(value or 0))
		self.frappe.utils.get_system_timezone.return_value = "Africa/Kampala"
		self.frappe.get_roles.side_effect = lambda user=None: list(self.current_roles)
		self.frappe.db.get_value.return_value = "Uganda"

		def has_permission(doctype, ptype="read", doc=None, user=None):
			if doctype == "POS Profile" and ptype == "write":
				if self.doc_write_allowed is not None:
					return self.doc_write_allowed
				return any(0 in _ROLE_WRITE_PERMLEVELS.get(role, set()) for role in self.current_roles)
			return False

		self.frappe.has_permission.side_effect = has_permission

		self.floor_pin = SimpleNamespace(
			_is_pin_session=MagicMock(side_effect=lambda: self.frappe.session.data.get("floor_auth_method") == "pin"),
			floor_pairing_readiness=MagicMock(return_value={"ready": False, "staff_pin_count": 4}),
			floor_pin_available=lambda prof: not prof.get("disabled") and bool(prof.get("custom_floor_pin_login")),
		)
		modules = {
			"frappe": self.frappe,
			"frappe.utils": self.frappe.utils,
			"ury.ury_pos.floor_pin": self.floor_pin,
		}
		self.enterContext(patch.dict(sys.modules, modules))
		self.api = importlib.import_module("ury.ury_pos.api")

		self.profile = _PermAwareProfile(
			lambda: self.current_roles,
			name="Tankhill Grill Room POS",
			owner="Administrator",
			creation="2026-11-01 08:00:00",
			modified="2026-12-11 10:00:00",
			modified_by="owner@example.test",
			docstatus=0,
			idx=0,
			company="Tankhill Hotel",
			customer="Walk-In",
			country="Uganda",
			disabled=0,
			warehouse="Grill Bar - TH",
			company_address=None,
			restaurant="Tankhill Grill",
			branch="Tankhill Grill",
			currency="UGX",
			paid_limit=0,
			print_format="Thermal Receipt",
			role_allowed_for_billing=[],
			role_restricted_for_table_order=[],
			transfer_role_permissions=[],
			applicable_for_users=[],
			custom_floor_pin_login=1,
			custom_floor_idle_signout_seconds=60,
			custom_floor_signout_after_send=1,
			custom_floor_device_epoch=3,
		)
		self.frappe.get_doc.return_value = self.profile

		self.enterContext(patch.object(self.api, "frappe", self.frappe))
		self.enterContext(patch.object(self.api, "getBranch", return_value="Tankhill Grill"))
		self.enterContext(patch.object(self.api, "_profile_business_date_meta", return_value={}))
		self.enterContext(patch.object(self.api, "get_default_customer_config", return_value={}))

	def test_profile_writers_get_readiness_and_current_session_method(self):
		self.current_roles = ["URY Manager"]
		for method in (None, "floor_sso", "pin"):
			with self.subTest(method=method):
				self.frappe.session.data = {"floor_auth_method": method}
				self.floor_pin.floor_pairing_readiness.reset_mock()
				result = self.api.getPosProfileFull(self.profile.name)
				self.assertIs(result.get("is_pin_session"), method == "pin")
				self.assertEqual(result.get("floor_pairing_readiness"), {"ready": False, "staff_pin_count": 4})
				self.floor_pin.floor_pairing_readiness.assert_called_once_with(self.profile, user=self.frappe.session.user)

	def test_nonwriters_skip_readiness_and_session_metadata(self):
		self.frappe.session.data = {"floor_auth_method": "pin"}
		for role in ("URY Captain", "URY Cashier", "URY Manager"):
			with self.subTest(role=role):
				self.current_roles = [role]
				self.doc_write_allowed = False if role == "URY Manager" else None
				result = self.api.getPosProfileFull(self.profile.name)
				self.assertIsNone(result.get("floor_pairing_readiness"))
				self.assertNotIn("is_pin_session", result)
				self.floor_pin.floor_pairing_readiness.assert_not_called()
				self.floor_pin._is_pin_session.assert_not_called()
				self.frappe.get_all.assert_not_called()

	def test_readiness_failure_keeps_profile_and_pin_session_guard(self):
		self.frappe.session.data = {"floor_auth_method": "pin"}
		self.floor_pin.floor_pairing_readiness.side_effect = RuntimeError("unavailable")
		result = self.api.getPosProfileFull(self.profile.name)
		self.assertEqual(result["name"], self.profile.name)
		self.assertIs(result.get("is_pin_session"), True)
		self.assertIsNone(result.get("floor_pairing_readiness"))

	def test_can_configure_floor_login_locks_and_unpair_by_role(self):
		matrix = [
			(["Accounts Manager"], True, True, True),
			(["URY Admin"], True, True, True),
			(["System Manager"], True, True, True),
			(["URY Manager"], False, True, True),
			(["URY Captain"], False, False, False),
			(["URY Cashier"], False, False, False),
		]
		for roles, can_configure, can_write, can_unpair in matrix:
			with self.subTest(roles=roles):
				self.current_roles = roles
				self.profile.permlevel_calls.clear()
				result = self.api.getPosProfileFull(self.profile.name)
				self.assertIs(result.get("can_configure_floor_login"), can_configure)
				self.assertIs(result.get("can_write_pos_profile"), can_write)
				self.assertIs(result.get("can_unpair_all_tablets"), can_unpair)
				self.assertIs(result.get("can_configure_floor_locks"), can_write)
				if can_write:
					self.assertIn(("custom_floor_idle_signout_seconds", "write"), self.profile.permlevel_calls)
					self.assertIn(("custom_floor_signout_after_send", "write"), self.profile.permlevel_calls)
					self.assertIn(("custom_floor_pin_login", "write"), self.profile.permlevel_calls)

	def test_doc_level_write_denial_fails_closed_even_with_permlevel_role(self):
		self.current_roles = ["Accounts Manager"]
		self.doc_write_allowed = False
		result = self.api.getPosProfileFull(self.profile.name)
		self.assertIs(result.get("can_write_pos_profile"), False)
		self.assertIs(result.get("can_configure_floor_login"), False)
		self.assertIs(result.get("can_configure_floor_locks"), False)
		self.assertIs(result.get("can_unpair_all_tablets"), False)

	def test_profile_without_permlevel_method_fails_closed_without_raising(self):
		bare_profile = Doc(self.profile)
		self.frappe.get_doc.return_value = bare_profile
		self.current_roles = ["Accounts Manager"]
		result = self.api.getPosProfileFull(bare_profile.name)
		self.assertIs(result.get("can_configure_floor_login"), False)
		self.assertIs(result.get("can_configure_floor_locks"), False)
		self.assertIs(result.get("can_write_pos_profile"), True)
		self.assertIs(result.get("can_unpair_all_tablets"), True)

	def test_locks_require_write_access_to_both_fields(self):
		self.current_roles = ["URY Manager"]
		for field in ("custom_floor_idle_signout_seconds", "custom_floor_signout_after_send"):
			with self.subTest(field=field), patch.dict(_FIELD_PERMLEVELS, {field: 1}):
				result = self.api.getPosProfileFull(self.profile.name)
				self.assertIs(result.get("can_write_pos_profile"), True)
				self.assertIs(result.get("can_configure_floor_locks"), False)

	def test_lock_permission_exception_fails_closed(self):
		with patch.object(_PermAwareProfile, "has_permlevel_access_to", side_effect=RuntimeError):
			result = self.api.getPosProfileFull(self.profile.name)
		self.assertIs(result.get("can_configure_floor_locks"), False)

	def test_returns_native_floor_configuration_field_values(self):
		cases = [
			(1, 60, 1, 3, True, 60, True, 3),
			(0, 0, 0, 0, False, 0, False, 0),
			(1, 90, 0, 5, True, 90, False, 5),
			(0, None, None, None, False, 0, False, 0),
			(1, -10, "1", -2, True, 0, True, 0),
		]
		for (
			pin_raw, idle_raw, send_raw, epoch_raw,
			exp_pin, exp_idle, exp_send, exp_epoch,
		) in cases:
			with self.subTest(pin=pin_raw, idle=idle_raw, send=send_raw, epoch=epoch_raw):
				self.profile.update(
					custom_floor_pin_login=pin_raw,
					custom_floor_idle_signout_seconds=idle_raw,
					custom_floor_signout_after_send=send_raw,
					custom_floor_device_epoch=epoch_raw,
				)
				result = self.api.getPosProfileFull(self.profile.name)
				self.assertIs(result.get("floor_pin_login"), exp_pin)
				self.assertEqual(result.get("floor_idle_signout_seconds"), exp_idle)
				self.assertIs(type(result.get("floor_idle_signout_seconds")), int)
				self.assertIs(result.get("floor_signout_after_send"), exp_send)
				self.assertEqual(result.get("floor_device_epoch"), exp_epoch)
				self.assertIs(type(result.get("floor_device_epoch")), int)


if __name__ == "__main__":
	unittest.main()
