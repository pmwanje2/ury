"""Phase 2 central login coexistence on paired floor tablets (ADR-0028/0037 Am. 11).

Reverses U2-a/TH-U1: site central login (`disable_user_pass_login=1`) no longer disables
Floor PIN availability, issuance, pairing, or PIN sign-in. Under Option A, every paired
terminal of a PIN-enabled POS Profile also admits fresh MAX\\MUS sign-in as a floor-only
(`floor_sso`) session while excluding System Manager and Administrator.
"""

import math
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from ury.ury_pos.test_floor_pin import Denied, Doc, FloorPinTestCase, Invalid, Unauthenticated


class _FakeHTTPException(Exception):
	def __init__(self, response=None):
		super().__init__("http")
		self.response = response

	def get_response(self):
		return self.response


class _FakeForbidden(_FakeHTTPException):
	pass


class _FakeResponse:
	def __init__(self, data, status=200, mimetype=None, content_type=None, headers=None):
		self.data = data
		self.status_code = status
		self.mimetype = mimetype
		self.content_type = content_type
		self.headers = dict(headers or {})
		self.cookies_set = []

	def set_cookie(self, key, value, **kwargs):
		self.cookies_set.append((key, value, kwargs))


def _werkzeug_stubs():
	return {
		"werkzeug.exceptions": SimpleNamespace(Forbidden=_FakeForbidden, HTTPException=_FakeHTTPException),
		"werkzeug.wrappers": SimpleNamespace(Response=_FakeResponse),
	}


class TestCentralLogin(FloorPinTestCase):
	def setUp(self):
		super().setUp()
		self.floor = self.pair()
		self.frappe.get_system_settings.side_effect = {"disable_user_pass_login": 1}.__getitem__
		self.frappe.session.data = Doc()
		self.now = 1_760_000_000.0

	# --- P1-1: Floor PIN stays available under central login ---

	def test_central_login_keeps_floor_pin_available_and_device_paired(self):
		self.assertIs(self.floor.floor_pin_available(self.profile, central_login=True), True)
		self.assertIs(self.floor.floor_pin_available(self.profile), True)
		self.assertIs(self.floor._enabled(self.profile), True)
		self.assertEqual(self.floor._device()[0], self.profile)

	def test_central_login_still_respects_profile_flag_and_disabled_state(self):
		for field, value in (("custom_floor_pin_login", 0), ("disabled", 1)):
			with self.subTest(field=field):
				self.profile.update(custom_floor_pin_login=1, disabled=0)
				self.profile[field] = value
				self.assertIs(self.floor.floor_pin_available(self.profile, central_login=True), False)
				self.assertIs(self.floor._enabled(self.profile), False)
				self.assertIsNone(self.floor._device())

	def test_string_switch_sets_central_flag_without_disabling_pairing(self):
		self.frappe.get_system_settings.side_effect = None
		for value, enabled in (("0", False), ("1", True)):
			with self.subTest(value=value):
				self.frappe.get_system_settings.return_value = value
				self.assertIs(self.floor._central_login_enabled(), enabled)
				self.assertEqual(self.floor._device()[0], self.profile)

	def test_can_sign_in_with_pin_under_central_login(self):
		result = self.sign_in()
		self.assertEqual(result["user"], self.user)
		self.frappe.local.login_manager.login_as.assert_called_once()
		self.assertEqual(self.frappe.session.data.floor_auth_method, "pin")
		self.assertNotIn("pin", self.frappe.form_dict)

	def test_manager_can_issue_pin_under_central_login(self):
		with patch.object(self.floor.secrets, "randbelow", return_value=527):
			result = self.floor.issue_pin(self.user, self.profile.name)
		self.assertEqual(result, {"pin": "0527"})
		self.frappe.db.set_value.assert_called_once()

	def test_manager_can_pair_device_under_central_login_with_manager_pin_holder(self):
		manager = "manager@example.test"
		self.profile.custom_floor_pin_roles = [Doc(role="URY Captain"), Doc(role="URY Manager")]
		self.frappe.get_all.side_effect = lambda dt, **kw: [manager] if dt == "User" else [Doc(name="Floor POS")]
		self.frappe.get_roles.side_effect = lambda u=None: ["URY Manager"] if u == manager else ["URY Captain"]
		self.frappe.has_permission.side_effect = lambda *args, user=None: user in (None, manager)
		self.frappe.local.cookie_manager.set_cookie.reset_mock()

		self.floor.pair_device(self.profile.name, "Central Tablet")
		self.frappe.local.cookie_manager.set_cookie.assert_called_once()

	def test_manager_can_revoke_pin_in_central_mode(self):
		result = self.floor.revoke_pin(self.user, self.profile.name)
		self.assertTrue(result["revoked"])
		self.frappe.db.set_value.assert_called_once_with(
			"User", self.user, "custom_floor_pin_hash", None, update_modified=False,
		)

	def test_pad_reports_paired_floor_pin_and_only_central_provider(self):
		rows = [
			Doc(name="maximus", provider_name="MAX\\MUS", enable_social_login=1),
			Doc(name="google", provider_name="Other", enable_social_login=1),
		]

		def get_all(doctype, filters, **kwargs):
			self.assertEqual(doctype, "Social Login Key")
			return [r for r in rows if all(r.get(k) == v for k, v in filters.items())]

		self.frappe.get_all.side_effect = get_all
		for enabled in (1, 0):
			with self.subTest(enabled=enabled):
				rows[0].enable_social_login = enabled
				pad = self.floor.get_floor_pad()
				self.assertIs(pad.get("central_login"), True)
				self.assertIs(pad["paired"], True)
				self.assertIs(pad["floor_pin_login"], True)
				self.assertIs(pad["till_open"], True)
				self.assertEqual(
					pad["social_logins"],
					[{"name": "maximus", "provider_name": "MAX\\MUS"}] if enabled else [],
				)

	def test_local_mode_retains_floor_pairing_and_hides_providers(self):
		self.frappe.get_system_settings.side_effect = None
		self.frappe.get_system_settings.return_value = 0
		self.assertTrue(self.floor._enabled(self.profile))
		self.assertEqual(self.floor._device()[0], self.profile)
		self.assertEqual(self.floor.get_floor_pad()["social_logins"], [])

	def test_central_unpair_keeps_manager_pin_and_writer_authorization(self):
		self.frappe.local.cookie_manager.set_cookie.reset_mock()
		self.frappe.session.user = "Guest"
		self.refused("URY_FLOOR_PIN_REFUSED", Unauthenticated, self.floor.unpair_device)
		self.frappe.local.cookie_manager.set_cookie.assert_not_called()

		self.frappe.session.user = self.user
		self.frappe.has_permission.side_effect = lambda dt, permission, doc: doc == "Other POS"
		self.refused("URY_FLOOR_PIN_NOT_PERMITTED", Denied, self.floor.unpair_device)
		self.frappe.local.cookie_manager.set_cookie.assert_not_called()

		self.frappe.session.user = "Guest"
		self.profile.custom_floor_pin_roles.append(Doc(role="URY Manager"))
		self.frappe.get_roles.return_value = ["URY Manager"]
		self.frappe.has_permission.side_effect = lambda *args, **kwargs: True
		self.floor.unpair_device(expected_user="Guest", pin="0527")
		self.frappe.local.cookie_manager.set_cookie.assert_called_once_with(
			"ury_floor_device", "", max_age=0, httponly=True, secure=True, samesite="Strict",
		)

	def test_signed_in_writer_unpairs_active_and_disabled_profile_under_central_login(self):
		self.frappe.has_permission.side_effect = lambda dt, permission, doc: doc is self.profile and permission == "write"
		for central, profile_pin in ((1, 1), (1, 0), (0, 0)):
			with self.subTest(central=central, profile_pin=profile_pin):
				self.frappe.get_system_settings.side_effect = None
				self.frappe.get_system_settings.return_value = central
				self.profile.custom_floor_pin_login = profile_pin
				user = self.frappe.session.user
				self.frappe.local.cookie_manager.set_cookie.reset_mock()
				self.frappe.local.login_manager.logout.reset_mock()
				self.audit.reset_mock()
				self.frappe.has_permission.reset_mock()
				self.floor.unpair_device(expected_user=user)
				self.frappe.has_permission.assert_called_once_with("POS Profile", "write", self.profile)
				self.frappe.local.cookie_manager.set_cookie.assert_called_once_with(
					"ury_floor_device", "", max_age=0, httponly=True, secure=True, samesite="Strict",
				)
				self.frappe.local.login_manager.logout.assert_called_once_with()
				self.audit.assert_called_once()

	# --- P0-2 / P1-3 / P2-7: Phase 2 paired MAX\MUS sign-in under central login ---

	def test_login_context_keeps_only_central_provider_on_paired_central_tablet(self):
		central = {"name": "maximus", "auth_url": "/central"}
		context = {"provider_logins": [central, {"name": "google"}], "social_login": True}
		self.floor.restrict_floor_login_context(context)
		self.assertEqual(context, {"provider_logins": [central], "social_login": True})

		# Non-central paired tablet preserves ADR-0037 Am. 3/4 refusal (hides all providers).
		self.frappe.get_system_settings.side_effect = None
		self.frappe.get_system_settings.return_value = 0
		context = {"provider_logins": [central, {"name": "google"}], "social_login": True}
		self.floor.restrict_floor_login_context(context)
		self.assertEqual(context, {"provider_logins": [], "social_login": False})

	def test_check_social_callback_admits_paired_maximus_under_central_and_refuses_others(self):
		self.frappe.request.method = "GET"
		self.frappe.request.headers = {}
		self.frappe.request.args = MagicMock()
		self.frappe.request.args.__contains__.side_effect = lambda key: False
		self.frappe.request.accept_mimetypes.best_match.return_value = "application/json"

		# Paired central MAX\MUS callback is admitted.
		self.frappe.request.path = "/api/method/frappe.integrations.oauth2_logins.custom/maximus"
		self.assertIsNone(self.floor.check_social_callback_context())

		# Non-maximus provider callback on paired central tablet is refused with 403.
		with patch.dict("sys.modules", _werkzeug_stubs()):
			for path, form in (
				("/api/method/frappe.integrations.oauth2_logins.login_via_google", {}),
				("/api/method/frappe.integrations.oauth2_logins.custom/google", {}),
				("/api/method/frappe.integrations.oauth2_logins.login_via_google", {"cmd": "frappe.integrations.oauth2_logins.custom/maximus"}),
			):
				with self.subTest(path=path, form=form):
					self.frappe.request.path = path
					self.frappe.form_dict = dict(form)
					with self.assertRaises(_FakeForbidden) as refused:
						self.floor.check_social_callback_context()
					self.assertEqual(refused.exception.get_response().status_code, 403)

		# Non-central paired tablet still refuses MAX\MUS callback with 403 URY_FLOOR_SSO_PAIRED_FORBIDDEN.
		self.frappe.get_system_settings.side_effect = None
		self.frappe.get_system_settings.return_value = 0
		self.frappe.request.path = "/api/method/frappe.integrations.oauth2_logins.custom/maximus"
		self.frappe.form_dict = {}
		with patch.dict("sys.modules", _werkzeug_stubs()):
			with self.assertRaises(_FakeForbidden) as refused:
				self.floor.check_social_callback_context()
			self.assertEqual(refused.exception.get_response().status_code, 403)
			self.assertIn("URY_FLOOR_SSO_PAIRED_FORBIDDEN", refused.exception.get_response().data)

	def test_check_social_callback_probes_cross_site_redirect_under_central_login(self):
		# Cross-site redirects withhold SameSite=Strict cookies (including ury_floor_device).
		# Probing ensures a paired browser re-enters same-origin with its pairing cookie attached.
		self.frappe.request.cookies.clear()
		self.frappe.request.path = "/api/method/frappe.integrations.oauth2_logins.custom/maximus"
		self.frappe.request.method = "GET"
		self.frappe.request.headers = {}
		self.frappe.request.args = MagicMock()
		self.frappe.request.args.__contains__.side_effect = lambda key: False
		self.frappe.request.args.items.return_value = [("code", "abc"), ("state", "st1")]
		with patch.dict("sys.modules", _werkzeug_stubs()):
			with self.assertRaises(_FakeHTTPException) as check:
				self.floor.check_social_callback_context()
		resp = check.exception.get_response()
		self.assertEqual(resp.status_code, 200)
		self.assertIn("_ury_cookie_check=1", resp.data)
		self.assertTrue(any(k == "__Host-ury-social-cookie-check" and v == "1" for k, v, _ in resp.cookies_set))

		# Once the Strict probe arrives without a pairing cookie, an unpaired workstation proceeds.
		self.frappe.request.cookies["__Host-ury-social-cookie-check"] = "1"
		self.assertIsNone(self.floor.check_social_callback_context())

	def test_validate_floor_sso_admits_fresh_paired_maximus_and_stamps_floor_sso(self):
		self.frappe.form_dict["state"] = "phase2-state"
		self.frappe.cache.get_value.return_value = {"provider": "maximus", "paired": True}
		self.frappe.cache.delete.return_value = 1
		self.frappe.get_roles.return_value = ["URY Manager"]

		for offset in (0, -300, 30):
			with self.subTest(offset=offset):
				self.frappe.session.data = Doc()
				with patch("time.time", return_value=self.now):
					self.floor.validate_floor_sso_login("manager@example.test", "maximus", {"auth_time": self.now + offset})
				self.assertEqual(self.frappe.flags.floor_social_method, "floor_sso")
				self.assertEqual(self.frappe.flags.floor_social_provider, "maximus")
				self.assertEqual(self.frappe.flags.floor_sso_state, "phase2-state")
				self.frappe.session.user = "manager@example.test"
				self.floor.record_floor_social_session()
				self.assertEqual(self.frappe.session.data.floor_auth_method, "floor_sso")
				self.assertEqual(self.floor.get_floor_pad()["auth_method"], "floor_sso")

	def test_validate_floor_sso_direct_paired_login_without_state_still_stamps_floor_sso(self):
		self.frappe.cache.get_value.return_value = None
		self.frappe.form_dict.pop("state", None)
		self.frappe.get_roles.return_value = ["URY Manager"]

		with patch("time.time", return_value=self.now):
			self.floor.validate_floor_sso_login("manager@example.test", "maximus", {"auth_time": self.now - 10})
		self.assertEqual(self.frappe.flags.floor_social_method, "floor_sso")
		self.assertIsNone(self.frappe.flags.floor_sso_state)

	def test_validate_floor_sso_refuses_missing_malformed_future_or_stale_auth_time(self):
		self.frappe.form_dict["state"] = "phase2-state"
		self.frappe.cache.get_value.return_value = {"provider": "maximus", "paired": True}
		self.frappe.cache.delete.return_value = 1
		self.frappe.get_roles.return_value = ["URY Manager"]

		invalid_cases = [
			None,
			{},
			{"auth_time": None},
			{"auth_time": "1760000000"},
			{"auth_time": "not-a-timestamp"},
			{"auth_time": ""},
			{"auth_time": True},
			{"auth_time": False},
			{"auth_time": []},
			{"auth_time": 0},
			{"auth_time": -10},
			{"auth_time": math.nan},
			{"auth_time": math.inf},
			{"auth_time": -math.inf},
			{"auth_time": 10**400},
			{"auth_time": self.now + 61},
		]
		for claims in invalid_cases:
			with self.subTest(claims=claims):
				with patch("time.time", return_value=self.now):
					self.refused(
						"URY_FLOOR_SSO_AUTH_TIME_INVALID",
						Unauthenticated,
						lambda c=claims: self.floor.validate_floor_sso_login("manager@example.test", "maximus", c),
					)
				self.assertIsNone(self.frappe.flags.floor_social_method)

		# Stale beyond default 300s max_age.
		with patch("time.time", return_value=self.now):
			self.refused(
				"URY_FLOOR_SSO_AUTH_TIME_STALE",
				Unauthenticated,
				lambda: self.floor.validate_floor_sso_login("manager@example.test", "maximus", {"auth_time": self.now - 301}),
			)
		self.assertIsNone(self.frappe.flags.floor_social_method)

		# Custom configured max_age via frappe.conf["ury_floor_sso_max_age"].
		self.frappe.conf["ury_floor_sso_max_age"] = 120
		with patch("time.time", return_value=self.now):
			self.refused(
				"URY_FLOOR_SSO_AUTH_TIME_STALE",
				Unauthenticated,
				lambda: self.floor.validate_floor_sso_login("manager@example.test", "maximus", {"auth_time": self.now - 121}),
			)
			self.floor.validate_floor_sso_login("manager@example.test", "maximus", {"auth_time": self.now - 120})
			self.assertEqual(self.frappe.flags.floor_social_method, "floor_sso")

	def test_validate_floor_sso_refuses_system_manager_and_administrator_on_paired_device(self):
		self.frappe.form_dict["state"] = "phase2-state"
		self.frappe.cache.get_value.return_value = {"provider": "maximus", "paired": True}
		self.frappe.cache.delete.return_value = 1

		for user, roles in (
			("admin@example.test", ["URY Manager", "System Manager"]),
			("Administrator", ["Administrator"]),
			("Guest", ["Guest"]),
		):
			with self.subTest(user=user, roles=roles):
				self.frappe.get_roles.return_value = roles
				with patch("time.time", return_value=self.now):
					self.refused(
						"URY_FLOOR_SSO_PRIVILEGED_FORBIDDEN",
						Unauthenticated,
						lambda u=user: self.floor.validate_floor_sso_login(u, "maximus", {"auth_time": self.now - 5}),
					)
				self.assertIsNone(self.frappe.flags.floor_social_method)

	def test_validate_floor_sso_refuses_replayed_paired_state(self):
		self.frappe.form_dict["state"] = "replayed"
		self.frappe.cache.get_value.return_value = {"provider": "maximus", "paired": True}
		self.frappe.cache.delete.return_value = 0
		self.frappe.get_roles.return_value = ["URY Manager"]

		with patch("time.time", return_value=self.now):
			with self.assertRaises(Unauthenticated):
				self.floor.validate_floor_sso_login("manager@example.test", "maximus", {"auth_time": self.now - 5})
		self.assertIsNone(self.frappe.flags.floor_social_method)

	def test_unpaired_central_workstation_allows_system_manager_and_marks_social_unverified(self):
		self.frappe.request.cookies.clear()
		self.frappe.cache.get_value.return_value = None
		self.frappe.get_roles.return_value = ["System Manager"]
		self.floor.validate_floor_sso_login("sysmgr@example.test", "maximus", {})
		self.assertEqual(self.frappe.flags.floor_social_method, "social_unverified")
		self.assertEqual(self.frappe.flags.floor_social_provider, "maximus")

	def test_other_provider_cannot_create_session_even_without_pairing(self):
		self.frappe.request.cookies.clear()
		self.frappe.flags.floor_social_method = "floor_sso"
		self.frappe.flags.floor_social_provider = "maximus"
		self.frappe.flags.floor_sso_state = "stale-state"
		with self.assertRaisesRegex(Unauthenticated, "URY_FLOOR_PIN_CENTRAL"):
			self.floor.validate_floor_sso_login(self.user, "google", {})
		self.assertIsNone(self.frappe.flags.floor_social_method)
		self.assertIsNone(self.frappe.flags.floor_social_provider)
		self.assertIsNone(self.frappe.flags.floor_sso_state)
