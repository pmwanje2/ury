"""Site-less contracts for floor-only route enforcement in guard_floor_request_user."""

import importlib.util
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[3]


class _PermissionError(Exception):
	pass


class TestFloorDeskGuard(unittest.TestCase):
	def setUp(self):
		self.frappe = MagicMock()
		self.frappe.PermissionError = _PermissionError
		self.frappe._ = lambda text, *args, **kwargs: text
		self.frappe.session = SimpleNamespace(user="waiter@example.test", data={})
		self.frappe.form_dict = {}
		self.frappe.local.response_headers = {}
		self.frappe.local.response = {}
		self.frappe.local.request = SimpleNamespace(path="/pos", headers={}, args={})
		self.enterContext(patch.dict(sys.modules, {"frappe": self.frappe}))
		spec = importlib.util.spec_from_file_location(
			"_ury_test_setup_redirect", ROOT / "ury/ury/controllers/setup_redirect.py",
		)
		self.mod = importlib.util.module_from_spec(spec)
		spec.loader.exec_module(self.mod)

	def _call(self, path, *, auth_method, user="waiter@example.test", args=None, form_dict=None):
		self.frappe.session = SimpleNamespace(
			user=user,
			data={"floor_auth_method": auth_method} if auth_method is not None else {},
		)
		self.frappe.form_dict = dict(form_dict or {})
		self.frappe.local.response_headers = {}
		self.frappe.local.response = {}
		self.frappe.local.request = SimpleNamespace(path=path, headers={}, args=dict(args or {}))
		self.mod.guard_floor_request_user()

	def test_guard_is_registered_in_before_request_and_auth_hooks(self):
		from ury import hooks

		hook = "ury.ury.controllers.setup_redirect.guard_floor_request_user"
		self.assertIn(hook, hooks.before_request)
		self.assertIn(hook, hooks.auth_hooks)

	def test_refuses_desk_routes_and_apis_for_pin_and_floor_sso_sessions(self):
		forbidden_requests = [
			("/app", {}, {}),
			("/app/", {}, {}),
			("/app/pos-profile", {}, {}),
			("/app/user/Administrator", {}, {}),
			("/App/home", {}, {}),
			("/desk", {}, {}),
			("/desk/", {}, {}),
			("/desk/pos-profile", {}, {}),
			("/apps", {}, {}),
			("/setup-wizard", {}, {}),
			("/pos/../app", {}, {}),
			("/%61pp/home", {}, {}),
			("/app\\nested", {}, {}),
			("/api/method/frappe.desk.form.load.getdoc", {}, {}),
			("/api/method/frappe.desk.form.save.savedocs", {}, {}),
			("/api/method/frappe.desk.reportview.get", {}, {}),
			("/api/method/frappe.desk.desktop.get_workspace_sidebar_items", {}, {}),
			("/api/method/frappe.desk.search.search_link", {}, {}),
			("/api/v2/method/frappe.desk.form.load.getdoc", {}, {}),
			("/api/method/frappe.apps.get_apps", {}, {}),
			("/", {"cmd": "frappe.desk.reportview.get"}, {}),
			("/", {}, {"cmd": "frappe.desk.form.save.savedocs"}),
		]
		for auth_method in ("pin", "floor_sso"):
			for path, args, form_dict in forbidden_requests:
				with self.subTest(auth_method=auth_method, path=path, args=args, form_dict=form_dict):
					with self.assertRaisesRegex(_PermissionError, "URY_FLOOR_DESK_FORBIDDEN"):
						self._call(path, auth_method=auth_method, args=args, form_dict=form_dict)
					self.assertEqual(
						self.frappe.local.response_headers.get("X-URY-Floor-Error"),
						"URY_FLOOR_DESK_FORBIDDEN",
					)
					self.assertEqual(self.frappe.local.response.get("floor_error"), "URY_FLOOR_DESK_FORBIDDEN")

	def test_allows_pos_routes_and_floor_apis_for_pin_and_floor_sso_sessions(self):
		allowed_paths = [
			"/pos",
			"/pos/",
			"/pos/orders",
			"/printview",
			"/assets/ury/pos/index.js",
			"/api/method/ury.ury_pos.api.getPosProfileFull",
			"/api/method/ury.ury_pos.floor_pin.unpair_device",
			"/api/method/frappe.client.get",
			"/api/method/frappe.auth.get_logged_user",
			"/api/method/logout",
			"/api/resource/POS%20Profile/Main%20POS",
			"/api/method/frappe.desk.doctype.notification_log.notification_log.mark_as_read",
		]
		for auth_method in ("pin", "floor_sso"):
			for path in allowed_paths:
				with self.subTest(auth_method=auth_method, path=path):
					self._call(path, auth_method=auth_method)
					self.assertNotIn("X-URY-Floor-Error", self.frappe.local.response_headers)
			with self.subTest(auth_method=auth_method, cmd="mark_as_read"):
				self._call(
					"/",
					auth_method=auth_method,
					form_dict={"cmd": "frappe.desk.doctype.notification_log.notification_log.mark_as_read"},
				)
				self.assertNotIn("X-URY-Floor-Error", self.frappe.local.response_headers)

	def test_allows_desk_routes_and_apis_for_unpaired_and_guest_sessions(self):
		desk_paths = [
			"/app",
			"/app/pos-profile",
			"/desk",
			"/api/method/frappe.desk.form.load.getdoc",
		]
		for user, auth_method in (
			("manager@example.test", "social_unverified"),
			("manager@example.test", None),
			("Guest", "floor_sso"),
		):
			for path in desk_paths:
				with self.subTest(user=user, auth_method=auth_method, path=path):
					self._call(path, auth_method=auth_method, user=user)
					self.assertNotIn("X-URY-Floor-Error", self.frappe.local.response_headers)


if __name__ == "__main__":
	unittest.main()
