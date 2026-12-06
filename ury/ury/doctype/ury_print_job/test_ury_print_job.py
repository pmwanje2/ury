# Copyright (c) 2026, Tridz Technologies Pvt. Ltd. and Contributors
# See license.txt

import json
import unittest
from importlib.util import find_spec
from pathlib import Path

# Bench discovers DocType tests through this module.
if find_spec("frappe") is not None:
	import frappe

	if getattr(frappe.local, "site", None):
		from .integration_cases import TestURYPrintJob


class TestPrintJobPermissions(unittest.TestCase):
	@classmethod
	def setUpClass(cls):
		cls.permissions = json.loads(Path(__file__).with_name("ury_print_job.json").read_text())["permissions"]

	def test_guest_has_no_permission_rows(self):
		self.assertEqual([row for row in self.permissions if row["role"] == "Guest"], [])

	def test_staff_keep_their_permissions(self):
		read_select = {"read", "select"}
		manager = {"read", "report", "export", "email", "print", "share"}
		expected = {
			"System Manager": manager | {"delete", "write"},
			"URY Manager": manager,
			"URY Cashier": read_select,
			"URY Captain": read_select,
			"Cashier": read_select,
			"Employee": read_select,
		}
		for role, grants in expected.items():
			with self.subTest(role=role):
				rows = [row for row in self.permissions if row["role"] == role]
				self.assertEqual(rows, [{"role": role, **dict.fromkeys(grants, 1)}])
