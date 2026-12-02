# Copyright (c) 2026, Tridz Technologies Pvt. Ltd. and contributors
# See license.txt
"""Whole-till closing on the real v16 lifecycle (database-backed).

One open till, two cashiers (a waiter and the till holder) each create and
submit a POS Invoice. The till holder submits the POS Closing Entry. Every
submitted, unconsolidated invoice of the till must be consolidated through
URY's ``CustomPOSInvoiceMergeLog`` -- not only the invoices the closing user
created, which is what v16's owner-based ``populate_pos_transactions`` and
ERPNext's own ``validate_pos_invoices`` owner check select.

Same convention as ``ury_pos/test_e2e_p0_p1_flow.py``: real Branch, POS
Profile, Users and POS Opening Entry; the class rolls back afterwards.
"""

import frappe
from frappe.tests import IntegrationTestCase

from ury.ury.class_overrides.pos_invoice_merge_log import CustomPOSInvoiceMergeLog

COMPANY = "_Test Company"
BRANCH = "_Test Two Cashier Close Branch"
ROOM = "_Test Two Cashier Close Room"
RESTAURANT = "_Test Two Cashier Close Restaurant"
POS_PROFILE = "_Test Two Cashier Close Profile"
CUSTOMER = "_Test Two Cashier Close Customer"
ITEM = "_Test Non Stock Item"
HOLDER = "two-cashier-close-holder@example.com"
WAITER = "two-cashier-close-waiter@example.com"
# ERPNext init_user_and_profile role set (test_pos_closing_entry.py).
ROLES = ("Accounts Manager", "Accounts User", "Sales Manager", "Stock User", "Item Manager")


class TestClosingConsolidatesEveryCashier(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		frappe.set_user("Administrator")
		frappe.db.set_single_value("POS Settings", "invoice_type", "POS Invoice")
		# URY's POS Invoice stock check is out of scope here; stock is not under test.
		cls._negative_stock = frappe.db.get_single_value("Stock Settings", "allow_negative_stock")
		frappe.db.set_single_value("Stock Settings", "allow_negative_stock", 1)
		for email in (HOLDER, WAITER):
			cls._make_user(email)
		cls._make_masters()
		cls._make_room_and_restaurant()
		cls.profile = cls._make_pos_profile()

	@classmethod
	def tearDownClass(cls):
		frappe.set_user("Administrator")
		frappe.db.set_single_value("Stock Settings", "allow_negative_stock", cls._negative_stock)
		super().tearDownClass()

	@classmethod
	def _make_user(cls, email):
		if not frappe.db.exists("User", email):
			frappe.get_doc(
				{
					"doctype": "User",
					"email": email,
					"first_name": email.split("@")[0],
					"send_welcome_email": 0,
				}
			).insert(ignore_permissions=True)
		frappe.get_doc("User", email).add_roles(*ROLES)

	@classmethod
	def _make_masters(cls):
		if not frappe.db.exists("Branch", BRANCH):
			branch = frappe.get_doc({"doctype": "Branch", "branch": BRANCH})
			branch.flags.ignore_mandatory = True
			branch.insert(ignore_permissions=True)
		if not frappe.db.exists("Customer", CUSTOMER):
			frappe.get_doc(
				{
					"doctype": "Customer",
					"customer_name": CUSTOMER,
					"customer_group": "Individual",
					"territory": "All Territories",
				}
			).insert(ignore_permissions=True, ignore_mandatory=True)

	@classmethod
	def _make_room_and_restaurant(cls):
		if not frappe.db.exists("URY Room", ROOM):
			frappe.get_doc({"doctype": "URY Room", "name": ROOM, "branch": BRANCH}).insert(
				ignore_permissions=True
			)
		if not frappe.db.exists("URY Restaurant", RESTAURANT):
			frappe.get_doc(
				{
					"doctype": "URY Restaurant",
					"name": RESTAURANT,
					"company": COMPANY,
					"invoice_series_prefix": "TCC",
					"branch": BRANCH,
					"default_room": ROOM,
				}
			).insert(ignore_permissions=True)

	@classmethod
	def _make_pos_profile(cls):
		if frappe.db.exists("POS Profile", POS_PROFILE):
			frappe.delete_doc("POS Profile", POS_PROFILE, ignore_permissions=True, force=1)
		profile = frappe.get_doc(
			{
				"doctype": "POS Profile",
				"name": POS_PROFILE,
				"company": COMPANY,
				"currency": "INR",
				"warehouse": "_Test Warehouse - _TC",
				"cost_center": "_Test Cost Center - _TC",
				"income_account": "Sales - _TC",
				"expense_account": "Cost of Goods Sold - _TC",
				"write_off_account": "_Test Write Off - _TC",
				"write_off_cost_center": "_Test Cost Center - _TC",
				"selling_price_list": "Standard Selling",
				"branch": BRANCH,
				"restaurant": RESTAURANT,
			}
		)
		profile.append("payments", {"mode_of_payment": "Cash", "default": 1})
		profile.append("applicable_for_users", {"user": HOLDER, "default": 1})
		profile.append("applicable_for_users", {"user": WAITER})
		profile.insert(ignore_permissions=True)
		return profile

	def _open_till(self):
		entry = frappe.new_doc("POS Opening Entry")
		entry.pos_profile = POS_PROFILE
		entry.user = HOLDER
		entry.company = COMPANY
		entry.period_start_date = frappe.utils.add_to_date(frappe.utils.now_datetime(), minutes=-5)
		entry.posting_date = frappe.utils.nowdate()
		entry.branch = BRANCH
		entry.restaurant = RESTAURANT
		entry.set("balance_details", [{"mode_of_payment": "Cash", "opening_amount": 0}])
		entry.insert(ignore_permissions=True)
		entry.submit()
		return entry

	def _bill_as(self, user, rate, item=ITEM, posting_at=None):
		price = frappe.db.get_value(
			"Item Price", {"item_code": item, "price_list": "Standard Selling"}, "name"
		)
		if price:
			frappe.db.set_value("Item Price", price, "price_list_rate", rate)
		else:
			frappe.get_doc(
				{
					"doctype": "Item Price",
					"item_code": item,
					"price_list": "Standard Selling",
					"price_list_rate": rate,
				}
			).insert()
		frappe.set_user(user)
		try:
			invoice = frappe.new_doc("POS Invoice")
			invoice.pos_profile = POS_PROFILE
			invoice.company = COMPANY
			invoice.customer = CUSTOMER
			invoice.is_pos = 1
			if posting_at:
				invoice.set_posting_time = 1
				invoice.posting_date, invoice.posting_time = posting_at.split()
			invoice.append(
				"items",
				{
					"item_code": item,
					"qty": 1,
					"rate": rate,
					"price_list_rate": rate,
					"income_account": "Sales - _TC",
					"cost_center": "_Test Cost Center - _TC",
				},
			)
			invoice.append("payments", {"mode_of_payment": "Cash", "amount": rate})
			invoice.insert(ignore_permissions=True)
			invoice.submit()
		finally:
			frappe.set_user("Administrator")
		return invoice

	def test_closing_consolidates_both_cashiers_invoices_through_custom_merge_log(self):
		opening = self._open_till()
		holder_bill = self._bill_as(HOLDER, 300)
		waiter_bill = self._bill_as(WAITER, 200)
		self.assertEqual((holder_bill.owner, waiter_bill.owner), (HOLDER, WAITER))

		frappe.set_user(HOLDER)
		try:
			closing = frappe.new_doc("POS Closing Entry")
			closing.pos_opening_entry = opening.name
			closing.pos_profile = POS_PROFILE
			closing.company = COMPANY
			closing.user = HOLDER
			closing.period_start_date = opening.period_start_date
			closing.period_end_date = frappe.utils.now_datetime()
			closing.posting_date = frappe.utils.nowdate()
			closing.posting_time = frappe.utils.nowtime()
			closing.append(
				"payment_reconciliation",
				{"mode_of_payment": "Cash", "opening_amount": 0, "closing_amount": 500},
			)
			closing.insert(ignore_permissions=True)
			closing.submit()
		finally:
			frappe.set_user("Administrator")

		closing.reload()
		self.assertEqual(
			sorted(row.pos_invoice for row in closing.pos_invoices),
			sorted([holder_bill.name, waiter_bill.name]),
		)
		self.assertEqual(closing.grand_total, 500)
		self.assertEqual(closing.payment_reconciliation[0].expected_amount, 500)

		merge_logs = frappe.get_all(
			"POS Invoice Merge Log", filters={"pos_closing_entry": closing.name}, pluck="name"
		)
		self.assertTrue(merge_logs, "the closing must create a POS Invoice Merge Log")
		for name in merge_logs:
			self.assertIsInstance(frappe.get_doc("POS Invoice Merge Log", name), CustomPOSInvoiceMergeLog)

		for bill in (holder_bill, waiter_bill):
			consolidated = frappe.db.get_value("POS Invoice", bill.name, "consolidated_invoice")
			self.assertTrue(consolidated, f"{bill.owner}'s invoice must be consolidated")

	def test_cross_midnight_sales_returns_and_gl(self):
		self._check_daily_vouchers([1, 1])

	def test_queued_cross_midnight_sales_returns_and_gl(self):
		self._check_daily_vouchers([2, 3])

	def _check_daily_vouchers(self, counts):
		from erpnext.accounts.doctype.pos_invoice.pos_invoice import make_sales_return

		frappe.db.savepoint("daily_vouchers")
		self.addCleanup(frappe.db.rollback, save_point="daily_vouchers")
		days = ["2026-12-01", "2026-12-02"]
		opening = self._open_till()
		bills = []
		for day, amount, count in zip(days, [38000, 4200], counts, strict=True):
			for _ in range(count):
				sale = self._bill_as(HOLDER, amount)
				refund = make_sales_return(sale.name)
				refund.insert(ignore_permissions=True).submit()
				bills.extend([(sale, day, amount * count), (refund, day, -amount * count)])

		# Recreate the already-submitted transaction history before running the real close.
		opening.db_set("period_start_date", days[0] + " 08:00:00")
		for bill, day, amount in bills:
			bill.db_set({"posting_date": day, "posting_time": "11:00:00" if amount < 0 else "10:00:00"})

		closing = frappe.new_doc("POS Closing Entry")
		closing.update(
			dict(
				pos_opening_entry=opening.name,
				pos_profile=POS_PROFILE,
				company=COMPANY,
				user=HOLDER,
				period_start_date=opening.period_start_date,
				period_end_date=days[1] + " 18:00:00",
				posting_date=days[1],
				posting_time="18:00:00",
			)
		)
		closing.append("payment_reconciliation", {"mode_of_payment": "Cash", "closing_amount": 0})
		closing.insert(ignore_permissions=True).submit()
		vouchers = set()
		for bill, day, amount in bills:
			voucher = frappe.get_doc("Sales Invoice", bill.reload().consolidated_invoice)
			vouchers.add(voucher.name)
			self.assertEqual((str(voucher.posting_date), voucher.grand_total), (day, amount))
			gl = frappe.get_all(
				"GL Entry",
				filters={
					"voucher_type": "Sales Invoice",
					"voucher_no": voucher.name,
					"account": "Sales - _TC",
					"is_cancelled": 0,
				},
				fields=["posting_date", "credit", "debit"],
			)
			self.assertEqual({str(row.posting_date) for row in gl}, {day})
			self.assertEqual(sum(row.credit - row.debit for row in gl), amount)
		self.assertEqual(len(vouchers), 4)
		closing.cancel()
		for bill, _, _ in bills:
			self.assertFalse(bill.reload().consolidated_invoice)
		for name in vouchers:
			self.assertEqual(frappe.db.get_value("Sales Invoice", name, "docstatus"), 2)

	def test_cross_midnight_close_deducts_stock_after_receipt(self):
		from datetime import datetime

		from erpnext.stock.doctype.stock_entry.stock_entry_utils import make_stock_entry

		frappe.db.savepoint("stock_close")
		self.addCleanup(frappe.db.rollback, save_point="stock_close")
		frappe.db.set_single_value("Stock Settings", "allow_negative_stock", 0)
		item = frappe.get_doc(
			dict(
				doctype="Item",
				item_code="_Test Overnight Stock",
				item_group="All Item Groups",
				stock_uom="Nos",
				is_stock_item=1,
			)
		).insert()
		warehouse = self.profile.warehouse
		make_stock_entry(
			company=COMPANY,
			item_code=item.name,
			qty=5,
			rate=100,
			to_warehouse=warehouse,
			expense_account=self.profile.expense_account,
			posting_date="2026-12-01",
			posting_time="10:00:00",
		)
		opening = self._open_till()
		opening.db_set("period_start_date", "2026-12-01 09:00:00")
		sale = self._bill_as("Administrator", 200, item=item.name, posting_at="2026-12-01 21:00:00")
		self.assertEqual(
			frappe.utils.get_datetime(f"{sale.posting_date} {sale.posting_time}"), datetime(2026, 12, 1, 21)
		)

		closing = frappe.new_doc("POS Closing Entry")
		closing.update(
			dict(
				pos_opening_entry=opening.name,
				pos_profile=POS_PROFILE,
				company=COMPANY,
				user=HOLDER,
				period_start_date=opening.period_start_date,
				period_end_date="2026-12-02 01:30:00",
				posting_date="2026-12-02",
				posting_time="01:30:00",
			)
		)
		closing.append("payment_reconciliation", {"mode_of_payment": "Cash", "closing_amount": 200})
		closing.insert(ignore_permissions=True).submit()
		voucher = sale.reload().consolidated_invoice
		self.assertEqual(frappe.db.get_value("Sales Invoice", voucher, "update_stock"), 1)
		entries = frappe.get_all(
			"Stock Ledger Entry",
			filters={"item_code": item.name, "warehouse": warehouse, "is_cancelled": 0},
			fields=["posting_datetime", "actual_qty", "qty_after_transaction", "voucher_no"],
			order_by="posting_datetime",
		)
		self.assertEqual(
			[(row.posting_datetime, row.actual_qty, row.qty_after_transaction) for row in entries],
			[(datetime(2026, 12, 1, 10), 5, 5), (datetime(2026, 12, 1, 21), -1, 4)],
		)
		self.assertEqual(entries[1].voucher_no, voucher)

	def test_cross_midnight_refund_before_final_sale(self):
		from datetime import datetime

		from erpnext.accounts.doctype.pos_invoice.pos_invoice import make_sales_return

		frappe.db.savepoint("early_refund")
		self.addCleanup(frappe.db.rollback, save_point="early_refund")
		opening = self._open_till()
		opening.db_set("period_start_date", "2026-12-01 09:00:00")
		first = self._bill_as("Administrator", 200, posting_at="2026-12-01 10:00:00")
		refund = make_sales_return(first.name)
		refund.update(dict(set_posting_time=1, posting_date="2026-12-01", posting_time="11:00:00"))
		refund.insert(ignore_permissions=True).submit()
		last = self._bill_as("Administrator", 300, posting_at="2026-12-01 21:00:00")

		closing = frappe.new_doc("POS Closing Entry")
		closing.update(
			dict(
				pos_opening_entry=opening.name,
				pos_profile=POS_PROFILE,
				company=COMPANY,
				user=HOLDER,
				period_start_date=opening.period_start_date,
				period_end_date="2026-12-02 01:30:00",
				posting_date="2026-12-02",
				posting_time="01:30:00",
			)
		)
		closing.append("payment_reconciliation", {"mode_of_payment": "Cash", "closing_amount": 300})
		closing.insert(ignore_permissions=True).submit()

		sale = frappe.get_doc("Sales Invoice", first.reload().consolidated_invoice)
		credit = frappe.get_doc("Sales Invoice", refund.reload().consolidated_invoice)
		self.assertEqual(last.reload().consolidated_invoice, sale.name)
		self.assertEqual(credit.return_against, sale.name)
		for voucher, total in ((sale, 500), (credit, -200)):
			self.assertEqual((voucher.docstatus, voucher.grand_total), (1, total))
			self.assertEqual(
				frappe.utils.get_datetime(f"{voucher.posting_date} {voucher.posting_time}"),
				datetime(2026, 12, 1, 21),
			)
