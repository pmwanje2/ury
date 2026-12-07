import unittest
from unittest.mock import patch

import frappe
from frappe.tests.utils import FrappeTestCase

from ury.ury.report_api import financial

TEST_NON_MANAGER = "_test_ury_financial_non_manager@example.com"


class TestRequireManagerGate(FrappeTestCase):
	"""An employee without reporting roles cannot read either P&L endpoint."""

	def setUp(self):
		frappe.set_user("Administrator")
		if not frappe.db.exists("User", TEST_NON_MANAGER):
			frappe.get_doc({
				"doctype": "User",
				"email": TEST_NON_MANAGER,
				"first_name": "NonManager",
				"send_welcome_email": 0,
				"roles": [{"role": "Employee"}],
			}).insert(ignore_permissions=True)

	def tearDown(self):
		frappe.set_user("Administrator")

	def test_get_daily_pnl_denied(self):
		frappe.set_user(TEST_NON_MANAGER)
		with self.assertRaises(frappe.PermissionError):
			financial.get_daily_pnl("2026-01-01", "Test Branch")

	def test_get_daily_pnl_dates_denied(self):
		frappe.set_user(TEST_NON_MANAGER)
		with self.assertRaises(frappe.PermissionError):
			financial.get_daily_pnl_dates("Test Branch")


class TestDailyPnlScope(unittest.TestCase):
	def setUp(self):
		self.session = self.enterContext(patch.object(frappe, "session", frappe._dict(user="user@example.com")))
		self.roles = self.enterContext(patch.object(frappe, "get_roles"))
		self.value = self.enterContext(patch.object(frappe.db, "get_value", side_effect=self.lookup))
		self.assigned_branch = "Main"

	def lookup(self, doctype, filters, field):
		if doctype == "Employee":
			self.assertEqual((filters, field), ({"user_id": self.session.user}, "branch"))
			return self.assigned_branch
		self.assertEqual(doctype, "URY Daily P and L")
		return None

	def test_full_roles_can_read_without_employee_assignment(self):
		for role in ("Finance", "Finance Manager", "URY Finance", "Inventory Manager", "System Manager"):
			with self.subTest(role=role):
				self.roles.return_value = [role]
				self.assertFalse(financial.get_daily_pnl("2026-01-01", "Other")["exists"])

	def test_administrator_identity_can_read(self):
		self.session.user = "Administrator"
		self.roles.return_value = []
		self.assertFalse(financial.get_daily_pnl("2026-01-01", "Other")["exists"])

	def test_manager_cashier_can_read_assigned_branch(self):
		self.roles.return_value = ["URY Manager", "URY Cashier"]
		self.assertFalse(financial.get_daily_pnl("2026-01-01", "Main")["exists"])

	def test_manager_must_supply_a_branch(self):
		self.roles.return_value = ["URY Manager"]
		for kwargs in ({}, {"branch": None}, {"branch": ""}, {"branch": "   "}):
			with self.subTest(kwargs=kwargs), self.assertRaises(frappe.PermissionError):
				financial.get_daily_pnl(date="2026-01-01", **kwargs)
		self.assertFalse(any(call.args[0] == "URY Daily P and L" for call in self.value.call_args_list))

	def test_finance_must_supply_a_nonblank_branch(self):
		self.roles.return_value = ["Finance"]
		for kwargs in ({}, {"branch": "   "}):
			with self.subTest(kwargs=kwargs), self.assertRaises(frappe.ValidationError):
				financial.get_daily_pnl(date="2026-01-01", **kwargs)
		self.value.assert_not_called()

	def test_manager_requires_matching_employee_branch(self):
		self.roles.return_value = ["URY Manager", "URY Cashier"]
		for self.assigned_branch in ("Other", None):
			with self.subTest(assigned=self.assigned_branch), self.assertRaises(frappe.PermissionError):
				financial.get_daily_pnl("2026-01-01", "Main")
		self.assertFalse(any(call.args[0] == "URY Daily P and L" for call in self.value.call_args_list))

	def test_operational_and_department_roles_denied_before_pnl_lookup(self):
		for role in ("URY Admin", "Manager", "Chef", "URY Cashier", "URY Captain", "Department Manager"):
			self.roles.return_value = [role]
			with self.subTest(role=role), self.assertRaises(frappe.PermissionError):
				financial.get_daily_pnl("2026-01-01", "Main")
		self.assertFalse(any(call.args[0] == "URY Daily P and L" for call in self.value.call_args_list))
