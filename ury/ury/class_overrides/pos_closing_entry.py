from itertools import groupby

import frappe
from erpnext.accounts.doctype.pos_closing_entry.pos_closing_entry import POSClosingEntry
from erpnext.accounts.doctype.pos_invoice_merge_log import pos_invoice_merge_log as merge
from frappe import _
from frappe.utils import getdate


class CustomPOSClosingEntry(POSClosingEntry):
	def consolidate(self):
		def posting_date(row):
			return getdate(
				row.posting_date or frappe.db.get_value("POS Invoice", row.pos_invoice, "posting_date")
			)

		# ERPNext's worker iterates customer -> dimension -> rows. Subdivide by day
		# before passing it the complete close, so it commits and closes the till once.
		groups = {}
		for day, rows in groupby(sorted(self.pos_invoices, key=posting_date), key=posting_date):
			for customer, dimensions in merge.get_invoice_customer_map(rows).items():
				buckets = groups.setdefault(customer, {})
				for dimension, invoices in dimensions.items():
					# Closing and merge log use the same child DocType. Give
					# the worker fresh rows so both parents retain their links.
					buckets[f"{day}/{dimension}"] = [
						frappe._dict(
							pos_invoice=row.pos_invoice,
							customer=customer,
							posting_date=day,
							grand_total=row.grand_total,
							is_return=row.is_return,
							return_against=row.return_against,
						)
						for row in invoices
					]

		if len(self.pos_invoices) >= 10:
			self.set_status(update=True, status="Queued")
			merge.enqueue_job(merge.create_merge_logs, invoice_by_customer=groups, closing_entry=self)
		else:
			merge.create_merge_logs(groups, self)

	def on_submit(self):
		self.consolidate()
		frappe.publish_realtime(
			f"poe_{self.pos_opening_entry}",
			message={"operation": "Closed", "doc": self},
			docname=f"POS Opening Entry/{self.pos_opening_entry}",
		)
		self.update_sales_invoices_closing_entry()

	def unconsolidate(self):
		# Unwind credit notes before the earlier consolidated invoices they reverse.
		logs = frappe.get_all(
			"POS Invoice Merge Log",
			filters={"pos_closing_entry": self.name},
			order_by="creation desc",
			pluck="name",
		)
		if len(self.pos_invoices) >= 10:
			self.ignore_linked_doctypes = ("POS Invoice Merge Log", "Sales Invoice")
			self.set_status(update=True, status="Queued")
			merge.enqueue_job(merge.cancel_merge_logs, merge_logs=logs, closing_entry=self)
		else:
			merge.cancel_merge_logs(logs, self)

	def on_cancel(self):
		self.unconsolidate()
		self.update_sales_invoices_closing_entry(cancel=True)

	@frappe.whitelist(methods=["POST"])
	def retry(self):
		self.load_from_db()
		if self.docstatus == 0 or self.status != "Failed":
			frappe.throw(_("Only a POS Closing Entry with status Failed can be retried"))
		if self.docstatus == 2:
			self.check_permission("cancel")
			self.check_pce_is_cancellable()
			self.unconsolidate()
		else:
			self.check_permission("submit")
			self.validate_session_invoices_are_included()
			self.consolidate()
