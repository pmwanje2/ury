import importlib.util
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, call, patch

import frappe

from ury.ury.api import ury_kot_display as display


class TestStationDispatch(TestCase):
	def setUp(self):
		self.kot = frappe._dict(name="KOT-7", production="Kitchen", branch="Outlet")
		unit = frappe._dict(name="Kitchen", branch="Outlet")
		self.enterContext(
			patch.object(frappe, "get_doc", side_effect=lambda dt, _: self.kot if dt == "URY KOT" else unit)
		)
		self.scope = self.enterContext(patch.object(display, "_require_station_scope"))
		self.permission = self.enterContext(patch.object(frappe, "has_permission", return_value=True))
		self.installed = self.enterContext(
			patch.object(frappe, "get_installed_apps", return_value=["maximus_core"])
		)

	def probe(self):
		return display.is_cloud_output_dispatched(name="KOT-7", production_unit="Kitchen")

	def test_absent_app_in_display_languages(self):
		self.installed.return_value = ["ury"]
		for language in ("en", "ar", "es"):
			with self.subTest(language=language), patch.object(frappe.local, "lang", language):
				self.assertEqual(self.probe(), {"cloud_output_installed": False, "dispatched": False})

	def test_pre_s2_module_and_method(self):
		legacy = {"cloud_output_installed": False, "dispatched": False}
		with patch("importlib.util.find_spec", return_value=None):
			self.assertEqual(self.probe(), legacy)
		with patch("importlib.util.find_spec", side_effect=ModuleNotFoundError(name="maximus_core.output")):
			self.assertEqual(self.probe(), legacy)
		with (
			patch("importlib.util.find_spec"),
			patch("importlib.import_module", return_value=SimpleNamespace()),
		):
			self.assertEqual(self.probe(), legacy)

	def test_inner_import_error_propagates(self):
		with (
			patch("importlib.util.find_spec"),
			patch(
				"importlib.import_module",
				side_effect=ImportError("cannot import name 'boom' from 'other_pkg'"),
			),
			self.assertRaisesRegex(ImportError, "boom"),
		):
			self.probe()

	def test_cloud_result_and_arguments(self):
		for result in (True, False, {"dispatched": True}, {"dispatched": False}):
			with self.subTest(result=result), patch("importlib.util.find_spec"):
				method = Mock(return_value=result)
				with patch("importlib.import_module", return_value=SimpleNamespace(is_dispatched=method)):
					self.assertEqual(
						self.probe(),
						{
							"cloud_output_installed": True,
							"dispatched": result if isinstance(result, bool) else result["dispatched"],
						},
					)
				method.assert_called_once_with("URY KOT", "KOT-7", "Kitchen")

	@patch("importlib.util.find_spec", wraps=importlib.util.find_spec)
	def test_guest_denied_by_frappe(self, find_spec):
		with patch.dict(frappe.local.session, user="Guest"), self.assertRaises(frappe.PermissionError):
			frappe.is_whitelisted(display.is_cloud_output_dispatched)
		self.assertNotIn(call("maximus_core.output.api"), find_spec.call_args_list)

	@patch("importlib.util.find_spec", wraps=importlib.util.find_spec)
	def test_ticket_and_station_access_checked_before_dispatch(self, find_spec):
		self.kot.production = "Another Kitchen"
		with self.assertRaises(frappe.PermissionError):
			self.probe()
		self.kot.production = "Kitchen"
		self.scope.side_effect = frappe.PermissionError()
		with self.assertRaises(frappe.PermissionError):
			self.probe()
		self.assertNotIn(call("maximus_core.output.api"), find_spec.call_args_list)
