from itertools import groupby

import frappe
from erpnext.accounts.doctype.pos_closing_entry.pos_closing_entry import POSClosingEntry
from erpnext.accounts.doctype.pos_invoice_merge_log import pos_invoice_merge_log as merge
from frappe.utils import getdate


class CustomPOSClosingEntry(POSClosingEntry):
	def load_doc_before_save(self, *, raise_exception=False):
		# Desk's run_doc_method checks the timestamp before calling retry. The
		# parent implementation takes a closing row lock during that check.
		if self.name and not self.is_new():
			opening = frappe.db.get_value("POS Closing Entry", self.name, "pos_opening_entry")
			if opening:
				frappe.db.get_value("POS Opening Entry", opening, "name", for_update=True)
		return super().load_doc_before_save(raise_exception=raise_exception)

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
		self.flags.pos_posting_started = True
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

	# Shadow ERPNext's whitelisted method. Desk must use the status-only RPC,
	# because run_doc_method also serializes the whole document on success.
	def retry(self):
		from ury.ury_pos.till_controls import _retry_existing_closing

		opening = frappe.db.get_value("POS Closing Entry", self.name, "pos_opening_entry")
		return _retry_existing_closing(opening, closing_name=self.name)

	def _run_consolidation_retry(self):
		if self.docstatus == 2:
			self.unconsolidate()
		else:
			self.consolidate()

# Fields needed by the Desk form for identification, lifecycle and retry. Financial
# child tables, free-text reasons and future custom fields stay off the blind response.
_BLIND_DESK_FIELDS = (
	"doctype", "name", "docstatus", "status", "owner", "creation", "modified", "modified_by",
	"company", "branch", "user", "pos_profile", "pos_opening_entry", "amended_from",
	"posting_date", "posting_time", "period_start_date", "period_end_date",
)


@frappe.whitelist()
def get_desk_document(doctype: str, name: str | int):
	from frappe.desk.form.load import getdoc

	result = getdoc(doctype, name)
	if doctype.casefold() != "pos closing entry" or result == [] or not frappe.response.get("docs"):
		return result

	from ury.ury_pos.till_controls import _blind_safe_close_error, _is_blind_masked_for_user

	doc = frappe.response.docs[-1]
	if not doc.docstatus or not _is_blind_masked_for_user(frappe.get_cached_doc("POS Profile", doc.pos_profile)):
		return result

	masked = {key: doc.get(key) for key in _BLIND_DESK_FIELDS}
	masked["error_message"] = _blind_safe_close_error(doc.error_message, blind=True)
	frappe.response.docs[-1] = masked
	# Desk also returns historical field values and titles of linked child rows.
	if docinfo := frappe.response.get("docinfo"):
		docinfo["versions"] = []
	frappe.response.pop("_link_titles", None)
	return result
