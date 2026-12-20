"""Site-less contracts for the paired floor tablet PIN boundary (theme T4, fork #46/#60).

Refusal classes are asserted: a missing POS Profile write permission is PermissionError;
input, configuration and target-user state refusals are ValidationError; and PIN sign-in
refusals are AuthenticationError (the class native LoginManager raises for a failed login).
"""

import csv
import hashlib
import hmac
import importlib.util
import json
import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[2]


class Denied(Exception):
	"""Stands in for frappe.PermissionError."""


class Unauthenticated(Exception):
	"""Stands in for frappe.AuthenticationError."""


class Invalid(Exception):
	"""Stands in for frappe.ValidationError."""


class UniqueCollision(Invalid):
	"""Stands in for frappe.UniqueValidationError (a ValidationError)."""


class Doc(dict):
	__getattr__ = dict.get
	__setattr__ = dict.__setitem__


class FloorPinTestCase(unittest.TestCase):
	def setUp(self):
		self.clock = datetime(2026, 10, 15, 8, tzinfo=timezone.utc)
		self.counts = {}
		self.tracker_options = []
		case = self

		class Tracker:
			def __init__(self, key, max_consecutive_login_attempts=3, lock_interval=300):
				self.key, self.maximum, self.interval = key, max_consecutive_login_attempts, lock_interval
				case.tracker_options.append((key, self.maximum, self.interval))

			def is_user_allowed(self):
				start, count = case.counts.get(self.key, (case.clock, 0))
				return not (start + timedelta(seconds=self.interval) > case.clock and count > self.maximum)

			def add_failure_attempt(self):
				start, count = case.counts.get(self.key, (case.clock, 0))
				if start + timedelta(seconds=self.interval) <= case.clock:
					start, count = case.clock, 0
				case.counts[self.key] = (start, count + 1)

			def add_success_attempt(self):
				case.counts.pop(self.key, None)

		def throw(message, exc=None, *args, **kwargs):
			raise (exc or Invalid)(message)

		self.frappe = MagicMock()
		self.frappe.get_system_settings.return_value = 0
		self.frappe.whitelist.side_effect = lambda **kw: lambda fn: fn
		self.frappe.throw.side_effect = throw
		self.frappe._.side_effect = lambda text, *args, **kwargs: text
		self.frappe.PermissionError = Denied
		self.frappe.AuthenticationError = Unauthenticated
		self.frappe.ValidationError = Invalid
		self.frappe.UniqueValidationError = UniqueCollision
		self.frappe.session.user = "manager@example.test"
		self.frappe.conf = {}
		self.frappe.form_dict = {}
		self.frappe.request.cookies = {}
		self.profile = Doc(name="Floor POS", branch="Branch A", disabled=0, custom_floor_pin_login=1,
			custom_floor_device_epoch=0, custom_floor_pin_roles=[Doc(role="URY Captain")],
			custom_floor_stay_signed_in_roles=[Doc(role="URY Manager")])
		self.profile.add_comment = MagicMock()
		self.frappe.get_doc.return_value = self.profile
		self.frappe.get_all.return_value = [Doc(name="Floor POS")]
		self.frappe.has_permission.side_effect = lambda *args, user=None: user is None
		self.frappe.get_roles.return_value = ["URY Captain"]
		self.frappe.db.exists.return_value = True
		self.user = "waiter@example.test"
		self.frappe.db.get_value.side_effect = lambda dt, filters, field=None, **kw: (
			None if dt == "Social Login Key" else self.user if isinstance(filters, dict) and filters.get("enabled") == 1 else 1)
		self.frappe.sessions.get_csrf_token.return_value = "fresh-csrf"
		self.frappe.utils.get_fullname.return_value = "Waiter"
		self.limited_calls = []
		def rate_limit(**options):
			def decorate(fn):
				from functools import wraps
				@wraps(fn)
				def limited(*args, **kwargs):
					self.limited_calls.append((fn.__name__, options))
					return fn(*args, **kwargs)
				return limited
			return decorate
		self.rate_limit = MagicMock(side_effect=rate_limit)
		modules = {"frappe": self.frappe, "frappe.sessions": self.frappe.sessions,
			"frappe.auth": SimpleNamespace(LoginAttemptTracker=Tracker),
			"frappe.rate_limiter": SimpleNamespace(rate_limit=self.rate_limit),
			"frappe.utils": self.frappe.utils,
			"frappe.utils.password": SimpleNamespace(get_encryption_key=lambda: "site-key"),
			"frappe.core.doctype.activity_log.activity_log": SimpleNamespace(add_authentication_log=MagicMock())}
		self.audit = modules["frappe.core.doctype.activity_log.activity_log"].add_authentication_log
		self.enterContext(patch.dict(sys.modules, modules))
		self.module = None

	def api(self):
		path = ROOT / "ury/ury_pos/floor_pin.py"
		self.assertTrue(path.exists(), "Missing paired-tablet floor PIN behavior")
		if self.module is None:
			spec = importlib.util.spec_from_file_location("floor_pin_under_test", path)
			self.module = importlib.util.module_from_spec(spec)
			spec.loader.exec_module(self.module)
		return self.module

	def pair(self):
		api = self.api()
		manager = "manager@example.test"
		prev_roles_list = list(self.profile.custom_floor_pin_roles)
		prev_applicable = list(self.profile.get("applicable_for_users") or [])
		prev_get_all = (self.frappe.get_all.return_value, self.frappe.get_all.side_effect)
		prev_get_roles = (self.frappe.get_roles.return_value, self.frappe.get_roles.side_effect)
		prev_has_perm = (self.frappe.has_permission.return_value, self.frappe.has_permission.side_effect)
		prev_get_val = (self.frappe.db.get_value.return_value, self.frappe.db.get_value.side_effect)
		prev_exists = (self.frappe.db.exists.return_value, self.frappe.db.exists.side_effect)
		try:
			if not any(r.role == "URY Manager" for r in self.profile.custom_floor_pin_roles):
				self.profile.custom_floor_pin_roles = [*prev_roles_list, Doc(role="URY Manager")]
			if prev_applicable and not any(r.user == manager for r in prev_applicable):
				self.profile.applicable_for_users = [*prev_applicable, Doc(user=manager)]
			self.frappe.get_all.side_effect = lambda dt, **kw: [manager] if dt == "User" else [Doc(name=self.profile.name)]
			self.frappe.get_roles.side_effect = lambda u=None: ["URY Manager"] if u == manager else ["URY Captain"]
			self.frappe.has_permission.side_effect = lambda *args, user=None: user in (None, manager)
			self.frappe.db.get_value.side_effect = lambda dt, flt, field=None, **kw: 1 if dt == "User" and field == "enabled" else None
			self.frappe.db.exists.side_effect = None
			self.frappe.db.exists.return_value = True
			api.pair_device(self.profile.name, "Floor tablet A")
		finally:
			self.profile.custom_floor_pin_roles = prev_roles_list
			self.profile.applicable_for_users = prev_applicable
			self.frappe.get_all.return_value, self.frappe.get_all.side_effect = prev_get_all
			self.frappe.get_roles.return_value, self.frappe.get_roles.side_effect = prev_get_roles
			self.frappe.has_permission.return_value, self.frappe.has_permission.side_effect = prev_has_perm
			self.frappe.db.get_value.reset_mock()
			self.frappe.db.get_value.return_value, self.frappe.db.get_value.side_effect = prev_get_val
			self.frappe.db.exists.return_value, self.frappe.db.exists.side_effect = prev_exists
		args, _ = self.frappe.local.cookie_manager.set_cookie.call_args
		self.frappe.request.cookies["ury_floor_device"] = args[1]
		return api

	def sign_in(self, pin="0527"):
		self.frappe.form_dict["pin"] = pin
		return self.api().sign_in(pin)

	def refused(self, code, exc, fn):
		with self.assertRaisesRegex(exc, code) as caught:
			fn()
		if exc is Unauthenticated and not code.startswith("URY_FLOOR_SSO_"):
			self.assertEqual(type(caught.exception).__name__, "FloorPinAuthenticationError")
			self.assertIsNot(type(caught.exception), Unauthenticated)
			return
		self.assertIs(type(caught.exception), exc, f"{code} must raise {exc.__doc__}")

	def fields(self):
		return {f["name"]: f for f in json.loads((ROOT / "ury/fixtures/custom_field.json").read_text())}


class TestFloorPin(FloorPinTestCase):
	# Fixtures and hooks

	def test_fixture_declares_user_floor_pin_hash_unique_hidden_no_copy(self):
		field = self.fields().get("User-custom_floor_pin_hash", {})
		self.assertEqual(field.get("dt"), "User")
		self.assertEqual(field.get("fieldname"), "custom_floor_pin_hash")
		self.assertEqual(field.get("fieldtype"), "Data")
		for flag in ("unique", "hidden", "read_only", "no_copy", "print_hide", "report_hide"):
			self.assertEqual(field.get(flag), 1, flag)
		self.assertEqual(field.get("permlevel"), 0)

	def test_fixture_declares_pos_profile_floor_pin_fields(self):
		fields = self.fields()
		for name, kind in (("login", "Check"), ("roles", "Table MultiSelect")):
			field = fields.get(f"POS Profile-custom_floor_pin_{name}", {})
			self.assertEqual(field.get("dt"), "POS Profile")
			self.assertEqual(field.get("fieldtype"), kind)
		field = fields.get("POS Profile-custom_floor_device_epoch", {})
		self.assertEqual(field.get("fieldtype"), "Int")
		self.assertEqual(field.get("default"), "0")
		self.assertEqual(fields.get("POS Profile-custom_floor_pin_login", {}).get("default"), "0")
		self.assertEqual(fields.get("POS Profile-custom_floor_pin_roles", {}).get("options"), "Role Permitted")

	def test_fixture_floor_fields_insert_after_an_anchor_that_exists_on_v16(self):
		fields = self.fields()
		floor = [f for f in fields.values() if f["dt"] == "POS Profile" and f["fieldname"].startswith("custom_floor_")]
		self.assertEqual(len(floor), 6)
		known = {f["fieldname"] for f in fields.values() if f["dt"] == "POS Profile"}
		for field in floor:
			with self.subTest(field=field["name"]):
				self.assertIn(field.get("insert_after"), known)

	def test_hooks_ship_floor_pin_fields(self):
		from ury import hooks
		fixture = next(row for row in hooks.fixtures if row.get("doctype", row.get("dt")) == "Custom Field")
		names = next(row[2] for row in fixture["filters"] if row[:2] == ["name", "in"])
		for name in ("User-custom_floor_pin_hash", "POS Profile-custom_floor_pin_login",
			"POS Profile-custom_floor_pin_roles", "POS Profile-custom_floor_device_epoch"):
			self.assertIn(name, names)

	# Hashing

	def test_pin_hash_is_keyed_hmac_not_plain_sha256(self):
		api = self.api()
		with patch.object(api.secrets, "randbelow", return_value=527):
			api.issue_pin(self.user, self.profile.name)
		stored = self.frappe.db.set_value.call_args.args[3]
		key = hmac.digest(b"site-key", b"ury-floor-pin-v1", "sha256")
		self.assertEqual(stored, hmac.new(key, b"0527", hashlib.sha256).hexdigest())
		self.assertNotEqual(stored, hashlib.sha256(b"0527").hexdigest())

	# Pairing

	def _floor_users(self, managers, holders):
		self.profile.custom_floor_pin_roles = [Doc(role="URY Captain"), Doc(role="URY Manager")]
		self.frappe.get_roles.side_effect = lambda user=None: (
			["URY Manager"] if (user or self.frappe.session.user) in managers else ["URY Captain"]
		)
		self.frappe.has_permission.side_effect = lambda *args, user=None: (user or self.frappe.session.user) in managers
		self.frappe.get_all.side_effect = lambda dt, **kw: list(holders) if dt == "User" else [self.profile]
		self.frappe.db.get_value.side_effect = lambda dt, user, field: (
			1 if field == "enabled" else "digest" if user in holders else None
		)

	def test_readiness_lists_configuration_blockers_in_order(self):
		api = self.api()
		manager = self.frappe.session.user
		self._floor_users([manager], [manager])
		for field in ("custom_floor_pin_login", "disabled"):
			with self.subTest(field=field), patch.dict(self.profile, {field: int(field == "disabled")}):
				state = api.floor_pairing_readiness(self.profile)
				self.assertIs(state["policy_enabled"], False)
				self.assertIs(state["caller_can_enroll_self"], False)
				self.assertIs(state["ready"], False)
				self.assertEqual(state["blocking_reasons"], ["POLICY_DISABLED"])
		for reserved in ("|", "\r", "\n"):
			with self.subTest(reserved=reserved):
				self.profile.name = f"Floor{reserved}POS"
				state = api.floor_pairing_readiness(self.profile)
				self.assertIs(state["profile_pairable"], False)
				self.assertIs(state["ready"], False)
				self.assertEqual(state["blocking_reasons"], ["PROFILE_NOT_PAIRABLE"])
				self.refused("URY_FLOOR_PROFILE_NOT_PAIRABLE", Invalid, lambda: api.pair_device(self.profile.name, "A"))
		self.profile.update(disabled=1, custom_floor_pin_roles=[])
		state = api.floor_pairing_readiness(self.profile)
		self.assertIs(state["floor_roles_configured"], False)
		self.assertIs(state["manager_role_eligible"], False)
		self.assertEqual(state["blocking_reasons"], ["POLICY_DISABLED", "PROFILE_NOT_PAIRABLE", "NO_FLOOR_ROLES"])

	def test_readiness_distinguishes_empty_roles_from_missing_manager_role(self):
		manager = self.frappe.session.user
		self._floor_users([manager], [])
		for roles, reason in (([], "NO_FLOOR_ROLES"), ([Doc(role="URY Captain")], "MANAGER_ROLE_NOT_ELIGIBLE")):
			with self.subTest(reason=reason):
				self.profile.custom_floor_pin_roles = roles
				state = self.api().floor_pairing_readiness(self.profile, user=manager)
				self.assertEqual(state["blocking_reasons"], [reason])
				self.assertIs(state["ready"], False)
				self.assertIs(state["floor_roles_configured"], bool(roles))
				self.assertIs(state["manager_role_eligible"], False)
				self.assertIs(state["caller_is_manager"], True)
				self.assertIs(state["caller_can_enroll_self"], False)

	def test_tankhill_readiness_before_and_after_first_manager_pin(self):
		api = self.api()
		manager = self.frappe.session.user
		holders = [f"waiter{i}@example.test" for i in range(4)]
		self._floor_users([manager], holders)
		expected = {
			"ready": False, "policy_enabled": True, "profile_pairable": True,
			"floor_roles_configured": True, "manager_role_eligible": True,
			"manager_pin_count": 0, "staff_pin_count": 4,
			"caller_is_manager": True, "caller_can_enroll_self": True,
			"caller_has_floor_pin": False, "blocking_reasons": ["NO_MANAGER_PIN"],
		}
		self.assertEqual(api.floor_pairing_readiness(self.profile, user=manager), expected)
		self.refused("URY_FLOOR_PAIR_NO_MANAGER_PIN", Invalid, lambda: api.pair_device(self.profile.name, "A"))
		waiter = api.floor_pairing_readiness(self.profile, user=holders[0])
		self.assertIs(waiter["caller_is_manager"], False)
		self.assertIs(waiter["caller_can_enroll_self"], False)
		self.assertIs(waiter["caller_has_floor_pin"], True)
		holders.append(manager)
		expected.update(ready=True, manager_pin_count=1, caller_has_floor_pin=True, blocking_reasons=[])
		self.assertEqual(api.floor_pairing_readiness(self.profile), expected)
		api.pair_device(self.profile.name, "A")
		self.frappe.local.cookie_manager.set_cookie.assert_called_once()
		self.frappe.session.data = Doc(floor_auth_method="pin")
		self.assertIs(api.floor_pairing_readiness(self.profile)["caller_can_enroll_self"], False)

	def test_readiness_excludes_holders_who_cannot_unpair(self):
		api = self.api()
		managers = ["off-branch", "wrong-profile", "disabled", "system", "no-write"]
		self._floor_users(managers, managers)
		self.profile.applicable_for_users = [Doc(user=u) for u in managers if u != "wrong-profile"]
		self.frappe.db.exists.side_effect = lambda dt, filters: filters["user"] != "off-branch"
		self.frappe.db.get_value.side_effect = lambda dt, u, field: int(u != "disabled") if field == "enabled" else "digest"
		self.frappe.has_permission.side_effect = lambda *args, user=None: user != "no-write"
		self.frappe.get_roles.side_effect = lambda u: ["URY Manager", "System Manager"] if u == "system" else ["URY Manager"]
		state = api.floor_pairing_readiness(self.profile, user="off-branch")
		self.assertEqual(state["blocking_reasons"], ["NO_MANAGER_PIN"])
		self.assertEqual(state["manager_pin_count"], 0)
		self.assertIs(state["caller_can_enroll_self"], False)
		self.refused("URY_FLOOR_PAIR_NO_MANAGER_PIN", Invalid, lambda: api.pair_device(self.profile.name, "A"))

	def test_pin_session_refuses_admin_before_profile_lookup_or_side_effects(self):
		api = self.api()
		manager = self.frappe.session.user
		self._floor_users([manager], [manager, self.user])
		self.frappe.session.data = Doc(floor_auth_method="pin")
		for action, args in (
			(api.pair_device, (self.profile.name, "Tablet A")),
			(api.issue_pin, (self.user, self.profile.name)),
			(api.revoke_pin, (self.user, self.profile.name)),
			(api.pin_staff, (self.profile.name,)),
		):
			with self.subTest(action=action.__name__):
				self.refused("URY_FLOOR_ADMIN_REQUIRES_FULL_SIGNIN", Denied, lambda: action(*args))
		self.frappe.get_doc.assert_not_called()
		self.frappe.get_all.assert_not_called()
		self.frappe.db.set_value.assert_not_called()
		self.frappe.local.cookie_manager.set_cookie.assert_not_called()
		self.audit.assert_not_called()

	def test_full_signin_and_floor_sso_allow_floor_admin(self):
		api = self.api()
		manager = self.frappe.session.user
		self._floor_users([manager], [manager, self.user])
		for data in (Doc(), Doc(floor_auth_method="floor_sso")):
			with self.subTest(data=data):
				self.frappe.session.data = data
				self.assertIs(api._is_pin_session(), False)
				api.pair_device(self.profile.name, "Tablet A")
				self.assertTrue(api.pin_staff(self.profile.name))
				self.assertIn("pin", api.issue_pin(self.user, self.profile.name))
				self.assertTrue(api.revoke_pin(self.user, self.profile.name)["revoked"])

	def test_guest_manager_pin_unpair_is_exempt_from_admin_guard(self):
		api = self.manager_unpair_fixture()
		self.frappe.session.data = Doc(floor_auth_method="pin")
		api.unpair_device(expected_user="Guest", pin="0527")
		self.frappe.local.cookie_manager.set_cookie.assert_called_once()
		self.frappe.local.login_manager.login_as.assert_not_called()

	def test_pin_staff_sorts_self_then_managers_then_staff_with_stable_ties(self):
		manager = self.frappe.session.user
		names = {"bob": None, "peer": "Zora", "z": "Alex", "a": "alex", manager: "Zuri", "other": "mira"}
		self._floor_users([manager, "peer", "other"], names)
		self.frappe.utils.get_fullname.side_effect = names.get
		rows = self.api().pin_staff(self.profile.name)
		self.assertEqual([row["user"] for row in rows], [manager, "other", "peer", "a", "z", "bob"])
		for row in rows:
			self.assertIs(row["is_self"], row["user"] == manager)
			self.assertIs(row["is_manager"], row["user"] in (manager, "peer", "other"))
		self.assertIs(rows[0]["can_issue"], True)
		self.assertIs(rows[1]["can_issue"], False)

	def test_pair_device_requires_pos_profile_write(self):
		api = self.api()
		self.frappe.has_permission.side_effect = lambda *args, **kw: False
		self.refused("URY_FLOOR_PIN_NOT_PERMITTED", Denied, lambda: api.pair_device("Floor POS", "A"))
		self.frappe.local.cookie_manager.set_cookie.assert_not_called()

	def test_pair_device_refuses_pin_login_off_or_disabled_profile_as_validation(self):
		api = self.api()
		for field, value in (("custom_floor_pin_login", 0), ("disabled", 1)):
			with self.subTest(field=field):
				self.profile.update(custom_floor_pin_login=1, disabled=0)
				self.profile[field] = value
				self.refused("URY_FLOOR_PIN_LOGIN_DISABLED", Invalid, lambda: api.pair_device("Floor POS", "Floor tablet A"))
		self.frappe.local.cookie_manager.set_cookie.assert_not_called()

	def test_pair_device_checks_authorization_before_profile_state(self):
		api = self.api()
		self.frappe.has_permission.side_effect = lambda *args, **kw: False
		self.profile.custom_floor_pin_login = 0
		self.refused("URY_FLOOR_PIN_NOT_PERMITTED", Denied, lambda: api.pair_device("Floor POS", "A"))

	def test_pair_device_refuses_a_bad_label_as_input_not_authorization(self):
		api = self.api()
		for label in ("", "   ", "x" * 81, "Floor|A", "Floor\nA"):
			with self.subTest(label=label):
				self.refused("URY_FLOOR_TABLET_LABEL_INVALID", Invalid, lambda: api.pair_device("Floor POS", label))
		self.frappe.local.cookie_manager.set_cookie.assert_not_called()

	def test_pair_device_refuses_a_profile_name_the_cookie_cannot_carry(self):
		api = self.api()
		self.profile.name = "Floor|POS"
		self.refused("URY_FLOOR_PROFILE_NOT_PAIRABLE", Invalid, lambda: api.pair_device("Floor|POS", "Floor tablet A"))
		self.frappe.local.cookie_manager.set_cookie.assert_not_called()

	def test_pair_device_checks_authorization_before_the_label(self):
		api = self.api()
		self.frappe.has_permission.side_effect = lambda *args, **kw: False
		self.refused("URY_FLOOR_PIN_NOT_PERMITTED", Denied, lambda: api.pair_device("Floor POS", ""))

	def test_pair_device_sets_httponly_secure_strict_signed_cookie(self):
		self.pair()
		args, opts = self.frappe.local.cookie_manager.set_cookie.call_args
		self.assertEqual(args[0], "ury_floor_device")
		self.assertTrue(opts["httponly"])
		self.assertTrue(opts["secure"])
		self.assertEqual(opts["samesite"], "Strict")
		self.assertEqual(opts["max_age"], 400 * 86400)
		payload, signature = args[1].rsplit("|", 1)
		key = hmac.digest(b"site-key", b"ury-floor-device-v1", "sha256")
		self.assertEqual(signature, hmac.new(key, payload.encode(), hashlib.sha256).hexdigest())
		self.assertEqual(payload.split("|")[:2], ["v1", "Floor POS"])
		self.assertEqual(len(payload.split("|")[2]), 16)
		self.frappe.has_permission.assert_any_call("POS Profile", "write", self.profile)
		self.assertIn("manager@example.test", str(self.profile.add_comment.call_args))

	def test_pair_device_refuses_without_eligible_manager_pin_holder(self):
		api = self.api()
		manager = "manager@example.test"
		waiter = "waiter@example.test"

		# 1. No user holds a Floor PIN.
		self.profile.custom_floor_pin_roles = [Doc(role="URY Captain"), Doc(role="URY Manager")]
		self.frappe.get_all.side_effect = lambda dt, **kw: [] if dt == "User" else [Doc(name=self.profile.name)]
		self.refused("URY_FLOOR_PAIR_NO_MANAGER_PIN", Invalid, lambda: api.pair_device("Floor POS", "Tablet A"))

		# 2. Only waiters hold Floor PINs (0 managers).
		self.frappe.get_all.side_effect = lambda dt, **kw: [waiter] if dt == "User" else [Doc(name=self.profile.name)]
		self.frappe.get_roles.side_effect = lambda u=None: ["URY Captain"]
		self.frappe.has_permission.side_effect = lambda *args, user=None: user is None
		self.refused("URY_FLOOR_PAIR_NO_MANAGER_PIN", Invalid, lambda: api.pair_device("Floor POS", "Tablet A"))

		# 3. Manager holds a PIN, but URY Manager is not in custom_floor_pin_roles.
		self.profile.custom_floor_pin_roles = [Doc(role="URY Captain")]
		self.frappe.get_all.side_effect = lambda dt, **kw: [manager] if dt == "User" else [Doc(name=self.profile.name)]
		self.frappe.get_roles.side_effect = lambda u=None: ["URY Manager"]
		self.frappe.has_permission.side_effect = lambda *args, user=None: user in (None, manager)
		self.refused("URY_FLOOR_PAIR_NO_MANAGER_PIN", Invalid, lambda: api.pair_device("Floor POS", "Tablet A"))

		# 4. Manager holds a PIN and role is configured, but lacks POS Profile write permission.
		self.profile.custom_floor_pin_roles = [Doc(role="URY Captain"), Doc(role="URY Manager")]
		self.frappe.has_permission.side_effect = lambda *args, user=None: user is None
		self.refused("URY_FLOOR_PAIR_NO_MANAGER_PIN", Invalid, lambda: api.pair_device("Floor POS", "Tablet A"))

		# 5. Manager holds a PIN, has write, but is outside branch (URY User) or applicable_for_users.
		self.frappe.has_permission.side_effect = lambda *args, user=None: user in (None, manager)
		self.frappe.db.exists.side_effect = lambda dt, *args: dt != "URY User"
		self.refused("URY_FLOOR_PAIR_NO_MANAGER_PIN", Invalid, lambda: api.pair_device("Floor POS", "Tablet A"))
		self.frappe.db.exists.side_effect = None
		self.frappe.db.exists.return_value = True
		self.profile.applicable_for_users = [Doc(user="other@example.test")]
		self.refused("URY_FLOOR_PAIR_NO_MANAGER_PIN", Invalid, lambda: api.pair_device("Floor POS", "Tablet A"))
		self.profile.applicable_for_users = []

		# 6. Manager holds a PIN, but also holds System Manager (cannot use Floor PINs).
		self.frappe.get_roles.side_effect = lambda u=None: ["URY Manager", "System Manager"]
		self.refused("URY_FLOOR_PAIR_NO_MANAGER_PIN", Invalid, lambda: api.pair_device("Floor POS", "Tablet A"))

		# 7. Manager holds a PIN, but account is disabled.
		self.frappe.get_roles.side_effect = lambda u=None: ["URY Manager"]
		self.frappe.db.get_value.side_effect = lambda dt, flt, field=None, **kw: 0 if field == "enabled" else None
		self.refused("URY_FLOOR_PAIR_NO_MANAGER_PIN", Invalid, lambda: api.pair_device("Floor POS", "Tablet A"))

		self.frappe.local.cookie_manager.set_cookie.assert_not_called()

	def test_pair_device_succeeds_once_active_eligible_manager_holds_floor_pin(self):
		api = self.api()
		manager = "manager@example.test"
		self.profile.custom_floor_pin_roles = [Doc(role="URY Captain"), Doc(role="URY Manager")]
		captured_kwargs = {}

		def get_all(dt, **kw):
			if dt == "User":
				captured_kwargs.update(kw)
				return [self.user, manager]
			return [Doc(name=self.profile.name)]

		self.frappe.get_all.side_effect = get_all
		self.frappe.get_roles.side_effect = lambda u=None: ["URY Manager"] if u == manager else ["URY Captain"]
		self.frappe.has_permission.side_effect = lambda *args, user=None: user in (None, manager)
		self.frappe.db.get_value.side_effect = lambda dt, flt, field=None, **kw: 1 if field == "enabled" else None

		api.pair_device("Floor POS", "Tablet A")
		self.frappe.local.cookie_manager.set_cookie.assert_called_once()
		self.assertEqual(captured_kwargs.get("filters"), {"enabled": 1, "custom_floor_pin_hash": ["is", "set"]})
		self.assertEqual(captured_kwargs.get("pluck"), "name")
		self.assertEqual(captured_kwargs.get("limit_page_length"), 0)

	def test_ury_1_error_messages_translated_in_all_four_locales(self):
		expected_messages = {
			"At least one active manager must enroll a Floor PIN for this outlet before pairing a tablet.",
			"Sign in again with MAX\\MUS to confirm your identity on this tablet.",
			"Your MAX\\MUS sign-in is too old for this floor tablet. Sign in again.",
			"System Manager and Administrator accounts cannot sign in on a paired floor tablet. Use an unpaired workstation.",
			"Floor tablet sessions cannot access Desk. Sign in on an unpaired workstation.",
		}
		translations_dir = ROOT / "ury/translations"
		for lang in ("en", "ar", "es", "fr"):
			with self.subTest(lang=lang):
				with (translations_dir / f"{lang}.csv").open(encoding="utf-8", newline="") as handle:
					catalog = {row[0]: row[1] for row in csv.reader(handle) if len(row) >= 2}
				missing = expected_messages - catalog.keys()
				self.assertEqual(missing, set(), f"Missing URY-1 strings in {lang}.csv: {missing}")
				for msg in expected_messages:
					self.assertTrue(catalog[msg].strip(), f"Blank translation in {lang}.csv for {msg}")
					self.assertNotRegex(catalog[msg], r"(?i)\b(?:ury|huf|kamra|simphony)\b|URY_")

	def test_full_profile_reports_floor_pin_availability(self):
		from ury.ury_pos import api

		# Keep the site-less floor PIN module local to this test.
		self.enterContext(patch.dict(sys.modules, {"ury.ury_pos.floor_pin": self.api()}))
		self.frappe.utils.flt.side_effect = lambda value: float(value or 0)
		self.frappe.utils.cint.side_effect = lambda value: int(value or 0)

		self.enterContext(patch.object(api, "frappe", self.frappe))
		self.enterContext(patch.object(api, "getBranch", return_value=self.profile.branch))
		self.enterContext(patch.object(api, "_profile_business_date_meta", return_value={}))
		self.profile.update(role_allowed_for_billing=[], role_restricted_for_table_order=[],
			transfer_role_permissions=[], applicable_for_users=[])
		for enabled, central, disabled, expected in (
			(1, 0, 0, True), (0, 0, 0, False), (1, 1, 0, True), (1, 0, 1, False),
		):
			with self.subTest(enabled=enabled, central=central, disabled=disabled):
				self.profile.update(custom_floor_pin_login=enabled, disabled=disabled)
				self.frappe.get_system_settings.return_value = central
				result = api.getPosProfileFull(self.profile.name)
				self.assertIs(result.get("floor_pin_login"), expected)

		for method in (None, "pin", "floor_sso"):
			with self.subTest(method=method):
				self.frappe.session.data = Doc(floor_auth_method=method)
				result = api.getPosProfileFull(self.profile.name)
				self.assertIs(result.get("is_pin_session"), method == "pin")

	def test_get_floor_pad_is_paired_and_till_open_with_no_providers(self):
		self.frappe.get_all.return_value = []
		api = self.pair()
		self.assertEqual(api.get_floor_pad(), {"paired": True, "has_paired_cookie": True, "floor_pin_login": True, "till_open": True, "social_logins": []})
		self.frappe.db.exists.side_effect = lambda dt, filters: dt != "POS Opening Entry"
		self.assertEqual(api.get_floor_pad(), {"paired": True, "has_paired_cookie": True, "floor_pin_login": True, "till_open": False, "social_logins": []})
		self.frappe.request.cookies.clear()
		self.assertEqual(api.get_floor_pad(), {"paired": False, "has_paired_cookie": False, "floor_pin_login": False, "till_open": False, "social_logins": []})

	def test_policy_change_keeps_cookie_visible_for_unpair_only(self):
		api = self.pair()
		for central in (False, True):
			with self.subTest(central=central, pin_login=0):
				self.profile.custom_floor_pin_login = 0
				self.frappe.get_system_settings.return_value = int(central)
				pad = api.get_floor_pad()
				self.assertIs(pad["paired"], False)
				self.assertIs(pad["floor_pin_login"], False)
				self.assertIs(pad.get("has_paired_cookie"), True)
		self.profile.custom_floor_pin_login = 1
		self.frappe.get_system_settings.return_value = 1
		pad = api.get_floor_pad()
		self.assertIs(pad["paired"], True)
		self.assertIs(pad["floor_pin_login"], True)
		self.assertIs(pad.get("has_paired_cookie"), True)

	def test_floor_pin_deletes_idp_logout_url_and_omits_it_from_floor_pad(self):
		api = self.api()
		self.assertFalse(hasattr(api, "_idp_logout_url"))
		self.frappe.db.get_value.side_effect = lambda dt, filters, fields: (
			("https://id.test/realms/staff/", "floor client")
			if dt == "Social Login Key" and filters == {"name": "maximus", "enable_social_login": 1}
			else None)
		self.assertNotIn("idp_logout_url", api.get_floor_pad())

	def test_invalid_provider_urls_are_rejected(self):
		api = self.api()
		for url in [
			"javascript:alert(1);//", "http://id.test",
			"https://user:pass@host", "https://evil.com\\@good.com",
			"https:///realm", "https://[broken",
			"https://192.0.2.999",
			"https://id.test/#", "https://id.test/?",
			"https://id.example:0", "https://id.example:6679",
			"https://id.example:6000", "https://id.test:99999", "https://bad_label.test",
			"https://-id.test", "https://id..test",
			"https://id.test/has space", "https://id.test/\x00",
		]:
			with self.subTest(url=url):
				self.assertIsNone(api.https_provider_url(url, allow_query=False))

	def test_valid_provider_hosts(self):
		api = self.api()
		for host in ("192.0.2.1", "[2001:db8::1]:8443", "tenant-1.id.test", "id.example:443", "bücher.example"):
			with self.subTest(host=host):
				self.assertIsNotNone(api.https_provider_url(f"https://{host}/realm"))

	def test_pad_lists_labels_without_minting_authorizations(self):
		api = self.pair()
		oauth = MagicMock()
		self.frappe.get_all.return_value = [Doc(name="company", provider_name="Company ID"), Doc(name="other")]
		with patch.dict(sys.modules, {"frappe.utils.oauth": oauth}):
			self.assertEqual(api.get_floor_pad()["social_logins"], [])
			self.frappe.request.cookies.clear()
			self.assertEqual(api.get_floor_pad()["social_logins"], [
				{"name": "company", "provider_name": "Company ID"}, {"name": "other", "provider_name": "other"}])
			oauth.get_oauth2_authorize_url.assert_not_called()

	def test_privileged_roles_must_be_explicit(self):
		api = self.pair()
		self.frappe.get_roles.return_value = ["URY Captain", "URY Manager"]
		for stay, writer in [(["URY Manager"], False), ([], True), (["URY Manager", "Supervisor"], False)]:
			with self.subTest(stay=stay, writer=writer):
				self.profile.custom_floor_stay_signed_in_roles = [Doc(role=r) for r in stay]
				self.frappe.get_roles.return_value = ["URY Captain", "URY Manager", "Supervisor"]
				self.profile.custom_floor_pin_roles = [Doc(role="URY Captain")]
				if len(stay) == 2:
					self.profile.custom_floor_pin_roles.append(Doc(role="URY Manager"))
				self.frappe.has_permission.side_effect = lambda *a, user=None: user is None or writer
				self.refused("URY_FLOOR_PIN_TARGET_INELIGIBLE", Invalid, lambda: api.issue_pin(self.user, self.profile.name))
				self.refused("URY_FLOOR_PIN_REFUSED", Unauthenticated, self.sign_in)

	def test_profile_writer_issuance_requires_self_or_system_manager(self):
		api = self.api()
		self.profile.custom_floor_pin_roles = [Doc(role="URY Manager")]
		self.profile.custom_floor_stay_signed_in_roles = []
		self.frappe.has_permission.side_effect = lambda *a, **kw: True
		for issuer_roles in (["URY Manager"], ["System Manager"]):
			self.frappe.get_roles.side_effect = lambda user=None: ["URY Manager"] if user else issuer_roles
			if "System Manager" in issuer_roles:
				self.assertIn("pin", api.issue_pin(self.user, self.profile.name))
			else:
				self.refused("URY_FLOOR_PIN_TARGET_INELIGIBLE", Denied, lambda: api.issue_pin(self.user, self.profile.name))
				self.frappe.db.set_value.assert_not_called()

	def test_peer_cannot_issue_pin_to_stay_role_without_profile_write(self):
		api = self.api()
		self.profile.custom_floor_pin_roles = [Doc(role="Shift Lead")]
		self.profile.custom_floor_stay_signed_in_roles = [Doc(role="Shift Lead")]
		self.frappe.get_roles.side_effect = lambda user=None: ["Shift Lead"] if user == self.user else ["URY Manager"]
		self.refused("URY_FLOOR_PIN_TARGET_INELIGIBLE", Denied, lambda: api.issue_pin(self.user, self.profile.name))
		self.frappe.db.set_value.assert_not_called()

	def test_fixture_explains_manager_enrolment(self):
		help_text = self.fields()["POS Profile-custom_floor_pin_roles"]["description"]
		for phrase in ("explicit", "own PIN", "System Manager"):
			self.assertIn(phrase, help_text)

	def test_floor_social_hooks_are_registered(self):
		from ury import hooks
		self.assertIn("ury.ury_pos.floor_pin.check_social_callback_context", hooks.before_request)
		self.assertIn("ury.ury_pos.floor_pin.validate_floor_sso_login", hooks.on_social_login)

	def test_paired_tablet_refuses_native_and_pos_social_login(self):
		api = self.pair()
		self.frappe.form_dict["state"] = "abc"
		self.frappe.cache.delete.return_value = 1
		for meta in (None, {"provider": "id", "paired": True, "started_at": 1000}):
			with self.subTest(meta=meta):
				self.frappe.cache.get_value.return_value = meta
				self.refused("URY_FLOOR_SSO_PAIRED_FORBIDDEN", Unauthenticated,
					lambda: api.validate_floor_sso_login(self.user, "id", {"auth_time": 1000}))

	def test_callback_validates_provider_and_atomically_consumes_workstation_attempt(self):
		api = self.api()
		self.frappe.form_dict["state"] = "abc"
		cache = self.frappe.cache
		cache.make_key.side_effect = lambda key: key
		for provider, deleted, paired in [("other", 1, False), ("id", 0, False), ("id", 1, True)]:
			with self.subTest(provider=provider, deleted=deleted, paired=paired):
				cache.get_value.return_value = {"provider": "id", "paired": paired, "started_at": 1000}
				cache.delete.return_value = deleted
				with self.assertRaises(Unauthenticated):
					api.validate_floor_sso_login(self.user, provider, {"auth_time": 1000})
				cache.delete.assert_called_with("ury_floor_sso_state:abc")

	def test_login_context_hides_providers_only_while_paired(self):
		from ury import hooks
		api = self.pair()
		self.assertIn("ury.ury_pos.floor_pin.restrict_floor_login_context",
			getattr(hooks, "update_website_context", []))
		providers = [{"name": "maximus"}]
		for paired in (True, False):
			with self.subTest(paired=paired):
				if not paired:
					self.frappe.request.cookies.clear()
				context = {"provider_logins": providers.copy(), "social_login": True}
				api.restrict_floor_login_context(context)
				self.assertEqual(context["provider_logins"], [] if paired else providers)
				self.assertEqual(context["social_login"], not paired)

	def test_unpair_checks_exact_profile_expires_cookie_and_audits(self):
		api = self.pair()
		self.frappe.has_permission.reset_mock()
		api.unpair_device()
		self.frappe.has_permission.assert_called_with("POS Profile", "write", self.profile)
		self.frappe.local.cookie_manager.set_cookie.assert_called_with(
			"ury_floor_device", "", max_age=0, httponly=True, secure=True, samesite="Strict")
		self.assertIn("Floor tablet A", self.profile.add_comment.call_args.args[1])
		self.assertIn(self.frappe.session.user, self.audit.call_args.args[0])

	def test_disabled_floor_pin_unpair_refuses_guest_and_other_profile_writer(self):
		api = self.pair()
		self.profile.custom_floor_pin_login = 0
		self.frappe.local.cookie_manager.set_cookie.reset_mock()
		self.frappe.has_permission.side_effect = lambda dt, permission, doc: doc == "Other POS"
		for user in ("Guest", self.user):
			with self.subTest(user=user):
				self.frappe.session.user = user
				self.refused("URY_FLOOR_PIN_NOT_PERMITTED", Denied, api.unpair_device)
				self.frappe.local.cookie_manager.set_cookie.assert_not_called()
				self.frappe.local.login_manager.logout.assert_not_called()

	def test_revoked_cookie_requires_a_writable_profile(self):
		api = self.pair()
		self.profile.custom_floor_device_epoch = 1
		self.frappe.get_list.return_value = [self.profile.name]
		self.frappe.local.cookie_manager.set_cookie.reset_mock()
		self.frappe.has_permission.side_effect = lambda *args: False
		with self.assertRaises(Denied):
			api.unpair_device()
		self.frappe.local.cookie_manager.set_cookie.assert_not_called()
		self.frappe.has_permission.side_effect = lambda *args: True
		api.unpair_device()
		self.frappe.has_permission.assert_called_with("POS Profile", "write", self.profile.name)
		self.assertEqual(self.frappe.local.cookie_manager.set_cookie.call_args.kwargs["max_age"], 0)
		self.audit.assert_called_once()

	def test_is_guest_session_reflects_server_identity(self):
		api = self.api()
		for user in ("Guest", self.user):
			self.frappe.session.user = user
			self.assertIs(api.is_guest_session(), user == "Guest")

	def manager_unpair_fixture(self):
		api = self.pair()
		self.frappe.session.user = "Guest"
		self.frappe.get_roles.return_value = ["URY Manager"]
		self.profile.custom_floor_pin_roles.append(Doc(role="URY Manager"))
		self.frappe.has_permission.side_effect = lambda *args, **kwargs: True
		self.frappe.local.cookie_manager.set_cookie.reset_mock()
		return api

	def test_unpair_checks_manager_write_as_pin_owner_on_paired_profile(self):
		api = self.manager_unpair_fixture()
		self.frappe.has_permission.side_effect = lambda *args, user=None: False
		with self.assertRaises(Unauthenticated):
			api.unpair_device(pin="0527")
		self.frappe.has_permission.assert_called_with("POS Profile", "write", self.profile, user=self.user)
		self.frappe.local.cookie_manager.set_cookie.assert_not_called()

	def test_unpair_refuses_stay_role_writer_without_manager_role(self):
		api = self.manager_unpair_fixture()
		self.frappe.get_roles.return_value = ["Supervisor"]
		self.profile.custom_floor_pin_roles.append(Doc(role="Supervisor"))
		self.profile.custom_floor_stay_signed_in_roles.append(Doc(role="Supervisor"))
		with self.assertRaises(Unauthenticated):
			api.unpair_device(pin="0527")
		self.frappe.local.cookie_manager.set_cookie.assert_not_called()

	def test_unpair_refuses_manager_outside_branch_or_profile_scope(self):
		api = self.manager_unpair_fixture()
		for missing in ("branch", "profile"):
			with self.subTest(missing=missing):
				self.frappe.db.exists.side_effect = lambda dt, *args: dt != "URY User" or missing != "branch"
				self.profile.applicable_for_users = [Doc(user="other")] if missing == "profile" else []
				with self.assertRaises(Unauthenticated):
					api.unpair_device(pin="0527")
				self.frappe.local.cookie_manager.set_cookie.assert_not_called()

	def test_refused_unpair_locks_both_operations_on_this_device(self):
		api = self.manager_unpair_fixture()
		for _ in range(5):
			self.refused("URY_FLOOR_PIN_REFUSED", Unauthenticated, lambda: api.unpair_device(pin="bad"))
		self.refused("URY_FLOOR_PIN_LOCKED", Unauthenticated, self.sign_in)
		self.refused("URY_FLOOR_PIN_LOCKED", Unauthenticated, lambda: api.unpair_device(pin="0527"))
		self.frappe.local.cookie_manager.set_cookie.assert_not_called()
		self.assertIn(("_unpair_device", {"limit": 10, "seconds": 60}), self.limited_calls)

	def test_manager_pin_unpairs_only_this_browser_and_restores_providers(self):
		api = self.pair()
		self.frappe.session.user = "Guest"
		self.frappe.get_roles.return_value = ["URY Manager"]
		self.profile.custom_floor_pin_roles.append(Doc(role="URY Manager"))
		self.frappe.has_permission.side_effect = lambda *args, **kwargs: True
		self.frappe.db.exists.side_effect = lambda dt, *args: dt != "POS Opening Entry"
		self.frappe.form_dict["pin"] = "0527"
		self.frappe.request.cookies["__Host-ury-social-cookie-check"] = "1"
		self.frappe.get_all.return_value = [Doc(name="maximus", provider_name="Maximus")]
		def expire(key, value, **options):
			self.assertEqual((value, options), ("", dict(max_age=0, httponly=True, secure=True, samesite="Strict")))
			self.frappe.request.cookies.pop(key)
		self.frappe.local.cookie_manager.set_cookie.side_effect = expire
		self.assertEqual(api.get_floor_pad()["social_logins"], [])
		api.unpair_device(expected_user="Guest", pin="0527")
		self.assertEqual(self.frappe.request.cookies, {})
		self.assertNotIn("pin", self.frappe.form_dict)
		self.frappe.local.login_manager.login_as.assert_not_called()
		self.assertIn(self.user, self.audit.call_args.args[0])
		self.assertEqual(api.get_floor_pad()["social_logins"][0]["name"], "maximus")
		context = {"provider_logins": ["maximus"], "social_login": True}
		api.restrict_floor_login_context(context)
		self.assertEqual(context["provider_logins"], ["maximus"])
		self.assertIn("Floor tablet unpaired", self.audit.call_args.args[0])
		api.unpair_device(expected_user="Guest")
		self.audit.assert_called_once()

	def test_unpair_refuses_if_guest_form_now_shares_an_authenticated_cookie(self):
		api = self.pair()
		self.frappe.local.cookie_manager.set_cookie.reset_mock()
		with self.assertRaises(Denied):
			api.unpair_device(expected_user="Guest")
		self.frappe.local.cookie_manager.set_cookie.assert_not_called()

	def test_unpair_ends_signed_in_session_and_records_device_audit(self):
		api = self.pair()
		self.profile.add_comment.reset_mock()
		api.unpair_device(expected_user=self.frappe.session.user)
		self.frappe.local.login_manager.logout.assert_called_once()
		self.profile.add_comment.assert_called_once()
		self.audit.assert_called_once()
		self.assertIn("Floor tablet A", self.audit.call_args.args[0])

	def test_guest_cannot_unpair_with_staff_pin_or_without_a_pin(self):
		api = self.pair()
		self.frappe.session.user = "Guest"
		self.frappe.local.cookie_manager.set_cookie.reset_mock()
		for pin in (None, "0527"):
			with self.assertRaises(Unauthenticated):
				api.unpair_device(expected_user="Guest", pin=pin)
		self.frappe.local.cookie_manager.set_cookie.assert_not_called()
		self.frappe.local.login_manager.login_as.assert_not_called()

	def test_guest_cannot_unpair_a_revoked_device(self):
		api = self.pair()
		self.profile.custom_floor_device_epoch = 1
		self.frappe.session.user = "Guest"
		with self.assertRaises(Denied):
			api.unpair_device(expected_user="Guest")

	def test_signed_in_nonwriter_cannot_unpair(self):
		api = self.pair()
		self.frappe.has_permission.side_effect = lambda *args, **kwargs: False
		with self.assertRaises(Denied):
			api.unpair_device()
		self.frappe.local.login_manager.logout.assert_not_called()

	def test_unpair_without_cookie_changes_nothing_for_writer(self):
		self.frappe.get_list.return_value = ["Floor POS"]
		self.api().unpair_device()
		self.audit.assert_not_called()
		self.profile.add_comment.assert_not_called()
		self.frappe.local.cookie_manager.set_cookie.assert_not_called()

	def test_personal_social_login_does_not_require_auth_time_but_keeps_callback_identity(self):
		api = self.api()
		self.frappe.session.data = Doc()
		self.frappe.form_dict["state"] = "personal"
		self.frappe.cache.get_value.return_value = {"provider": "company", "paired": False, "started_at": 1000}
		self.frappe.cache.delete.return_value = 1
		api.validate_floor_sso_login(self.user, "company", {})
		self.frappe.session.user = self.user
		api.record_floor_social_session()
		pad = api.get_floor_pad()
		self.assertEqual(pad["social_provider"], "company")
		self.assertEqual((pad["sso_state"], pad["sso_user"], pad["auth_method"]),
			("personal", self.user, "social_unverified"))
		self.frappe.local.session_obj.update.assert_called_once_with(force=True)

	def test_native_social_session_without_floor_state_is_marked_unverified(self):
		api = self.api()
		self.frappe.session.data = Doc()
		self.frappe.cache.get_value.return_value = None
		self.frappe.form_dict["state"] = "native"
		api.validate_floor_sso_login(self.user, "id", {})
		api.record_floor_social_session()
		self.assertEqual(api.get_floor_pad()["social_provider"], "id")
		self.assertEqual(self.frappe.session.data.floor_auth_method, "social_unverified")

	def test_configured_manager_can_issue_and_sign_in_with_issued_pin(self):
		api = self.pair()
		self.profile.custom_floor_pin_roles = [Doc(role="URY Manager")]
		self.frappe.get_roles.return_value = ["URY Manager"]
		self.frappe.has_permission.side_effect = lambda *a, **kw: True
		self.frappe.session.user = self.user
		pin = api.issue_pin(self.user, self.profile.name)["pin"]
		digest = self.frappe.db.set_value.call_args.args[3]
		def lookup(_doctype, filters, field):
			if isinstance(filters, dict):
				return self.user if filters == {"custom_floor_pin_hash": digest, "enabled": 1} else None
			return int(field == "enabled")
		self.frappe.db.get_value.side_effect = lookup
		self.assertEqual(self.sign_in(pin)["user"], self.user)
		self.assertEqual(self.frappe.local.login_manager.login_as.call_args.args, (self.user,))

	def test_administrator_cannot_use_an_existing_pin(self):
		self.pair()
		self.user = "Administrator"
		self.refused("URY_FLOOR_PIN_REFUSED", Unauthenticated, self.sign_in)

	def test_selected_outlet_enforces_applicable_users_for_writers_too(self):
		api = self.pair()
		other = Doc(self.profile, name="Other")
		profiles = {p.name: p for p in (other, self.profile)}
		self.frappe.get_doc.side_effect = lambda dt, name: profiles[name]
		self.frappe.get_all.side_effect = lambda dt, **kw: [self.user] if dt == "User" else list(profiles.values())
		for writer in (False, True):
			with self.subTest(writer=writer):
				self.profile.applicable_for_users = [Doc(user=self.user if writer else "another")]
				self.frappe.has_permission.side_effect = lambda dt, mode, doc, user=None: user is None or (writer and doc is self.profile)
				rows = api.pin_staff(self.profile.name)
				self.assertEqual([row["user"] for row in rows], [self.user] if writer else [])
				if writer:
					self.assertFalse(rows[0]["can_issue"])
					continue
				self.assertEqual(api.pin_staff(other.name)[0]["user"], self.user)
				self.refused("URY_FLOOR_PIN_TARGET_INELIGIBLE", Invalid, lambda: api.issue_pin(self.user, self.profile.name))
				self.refused("URY_FLOOR_PIN_REFUSED", Unauthenticated, self.sign_in)
		self.frappe.db.set_value.assert_not_called()

	def test_revoke_denies_unmanaged_outlet_and_out_of_scope_target(self):
		api = self.api()
		self.profile.disabled = 1
		self.frappe.has_permission.side_effect = lambda *a, **kw: False
		self.refused("URY_FLOOR_PIN_NOT_PERMITTED", Denied, lambda: api.revoke_pin(self.user, self.profile.name))
		self.profile.disabled = 0
		self.frappe.has_permission.side_effect = lambda *a, user=None: user is None
		self.frappe.db.exists.return_value = False
		self.refused("URY_FLOOR_PIN_TARGET_INELIGIBLE", Invalid, lambda: api.revoke_pin(self.user, self.profile.name))
		self.frappe.db.set_value.assert_not_called()

	def test_revoke_still_clears_in_scope_pin_after_disabling_or_promotion(self):
		self.profile.applicable_for_users = [Doc(user=self.user)]
		for enabled, writer in [(0, False), (1, True)]:
			with self.subTest(enabled=enabled, writer=writer):
				self.frappe.db.get_value.side_effect = lambda *args: enabled
				self.frappe.has_permission.side_effect = lambda *args, user=None: user is None or writer
				self.api().revoke_pin(self.user, self.profile.name)
				self.frappe.db.set_value.assert_called_with("User", self.user, "custom_floor_pin_hash", None, update_modified=False)

	def test_revoke_denies_branch_member_outside_applicable_users(self):
		self.profile.applicable_for_users = [Doc(user="someone-else")]
		self.refused("URY_FLOOR_PIN_TARGET_INELIGIBLE", Invalid, lambda: self.api().revoke_pin(self.user, self.profile.name))
		self.frappe.db.set_value.assert_not_called()

	def test_revoke_is_idempotent_and_audited(self):
		api = self.api()
		for _ in range(2):
			self.assertEqual(api.revoke_pin(self.user, self.profile.name), {"revoked": True, "user": self.user})
		args = self.frappe.db.set_value.call_args.args
		self.assertEqual(args[:3], ("User", self.user, "custom_floor_pin_hash"))
		self.assertIsNone(args[3])
		self.assertIn(self.user, str(self.audit.call_args))

	# Manager screens

	def test_issue_pin_requires_pos_profile_write(self):
		self.frappe.has_permission.side_effect = lambda *args, **kw: False
		self.refused("URY_FLOOR_PIN_NOT_PERMITTED", Denied, lambda: self.api().issue_pin(self.user, self.profile.name))
		self.frappe.db.set_value.assert_not_called()

	def test_pin_staff_requires_pos_profile_write(self):
		self.frappe.has_permission.side_effect = lambda *args, **kw: False
		self.refused("URY_FLOOR_PIN_NOT_PERMITTED", Denied, lambda: self.api().pin_staff(self.profile.name))
		self.frappe.db.get_value.assert_not_called()

	def test_pin_staff_lists_only_enabled_eligible_branch_users_with_full_name(self):
		users = [
			"waiter@example.test", "second-waiter@example.test", "disabled@example.test",
			"off-branch@example.test", "manager@example.test", "system@example.test",
		]
		self.frappe.get_all.side_effect = [users]
		roles = {
			"waiter@example.test": ["URY Captain"],
			"second-waiter@example.test": ["URY Captain"],
			"disabled@example.test": ["URY Captain"],
			"off-branch@example.test": ["URY Captain"],
			"manager@example.test": ["URY Captain", "URY Manager"],
			"system@example.test": ["URY Captain", "System Manager"],
		}
		full_names = {
			"waiter@example.test": "Amina Waiter",
			"second-waiter@example.test": "Brian Waiter",
		}
		self.frappe.get_roles.side_effect = roles.__getitem__
		self.frappe.utils.get_fullname.side_effect = full_names.__getitem__

		def get_value(doctype, user, field=None, **_kwargs):
			if field == "enabled":
				return user != "disabled@example.test"
			if field == "custom_floor_pin_hash":
				return "digest-for-amina" if user == "waiter@example.test" else None
			return 1

		self.frappe.db.get_value.side_effect = get_value
		self.frappe.db.exists.side_effect = lambda doctype, filters: (
			doctype != "URY User" or filters.get("user") in {"waiter@example.test", "second-waiter@example.test"}
		)

		result = self.api().pin_staff(self.profile.name)

		self.assertEqual(result, [
			{"user": "waiter@example.test", "full_name": "Amina Waiter", "has_pin": True, "can_issue": True,
			 "is_self": False, "is_manager": False},
			{"user": "second-waiter@example.test", "full_name": "Brian Waiter", "has_pin": False, "can_issue": True,
			 "is_self": False, "is_manager": False},
		])

	def test_pin_staff_includes_disabled_branch_member_only_with_a_stored_pin(self):
		self.frappe.get_all.side_effect = lambda dt, filters=None, **kw: [] if (filters or {}).get("enabled") else [self.user]
		self.frappe.db.get_value.side_effect = lambda dt, user, field: 0 if field == "enabled" else "digest"
		self.assertEqual(self.api().pin_staff(self.profile.name), [
			{"user": self.user, "full_name": "Waiter", "can_issue": False, "has_pin": True,
			 "is_self": False, "is_manager": False},
		])

	def test_pin_staff_has_pin_flag_never_returns_hash(self):
		digest = "digest-for-amina"
		self.frappe.get_all.side_effect = [[self.user]]
		self.frappe.utils.get_fullname.return_value = "Amina Waiter"
		self.frappe.db.get_value.side_effect = lambda _doctype, _user, field=None, **_kwargs: (
			digest if field == "custom_floor_pin_hash" else 1
		)
		self.frappe.db.exists.return_value = True

		result = self.api().pin_staff(self.profile.name)

		self.assertTrue(result[0]["has_pin"])
		self.assertNotIn(digest, json.dumps(result))

	def test_issue_pin_refuses_target_outside_branch_or_without_floor_role(self):
		api = self.api()
		self.frappe.db.exists.return_value = False
		self.refused("URY_FLOOR_PIN_TARGET_INELIGIBLE", Invalid, lambda: api.issue_pin(self.user, self.profile.name))
		self.frappe.db.exists.return_value = True
		self.frappe.get_roles.return_value = ["Kitchen User"]
		self.refused("URY_FLOOR_PIN_TARGET_INELIGIBLE", Invalid, lambda: api.issue_pin(self.user, self.profile.name))
		self.frappe.db.set_value.assert_not_called()

	def test_issue_pin_refuses_unconfigured_manager_and_system_manager(self):
		for roles in (["URY Manager"], ["URY Captain", "System Manager"]):
			self.frappe.get_roles.return_value = roles
			self.refused("URY_FLOOR_PIN_TARGET_INELIGIBLE", Invalid, lambda: self.api().issue_pin(self.user, self.profile.name))
		self.refused("URY_FLOOR_PIN_TARGET_INELIGIBLE", Invalid, lambda: self.api().issue_pin("Administrator", self.profile.name))
		self.frappe.db.set_value.assert_not_called()

	def test_issue_pin_refuses_a_disabled_target_user(self):
		self.frappe.db.get_value.side_effect = lambda dt, filters, field=None, **kw: 0 if field == "enabled" else None
		self.refused("URY_FLOOR_PIN_TARGET_INELIGIBLE", Invalid, lambda: self.api().issue_pin(self.user, self.profile.name))
		self.frappe.db.set_value.assert_not_called()

	def test_manager_endpoints_refuse_when_no_profile_has_pin_login_on_as_validation(self):
		for field, value in (("custom_floor_pin_login", 0), ("disabled", 1)):
			with self.subTest(field=field):
				self.profile.update(custom_floor_pin_login=1, disabled=0)
				self.profile[field] = value
				self.refused("URY_FLOOR_PIN_LOGIN_DISABLED", Invalid, lambda: self.api().issue_pin(self.user, self.profile.name))
				self.refused("URY_FLOOR_PIN_LOGIN_DISABLED", Invalid, lambda: self.api().pin_staff(self.profile.name))
		self.frappe.db.set_value.assert_not_called()

	def test_manager_endpoints_check_authorization_before_profile_state(self):
		self.frappe.has_permission.side_effect = lambda *args, **kw: False
		self.profile.custom_floor_pin_login = 0
		self.refused("URY_FLOOR_PIN_NOT_PERMITTED", Denied, lambda: self.api().issue_pin(self.user, self.profile.name))
		self.refused("URY_FLOOR_PIN_NOT_PERMITTED", Denied, lambda: self.api().pin_staff(self.profile.name))

	def test_manager_endpoints_require_write_on_the_enabled_profile_itself(self):
		# Doctype-level write alone is not enough: the PIN-enabled profile must be writable.
		self.frappe.has_permission.side_effect = lambda doctype, ptype="read", doc=None, **kw: doc is None
		self.refused("URY_FLOOR_PIN_NOT_PERMITTED", Denied, lambda: self.api().issue_pin(self.user, self.profile.name))
		self.refused("URY_FLOOR_PIN_NOT_PERMITTED", Denied, lambda: self.api().pin_staff(self.profile.name))
		self.frappe.db.set_value.assert_not_called()

	def test_issue_pin_returns_four_digits_and_stores_only_hmac(self):
		api = self.api()
		with patch.object(api.secrets, "randbelow", return_value=7):
			result = api.issue_pin(self.user, self.profile.name)
		self.assertEqual(result, {"pin": "0007"})
		args, kwargs = self.frappe.db.set_value.call_args
		self.assertEqual(args[:3], ("User", self.user, "custom_floor_pin_hash"))
		self.assertEqual(len(args[3]), 64)
		self.assertEqual(kwargs, {"update_modified": False})

	def test_issue_pin_retries_on_unique_collision_then_refuses_with_its_own_id(self):
		api = self.api()
		self.frappe.db.set_value.side_effect = [UniqueCollision(), None]
		with patch.object(api.secrets, "randbelow", side_effect=[7, 8]):
			self.assertEqual(api.issue_pin(self.user, self.profile.name), {"pin": "0008"})
		self.assertEqual(self.frappe.db.set_value.call_count, 2)
		self.frappe.db.set_value.side_effect = UniqueCollision()
		self.frappe.db.set_value.reset_mock()
		# Running out of free PINs is not an authorization denial.
		self.refused("URY_FLOOR_PIN_ISSUE_EXHAUSTED", Invalid, lambda: api.issue_pin(self.user, self.profile.name))
		self.assertEqual(self.frappe.db.set_value.call_count, 20)

	def test_issue_pin_replaces_previous_pin(self):
		api = self.api()
		with patch.object(api.secrets, "randbelow", side_effect=[7, 8]):
			api.issue_pin(self.user, self.profile.name)
			api.issue_pin(self.user, self.profile.name)
		writes = self.frappe.db.set_value.call_args_list
		self.assertEqual(writes[0].args[:3], writes[1].args[:3])
		self.assertNotEqual(writes[0].args[3], writes[1].args[3])

	def test_issue_pin_does_not_reissue_the_previous_pin(self):
		api = self.api()
		key = hmac.digest(b"site-key", b"ury-floor-pin-v1", "sha256")
		previous = hmac.new(key, b"0007", hashlib.sha256).hexdigest()
		self.frappe.db.get_value.side_effect = lambda dt, user, field=None, **kw: (
			previous if field == "custom_floor_pin_hash" else 1)
		with patch.object(api.secrets, "randbelow", side_effect=[7, 8]):
			self.assertEqual(api.issue_pin(self.user, self.profile.name), {"pin": "0008"})
		self.assertEqual(self.frappe.db.set_value.call_count, 1)

	def test_issue_pin_retries_native_database_unique_violation(self):
		# db.set_value bypasses Document's UniqueValidationError translation.
		api = self.api()
		collision = RuntimeError(1062, "Duplicate unique hash")
		self.frappe.db.is_unique_key_violation.side_effect = lambda error: error is collision
		self.frappe.db.set_value.side_effect = [collision, None]
		with patch.object(api.secrets, "randbelow", side_effect=[7, 8]):
			try:
				result = api.issue_pin(self.user, self.profile.name)
			except RuntimeError:
				self.fail("Native db.set_value unique collision was not retried")
		self.assertEqual(result, {"pin": "0008"})
		self.frappe.db.set_value.side_effect = RuntimeError("database unavailable")
		with self.assertRaisesRegex(RuntimeError, "database unavailable"):
			api.issue_pin(self.user, self.profile.name)

	def test_issue_pin_activity_log_never_contains_pin(self):
		api = self.api()
		with patch.object(api.secrets, "randbelow", return_value=527):
			api.issue_pin(self.user, self.profile.name)
		self.audit.assert_called_once()
		self.assertIn("Floor PIN issued", str(self.audit.call_args))
		self.assertIn(self.user, str(self.audit.call_args))
		self.assertNotIn("0527", str(self.audit.call_args))

	# Sign-in

	def test_failed_pin_audit_survives_request_rollback(self):
		self.pair()
		pending, committed = [], []
		self.audit.side_effect = lambda *args, **kwargs: pending.append((args, kwargs))
		self.frappe.db.commit.side_effect = lambda: committed.extend(pending)
		self.refused("URY_FLOOR_PIN_REFUSED", Unauthenticated, lambda: self.sign_in("bad"))
		pending.clear()  # Frappe rolls back when the authentication exception escapes.
		self.assertEqual(len(committed), 1, "Failed PIN audit must survive request rollback")
		self.assertNotIn("bad", str(committed))

	def test_sign_in_refuses_without_device_cookie_before_lookup(self):
		self.refused("URY_FLOOR_DEVICE_NOT_PAIRED", Unauthenticated, self.sign_in)
		self.frappe.db.get_value.assert_not_called()
		self.assertNotIn("pin", self.frappe.form_dict)

	def test_sign_in_refuses_tampered_device_token(self):
		self.pair()
		self.frappe.request.cookies["ury_floor_device"] += "x"
		self.refused("URY_FLOOR_DEVICE_NOT_PAIRED", Unauthenticated, self.sign_in)
		self.frappe.db.get_value.assert_not_called()

	def test_sign_in_refuses_after_device_epoch_bump(self):
		self.pair()
		self.profile.custom_floor_device_epoch = 1
		self.refused("URY_FLOOR_DEVICE_NOT_PAIRED", Unauthenticated, self.sign_in)
		self.frappe.db.get_value.assert_not_called()

	def test_sign_in_refuses_when_pin_login_off(self):
		self.pair()
		self.profile.custom_floor_pin_login = 0
		self.refused("URY_FLOOR_DEVICE_NOT_PAIRED", Unauthenticated, self.sign_in)

	def test_sign_in_refuses_after_the_paired_profile_is_disabled(self):
		self.frappe.get_all.return_value = []
		api = self.pair()
		self.profile.disabled = 1
		self.refused("URY_FLOOR_DEVICE_NOT_PAIRED", Unauthenticated, self.sign_in)
		self.assertEqual(api.get_floor_pad(), {"paired": False, "has_paired_cookie": True, "floor_pin_login": False, "till_open": False, "social_logins": []})
		self.frappe.local.login_manager.login_as.assert_not_called()

	def test_sign_in_refuses_when_no_open_pos_opening_entry(self):
		self.pair()
		self.frappe.db.exists.side_effect = lambda dt, filters: dt != "POS Opening Entry"
		self.refused("URY_FLOOR_TILL_CLOSED", Unauthenticated, self.sign_in)
		self.frappe.db.exists.assert_called_with("POS Opening Entry", {
			"pos_profile": "Floor POS", "status": "Open", "docstatus": 1})
		self.frappe.db.get_value.assert_not_called()

	def test_sign_in_locks_tablet_after_five_failures_for_five_minutes(self):
		self.pair()
		self.frappe.db.get_value.return_value = None
		self.frappe.db.get_value.side_effect = None
		for _ in range(5):
			self.refused("URY_FLOOR_PIN_REFUSED", Unauthenticated, self.sign_in)
		self.frappe.db.get_value.reset_mock()
		self.refused("URY_FLOOR_PIN_LOCKED", Unauthenticated, self.sign_in)
		self.frappe.db.get_value.assert_not_called()
		self.clock += timedelta(seconds=299)
		self.refused("URY_FLOOR_PIN_LOCKED", Unauthenticated, self.sign_in)
		self.clock += timedelta(seconds=1)
		self.refused("URY_FLOOR_PIN_REFUSED", Unauthenticated, self.sign_in)
		self.assertTrue(any(maximum == 4 and seconds == 300 for _, maximum, seconds in self.tracker_options))
		self.pair()
		self.refused("URY_FLOOR_PIN_REFUSED", Unauthenticated, self.sign_in)

	def test_sign_in_day_cap_survives_successes_until_repair(self):
		self.pair()
		for attempt in range(20):
			self.refused("URY_FLOOR_PIN_REFUSED", Unauthenticated, lambda: self.sign_in("bad"))
			if attempt < 19:
				self.sign_in()
		self.refused("URY_FLOOR_PIN_LOCKED", Unauthenticated, self.sign_in)
		self.assertTrue(any(maximum == 19 and seconds == 86400 for _, maximum, seconds in self.tracker_options))
		self.pair()
		self.sign_in()

	def test_sign_in_wrong_pin_is_generic_and_counts_failure(self):
		self.pair()
		self.frappe.db.get_value.side_effect = None
		self.frappe.db.get_value.return_value = None
		self.refused("URY_FLOOR_PIN_REFUSED: That PIN didn't work.", Unauthenticated, self.sign_in)
		self.assertEqual(sorted(count for _, count in self.counts.values()), [1, 1])
		self.assertIn("Floor tablet A", str(self.audit.call_args))
		self.assertIn("Failed", str(self.audit.call_args))
		self.assertNotIn("0527", str(self.audit.call_args))

	def test_sign_in_malformed_pin_is_the_same_generic_refusal(self):
		self.pair()
		for pin in ("12", "12345", "abcd", None):
			with self.subTest(pin=pin):
				self.refused("URY_FLOOR_PIN_REFUSED", Unauthenticated, lambda: self.sign_in(pin))
		self.frappe.local.login_manager.login_as.assert_not_called()

	def test_sign_in_refuses_disabled_user(self):
		self.pair()
		self.frappe.db.get_value.side_effect = lambda dt, filters, *a, **kw: (
			None if isinstance(filters, dict) and filters.get("enabled") == 1 else self.user)
		self.refused("URY_FLOOR_PIN_REFUSED", Unauthenticated, self.sign_in)
		self.frappe.local.login_manager.login_as.assert_not_called()

	def test_sign_in_refuses_user_outside_branch_or_without_floor_role(self):
		self.pair()
		self.frappe.db.exists.side_effect = lambda dt, filters: dt != "URY User"
		self.refused("URY_FLOOR_PIN_REFUSED", Unauthenticated, self.sign_in)
		self.frappe.db.exists.side_effect = None
		self.frappe.get_roles.return_value = ["Kitchen User"]
		self.refused("URY_FLOOR_PIN_REFUSED", Unauthenticated, self.sign_in)

	def test_sign_in_refuses_unconfigured_manager_and_system_manager(self):
		self.pair()
		for roles in (["URY Manager"], ["URY Captain", "System Manager"]):
			self.frappe.get_roles.return_value = roles
			self.refused("URY_FLOOR_PIN_REFUSED", Unauthenticated, self.sign_in)

	def test_sign_in_calls_login_as_with_twenty_minute_session_end(self):
		self.pair()
		before = datetime.now(timezone.utc)
		self.sign_in()
		args, kwargs = self.frappe.local.login_manager.login_as.call_args
		self.assertEqual(args, (self.user,))
		end = datetime.fromisoformat(kwargs["session_end"])
		self.assertLess(abs((end - before).total_seconds() - 1200), 2)
		self.frappe.sessions.clear_sessions.assert_called_once_with(self.user, keep_current=True)

	def test_recovery_pin_checks_expected_owner_before_starting_a_session(self):
		api = self.pair()
		self.refused("URY_FLOOR_PIN_REFUSED", Unauthenticated,
			lambda: api.sign_in("0527", expected_user="another@example.test"))
		self.frappe.local.login_manager.login_as.assert_not_called()
		api.sign_in("0527", expected_user=self.user)
		self.assertEqual(self.frappe.local.login_manager.login_as.call_args.args, (self.user,))

	def test_request_hook_refuses_displaced_cookie_before_dispatch(self):
		from ury import hooks
		from ury.ury.controllers import setup_redirect

		guard = "ury.ury.controllers.setup_redirect.guard_floor_request_user"
		self.assertIn(guard, hooks.before_request)
		with patch.object(setup_redirect, "frappe", self.frappe):
			for session_user in ("waiter.a@example.test", "Guest", self.user):
				self.frappe.session.user = session_user
				self.frappe.local.request.headers = {"X-URY-Floor-User": self.user}
				if session_user == self.user:
					setup_redirect.guard_floor_request_user()
				else:
					with self.assertRaisesRegex(Denied, "URY_FLOOR_SESSION_MISMATCH"):
						setup_redirect.guard_floor_request_user()
			self.frappe.local.request.headers = {}
			self.frappe.session.user = "Guest"
			setup_redirect.guard_floor_request_user()

	def test_password_login_response_identifies_the_session_created_for_an_alias(self):
		from ury.ury.controllers import setup_redirect

		self.frappe.local.request.path = "/api/method/login"
		self.frappe.local.response = {}
		self.frappe.form_dict = {"usr": "floor-waiter"}
		with patch.object(setup_redirect, "frappe", self.frappe), patch.object(setup_redirect, "is_ury_setup_complete", return_value=True):
			setup_redirect.on_session_creation(login_manager=SimpleNamespace(user=self.user))
		self.assertEqual(self.frappe.local.response.get("authenticated_user"), self.user)

	def test_sign_in_returns_csrf_token_and_pops_pin_from_form_dict(self):
		self.pair()
		result = self.sign_in()
		self.assertEqual(result, {"user": self.user, "full_name": "Waiter", "csrf_token": "fresh-csrf"})
		self.assertNotIn("pin", self.frappe.form_dict)
		self.assertNotIn("0527", str(result))
		self.assertIn(("_sign_in", {"limit": 60, "seconds": 60}), self.limited_calls)


if __name__ == "__main__":
	unittest.main()
