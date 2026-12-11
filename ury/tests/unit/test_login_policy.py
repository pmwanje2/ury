"""Site-less contracts for Phase 2 central_authorize_url (max_age + prompt=login) and start_floor_sso."""

import importlib.util
import inspect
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


if __name__ == "__main__":
	unittest.main()
