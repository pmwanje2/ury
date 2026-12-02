import unittest
from datetime import date, time
from unittest.mock import Mock, patch

import frappe

from ury.ury.class_overrides.pos_invoice_merge_log import CustomPOSInvoiceMergeLog


class TestCustomPOSInvoiceMergeLog(unittest.TestCase):
	def setUp(self):
		self.enterContext(patch.object(frappe, "db", Mock()))
		self.enterContext(patch("frappe.translate.get_all_translations", return_value={}))

	def test_configured_closing_time_preserves_invoice_date(self):
		log = object.__new__(CustomPOSInvoiceMergeLog)
		log.pos_closing_entry = "Closing"
		log.pos_invoices = [frappe._dict(pos_invoice="POS", posting_date=date(2026, 12, 1))]
		log.posting_time = "14:30:00"
		log.posting_date = date(2026, 12, 2)

		def value(doctype, name, field):
			if (doctype, name, field) == ("POS Closing Entry", "Closing", "pos_profile"):
				return "Till"
			self.assertEqual((doctype, name, field), ("POS Profile", "Till", "custom_sales_closing_time"))
			return "23:00:00"

		with (
			patch("frappe.db.has_column", side_effect=lambda dt, field: field == "custom_sales_closing_time"),
			patch("frappe.db.get_value", side_effect=value),
			patch(
				"erpnext.accounts.doctype.pos_invoice_merge_log.pos_invoice_merge_log.POSInvoiceMergeLog.validate"
			),
		):
			log.validate()
		self.assertEqual(log.posting_date, date(2026, 12, 1))
		self.assertEqual(log.posting_time, time(23))

	def test_foreign_currency_consolidation_preserves_invoice_or_party_receivable_account(self):
		accounts = {
			"Debtors - MHL": frappe._dict(
				company="Maximus Hospitality Ltd",
				account_type="Receivable",
				account_currency="UGX",
				is_group=0,
				disabled=0,
			),
			"Debtors USD - MHL": frappe._dict(
				company="Maximus Hospitality Ltd",
				account_type="Receivable",
				account_currency="USD",
				is_group=0,
				disabled=0,
			),
		}

		def mock_get_value(doctype, filters, fieldname=None, as_dict=False, **kwargs):
			if doctype == "Account":
				acct = accounts.get(filters)
				if not acct:
					return None
				if as_dict:
					return acct
				if isinstance(fieldname, str):
					return acct.get(fieldname)
			if doctype == "Customer" and fieldname == "customer_group":
				return "Individual"
			return None

		def mock_get_all(doctype, filters=None, pluck=None, **kwargs):
			if doctype == "Party Account" and filters and filters.get("parent") == "USD Guest":
				return ["Debtors USD - MHL"]
			return []

		merge_log = object.__new__(CustomPOSInvoiceMergeLog)
		merge_log.company = "Maximus Hospitality Ltd"
		merge_log.customer = "Walk-in"

		with (
			patch("frappe.get_cached_value", return_value="UGX"),
			patch("frappe.db.get_value", side_effect=mock_get_value),
			patch("frappe.get_all", side_effect=mock_get_all),
			patch("frappe.db.get_single_value", return_value=0),
			patch(
				"ury.ury.class_overrides.pos_invoice_merge_log.get_party_gle_currency",
				return_value=None,
			),
		):
			# 1. Source POS Invoice carries USD debit_to while consolidated SI defaulted to UGX Debtors.
			si_from_pos = frappe._dict(
				company="Maximus Hospitality Ltd",
				customer="Walk-in",
				currency="USD",
				debit_to="Debtors - MHL",
				party_account_currency="UGX",
			)
			merge_log._resolve_consolidated_receivable_account(
				si_from_pos, [frappe._dict(debit_to="Debtors USD - MHL", currency="USD")]
			)
			self.assertEqual(si_from_pos.debit_to, "Debtors USD - MHL")
			self.assertEqual(si_from_pos.party_account_currency, "USD")

			# 2. Source POS Invoice had UGX Debtors, but Customer carries a USD Party Account.
			si_from_party = frappe._dict(
				company="Maximus Hospitality Ltd",
				customer="USD Guest",
				currency="USD",
				debit_to="Debtors - MHL",
				party_account_currency="UGX",
			)
			merge_log._resolve_consolidated_receivable_account(
				si_from_party, [frappe._dict(debit_to="Debtors - MHL", currency="USD")]
			)
			self.assertEqual(si_from_party.debit_to, "Debtors USD - MHL")
			self.assertEqual(si_from_party.party_account_currency, "USD")

			# 3. Neither USD receivable nor Accounts Settings flag enabled -> actionable coded error.
			si_bad = frappe._dict(
				company="Maximus Hospitality Ltd",
				customer="Walk-in",
				currency="USD",
				debit_to="Debtors - MHL",
				party_account_currency="UGX",
			)

			def throw(message):
				raise frappe.ValidationError(message)

			with (
				patch("frappe.throw", side_effect=throw),
				self.assertRaisesRegex(frappe.ValidationError, r"\[POS-CLOSE-FOREIGN-RECEIVABLE\]"),
			):
				merge_log._resolve_consolidated_receivable_account(
					si_bad, [frappe._dict(debit_to="Debtors - MHL", currency="USD")]
				)

	def test_process_merging_into_credit_notes_sets_consolidated_credit_note_and_return_map(self):
		"""ERPNext v16 POSInvoiceMergeLog.update_pos_invoices expects credit_notes as {cn_name: [pos_inv_names]}
		and requires self.consolidated_credit_note to be populated so return POS Invoices link to their credit note."""
		mock_credit_note = frappe._dict(
			name="ACC-SINV-RET-2026-00001",
			save=lambda: None,
			submit=lambda: None,
		)
		ret_pos_1 = frappe._dict(
			name="POS-RET-0001", is_return=1, posting_date=date(2026, 12, 1), posting_time="21:00:00"
		)
		ret_pos_2 = frappe._dict(
			name="POS-RET-0002", is_return=1, posting_date=date(2026, 12, 1), posting_time="21:00:00"
		)

		with patch("frappe.db.has_column", return_value=False):
			merge_log = object.__new__(CustomPOSInvoiceMergeLog)
			merge_log.posting_date = date(2026, 12, 2)
			merge_log.posting_time = time(14)
			merge_log.get_new_sales_invoice = lambda: mock_credit_note
			merge_log.merge_pos_invoice_into = lambda sinv, data: sinv

			credit_notes = merge_log.process_merging_into_credit_notes(
				{"ACC-SINV-2026-00001": [ret_pos_1, ret_pos_2]}
			)

			self.assertEqual(merge_log.consolidated_credit_note, "ACC-SINV-RET-2026-00001")
			self.assertEqual(
				credit_notes,
				{"ACC-SINV-RET-2026-00001": ["POS-RET-0001", "POS-RET-0002"]},
			)
