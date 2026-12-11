"""Site-less contracts for Phase 2 central_authorize_url (max_age + prompt=login) and start_floor_sso."""

import importlib.util
import inspect
import json
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs, urlsplit

ROOT = Path(__file__).resolve().parents[3]


class _ValidationError(Exception):
	pass


class _PermissionError(Exception):
	pass


class _AuthenticationError(Exception):
	pass


def _load_module(name, relative_path):
	spec = importlib.util.spec_from_file_location(name, ROOT / relative_path)
	module = importlib.util.module_from_spec(spec)
	spec.loader.exec_module(module)
	return module


class TestLoginPolicyAndFloorSsoStart(unittest.TestCase):
	def setUp(self):
		self.frappe = MagicMock()
		self.frappe.ValidationError = _ValidationError
		self.frappe.PermissionError = _PermissionError
		self.frappe.AuthenticationError = _AuthenticationError
		self.frappe.UniqueValidationError = _ValidationError
		self.frappe._ = lambda text, *args, **kwargs: text
		self.frappe.whitelist.side_effect = lambda **kw: lambda fn: fn
		self.frappe.conf = {}
		self.frappe.db.get_value.return_value = ("Custom", "pos-client")
		self.frappe.sessions.get_csrf_token.return_value = "csrf-tok"
		self.frappe.get_system_settings.return_value = 0
		self.frappe.as_json.side_effect = lambda value, **kw: json.dumps(value, separators=(",", ":"))

		def _rate_limit(**_opts):
			return lambda fn: fn

		self.authorize = MagicMock(return_value="https://id.test/auth?client_id=pos-client&state=st-1")
		self.oauth_mod = SimpleNamespace(get_oauth2_authorize_url=self.authorize)
		modules = {
			"frappe": self.frappe,
			"frappe.sessions": self.frappe.sessions,
			"frappe.auth": SimpleNamespace(LoginAttemptTracker=MagicMock()),
			"frappe.rate_limiter": SimpleNamespace(rate_limit=_rate_limit),
			"frappe.utils": self.frappe.utils,
			"frappe.utils.oauth": self.oauth_mod,
			"frappe.utils.password": SimpleNamespace(get_encryption_key=lambda: "site-key"),
			"frappe.utils.telemetry": SimpleNamespace(capture=MagicMock()),
			"frappe.core.doctype.activity_log.activity_log": SimpleNamespace(add_authentication_log=MagicMock()),
		}
		self.enterContext(patch.dict(sys.modules, modules))
		self.floor_pin = _load_module("_ury_test_floor_pin", "ury/ury_pos/floor_pin.py")
		self.login_policy = _load_module("_ury_test_login_policy", "ury/login_policy.py")
		self.enterContext(patch.dict(sys.modules, {
			"ury.ury_pos.floor_pin": self.floor_pin,
			"ury.login_policy": self.login_policy,
		}))
		self.pos = _load_module("_ury_test_www_pos", "ury/www/pos.py")
		self.serve = _load_module("_ury_test_www_serve", "ury/www/serve.py")
		self.mosaic = _load_module("_ury_test_www_mosaic", "ury/www/mosaic.py")

	def test_central_authorize_url_adds_max_age_300_and_prompt_login_when_paired(self):
		unpaired_url = self.login_policy.central_authorize_url("maximus", "/pos?sso_login=1")
		unpaired_q = parse_qs(urlsplit(unpaired_url).query)
		self.assertEqual(unpaired_q.get("prompt"), ["login"])
		self.assertNotIn("max_age", unpaired_q)

		self.authorize.return_value = "https://id.test/auth?client_id=pos-client&state=st-2&max_age=9999&prompt=none"
		paired_url = self.login_policy.central_authorize_url("maximus", "/pos?sso_login=1", paired=True)
		paired_q = parse_qs(urlsplit(paired_url).query)
		self.assertEqual(paired_q.get("prompt"), ["login"])
		self.assertEqual(paired_q.get("max_age"), ["300"])

	def test_central_authorize_url_honors_configured_or_explicit_max_age_and_falls_back_on_invalid(self):
		self.frappe.conf["ury_floor_sso_max_age"] = 180
		url = self.login_policy.central_authorize_url("maximus", "/pos?sso_login=1", paired=True)
		self.assertEqual(parse_qs(urlsplit(url).query).get("max_age"), ["180"])

		explicit = self.login_policy.central_authorize_url("maximus", "/pos?sso_login=1", paired=True, max_age=90)
		self.assertEqual(parse_qs(urlsplit(explicit).query).get("max_age"), ["90"])

		for bad in (0, -60, "abc", True, False):
			with self.subTest(bad=bad):
				self.frappe.conf["ury_floor_sso_max_age"] = bad
				fallback = self.login_policy.central_authorize_url("maximus", "/pos?sso_login=1", paired=True)
				self.assertEqual(parse_qs(urlsplit(fallback).query).get("max_age"), ["300"])

	def test_start_floor_sso_admits_paired_maximus_under_central_login_with_max_age(self):
		self.frappe.get_system_settings.return_value = 1
		start = inspect.unwrap(self.pos.start_floor_sso)
		with patch.object(self.pos, "_device", return_value=(SimpleNamespace(name="Floor POS"), "0123456789abcdef", "Tab 1")):
			res = start("maximus")
		query = parse_qs(urlsplit(res["auth_url"]).query)
		self.assertEqual(query.get("prompt"), ["login"])
		self.assertEqual(query.get("max_age"), ["300"])
		self.frappe.cache.set_value.assert_called_once_with(
			"ury_floor_sso_state:st-1",
			{"provider": "maximus", "paired": True},
			expires_in_sec=600,
		)

	def test_start_floor_sso_refuses_non_central_provider_under_central_login(self):
		self.frappe.get_system_settings.return_value = 1
		start = inspect.unwrap(self.pos.start_floor_sso)
		for device in (None, object()):
			with self.subTest(paired=device is not None):
				self.authorize.reset_mock()
				self.frappe.cache.set_value.reset_mock()
				with patch.object(self.pos, "_device", return_value=device):
					with self.assertRaisesRegex(_PermissionError, "URY_FLOOR_PIN_CENTRAL"):
						start("google")
				self.authorize.assert_not_called()
				self.frappe.cache.set_value.assert_not_called()

	def test_start_floor_sso_refuses_paired_maximus_when_central_login_off(self):
		self.frappe.get_system_settings.return_value = 0
		start = inspect.unwrap(self.pos.start_floor_sso)
		with patch.object(self.pos, "_device", return_value=object()):
			with self.assertRaisesRegex(_PermissionError, "URY_FLOOR_SSO_PAIRED_FORBIDDEN"):
				start("maximus")
		self.authorize.assert_not_called()
		self.frappe.cache.set_value.assert_not_called()

	def test_start_floor_sso_unpaired_central_omits_max_age_and_paired_flag(self):
		self.frappe.get_system_settings.return_value = 1
		start = inspect.unwrap(self.pos.start_floor_sso)
		with patch.object(self.pos, "_device", return_value=None):
			res = start("maximus")
		query = parse_qs(urlsplit(res["auth_url"]).query)
		self.assertEqual(query.get("prompt"), ["login"])
		self.assertNotIn("max_age", query)
		self.frappe.cache.set_value.assert_called_once_with(
			"ury_floor_sso_state:st-1",
			{"provider": "maximus"},
			expires_in_sec=600,
		)

	def test_floor_pin_has_no_idp_logout_url_builder(self):
		self.assertFalse(hasattr(self.floor_pin, "_idp_logout_url"))

	def test_build_guest_idp_logout_url_validates_allowlist_policy_and_provider(self):
		self.assertTrue(hasattr(self.login_policy, "build_guest_idp_logout_url"))
		builder = self.login_policy.build_guest_idp_logout_url

		self.frappe.get_system_settings.return_value = 1
		self.frappe.db.get_value.return_value = ("https://auth.example.test/realms/maximus/", "pos-client")
		self.frappe.utils.get_url.side_effect = lambda path="": f"https://tenant.example.test{path}"

		for post_logout_path in ("/pos", "/login"):
			with self.subTest(post_logout_path=post_logout_path):
				self.frappe.db.get_value.reset_mock()
				url = builder(post_logout_path)
				self.assertIsNotNone(url)
				parts = urlsplit(url)
				self.assertEqual(parts.scheme, "https")
				self.assertEqual(parts.netloc, "auth.example.test")
				self.assertEqual(parts.path, "/realms/maximus/protocol/openid-connect/logout")
				query = parse_qs(parts.query)
				self.assertEqual(query, {
					"client_id": ["pos-client"],
					"post_logout_redirect_uri": [f"https://tenant.example.test{post_logout_path}"],
				})
				self.frappe.db.get_value.assert_called_once_with(
					"Social Login Key",
					{"name": "maximus", "enable_social_login": 1},
					["base_url", "client_id"],
				)

		# Site conf maximus_login client_id overrides row client_id (same as floor_oauth_client_id).
		self.frappe.conf["maximus_login"] = {"client_id": "site-client"}
		try:
			overridden = builder("/pos")
			self.assertEqual(parse_qs(urlsplit(overridden).query)["client_id"], ["site-client"])
		finally:
			self.frappe.conf.pop("maximus_login", None)

		# Non-allowlisted paths (including /ury/serve) fail closed before touching DB.
		for bad_path in ("/ury/serve", "/hotel", "/app", "/pos?next=1", "https://evil.test/pos", "//evil.test/pos", "", None, 123):
			with self.subTest(bad_path=bad_path):
				self.frappe.db.get_value.reset_mock()
				self.assertIsNone(builder(bad_path))
				self.frappe.db.get_value.assert_not_called()

		# Central login off (0) or indeterminate (None) fails closed.
		for setting in (0, None):
			with self.subTest(setting=setting):
				self.frappe.get_system_settings.return_value = setting
				self.assertIsNone(builder("/pos"))
		self.frappe.get_system_settings.return_value = 1

		# Missing Social Login Key, non-HTTPS/invalid base_url, or empty client_id fails closed.
		for row in (
			None,
			("http://auth.example.test/realms/maximus", "pos-client"),
			("javascript:alert(1)", "pos-client"),
			("https://auth.example.test/realms/maximus?extra=1", "pos-client"),
			("https://user:pass@auth.example.test/realms/maximus", "pos-client"),
			("", "pos-client"),
			(None, "pos-client"),
			("https://auth.example.test/realms/maximus", ""),
			("https://auth.example.test/realms/maximus", "   "),
			("https://auth.example.test/realms/maximus", None),
		):
			with self.subTest(row=row):
				self.frappe.db.get_value.return_value = row
				self.assertIsNone(builder("/pos"))
		self.frappe.db.get_value.return_value = ("https://auth.example.test/realms/maximus", "pos-client")

		# Unsafe or mismatched post_logout_redirect_uri origin fails closed.
		for bad_origin in (
			"http://tenant.example.test/pos",
			"javascript:alert(1)",
			"https://tenant.example.test/other",
			"https://tenant.example.test/pos?evil=1",
			"https://tenant.example.test/pos#frag",
			"https://user:pass@tenant.example.test/pos",
			"",
			None,
		):
			with self.subTest(bad_origin=bad_origin):
				self.frappe.utils.get_url.side_effect = lambda _p="", val=bad_origin: val
				self.assertIsNone(builder("/pos"))

		# Loopback HTTP site origin remains valid for local dev, while non-loopback HTTP is rejected.
		self.frappe.utils.get_url.side_effect = lambda path="": f"http://localhost:8000{path}"
		local_url = builder("/pos")
		self.assertIsNotNone(local_url)
		self.assertEqual(
			parse_qs(urlsplit(local_url).query)["post_logout_redirect_uri"],
			["http://localhost:8000/pos"],
		)

	def test_pos_and_serve_start_device_idp_logout_endpoints(self):
		self.assertTrue(hasattr(self.pos, "start_device_idp_logout"))
		self.assertTrue(hasattr(self.serve, "start_device_idp_logout"))

		self.frappe.get_system_settings.return_value = 1
		self.frappe.db.get_value.return_value = ("https://auth.example.test/realms/maximus/", "pos-client")
		self.frappe.utils.get_url.side_effect = lambda path="": f"https://tenant.example.test{path}"

		for name, mod, expected_path in (
			("pos", self.pos, "/pos"),
			("serve", self.serve, "/login"),
		):
			with self.subTest(surface=name):
				fn = mod.start_device_idp_logout
				src = inspect.getsource(fn)
				self.assertIn('@frappe.whitelist(allow_guest=True, methods=["POST"])', src)
				self.assertIn("@rate_limit(limit=20, seconds=60)", src)
				unwrapped = inspect.unwrap(fn)
				# Must NEVER accept a caller-supplied redirect path.
				self.assertEqual(len(inspect.signature(unwrapped).parameters), 0)

				res = unwrapped()
				self.assertIsInstance(res, dict)
				logout_url = res.get("logout_url")
				self.assertIsNotNone(logout_url)
				parts = urlsplit(logout_url)
				self.assertEqual(parts.scheme, "https")
				self.assertEqual(parts.path, "/realms/maximus/protocol/openid-connect/logout")
				self.assertEqual(parse_qs(parts.query), {
					"client_id": ["pos-client"],
					"post_logout_redirect_uri": [f"https://tenant.example.test{expected_path}"],
				})

		# Fail closed with {"logout_url": None} when unconfigured or central login off/unknown.
		for setting, row in (
			(1, None),
			(0, ("https://auth.example.test/realms/maximus", "pos-client")),
			(None, ("https://auth.example.test/realms/maximus", "pos-client")),
		):
			with self.subTest(setting=setting, row=row):
				self.frappe.get_system_settings.return_value = setting
				self.frappe.db.get_value.return_value = row
				self.assertEqual(inspect.unwrap(self.pos.start_device_idp_logout)(), {"logout_url": None})
				self.assertEqual(inspect.unwrap(self.serve.start_device_idp_logout)(), {"logout_url": None})

	def test_serve_start_central_sso_allows_serve_destinations_and_sends_prompt_login(self):
		self.assertTrue(hasattr(self.serve, "start_central_sso"))
		self.assertIn("@rate_limit(limit=20, seconds=60)", inspect.getsource(self.serve.start_central_sso))
		start = inspect.unwrap(self.serve.start_central_sso)
		for setting in (1, 0):
			for redirect_to, expected in (
				(None, "/ury/serve"),
				("/ury/serve", "/ury/serve"),
				("/ury/serve/table/T4?room=Main", "/ury/serve/table/T4?room=Main"),
			):
				with self.subTest(setting=setting, redirect_to=redirect_to):
					self.frappe.get_system_settings.return_value = setting
					self.authorize.reset_mock()
					with patch.object(self.serve, "_device", return_value=None):
						res = start(redirect_to)
					self.authorize.assert_called_once_with("maximus", redirect_to=expected)
					query = parse_qs(urlsplit(res["auth_url"]).query)
					self.assertEqual(query.get("prompt"), ["login"])
					self.assertNotIn("max_age", query)

	def test_serve_start_central_sso_handles_paired_device_and_unknown_policy(self):
		self.assertTrue(hasattr(self.serve, "start_central_sso"))
		start = inspect.unwrap(self.serve.start_central_sso)

		# Paired + central_login=1: allowed with prompt=login and max_age=300.
		self.frappe.get_system_settings.return_value = 1
		with patch.object(self.serve, "_device", return_value=object()):
			res = start("/ury/serve")
		query = parse_qs(urlsplit(res["auth_url"]).query)
		self.assertEqual(query.get("prompt"), ["login"])
		self.assertEqual(query.get("max_age"), ["300"])

		# Paired + central_login=0: refused before minting OAuth state.
		self.frappe.get_system_settings.return_value = 0
		self.authorize.reset_mock()
		with patch.object(self.serve, "_device", return_value=object()):
			with self.assertRaisesRegex(_PermissionError, "URY_FLOOR_SSO_PAIRED_FORBIDDEN"):
				start("/ury/serve")
		self.authorize.assert_not_called()

		# Policy error (None): fails closed.
		self.frappe.get_system_settings.return_value = None
		with patch.object(self.serve, "_device", return_value=None):
			with self.assertRaises(_PermissionError):
				start("/ury/serve")
		self.authorize.assert_not_called()

	def test_serve_start_central_sso_rejects_invalid_destinations(self):
		self.assertTrue(hasattr(self.serve, "start_central_sso"))
		start = inspect.unwrap(self.serve.start_central_sso)
		self.frappe.get_system_settings.return_value = 1
		for bad in (
			"//evil.com",
			"https://evil.com/ury/serve",
			"/app",
			"/pos",
			"/mosaic",
			"\\x",
			"/ury/server",
			"/ury/serve/../app",
			"/ury/serve/%2e%2e/pos",
			"/ury/serve?next=javascript:alert(1)",
			123,
		):
			with self.subTest(bad=bad), patch.object(self.serve, "_device", return_value=None):
				self.authorize.reset_mock()
				with self.assertRaises(_ValidationError):
					start(bad)
				self.authorize.assert_not_called()

	def test_serve_get_context_exposes_central_login_and_maximus_provider_metadata(self):
		self.frappe.session = SimpleNamespace(user="Guest")
		self.frappe.website.utils.get_boot_data.return_value = {}
		self.frappe.utils.get_build_version.return_value = "v16"
		self.frappe.get_cached_doc.return_value = SimpleNamespace(app_name=None, app_logo=None, favicon=None)
		self.frappe.get_hooks.return_value = {}

		maximus_rows = [SimpleNamespace(name="maximus", provider_name="MAX\\MUS")]

		cases = [
			("central_enabled_with_maximus", 1, None, maximus_rows, True, [{"name": "maximus", "provider_name": "MAX\\MUS"}]),
			("central_off_unpaired_with_maximus", 0, None, maximus_rows, False, [{"name": "maximus", "provider_name": "MAX\\MUS"}]),
			("central_off_paired_hides_maximus", 0, object(), maximus_rows, False, []),
			("central_off_without_maximus", 0, None, [], False, []),
			("central_enabled_paired_keeps_maximus", 1, object(), maximus_rows, True, [{"name": "maximus", "provider_name": "MAX\\MUS"}]),
			("policy_error_fails_closed", None, None, maximus_rows, None, []),
		]
		for label, setting, device, rows, expected_central, expected_social in cases:
			with self.subTest(label=label):
				self.frappe.get_system_settings.return_value = setting
				self.frappe.get_all.return_value = rows
				context = {}
				with patch.object(self.serve, "_device", return_value=device, create=True):
					self.serve.get_context(context)
				boot = json.loads(json.loads(context["boot"]))
				self.assertIs(boot["central_login"], expected_central)
				self.assertIs(boot["disable_user_pass_login"], expected_central)
				self.assertEqual(boot["social_logins"], expected_social)


if __name__ == "__main__":
	unittest.main()
