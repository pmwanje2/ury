"""Exercise the registered closing controller and the v16 worker payload without a site."""

import importlib
import unittest
from datetime import date
from unittest.mock import Mock, patch

import frappe
from erpnext.accounts.doctype.pos_closing_entry.pos_closing_entry import POSClosingEntry
from erpnext.accounts.doctype.pos_invoice_merge_log import pos_invoice_merge_log as native

from ury import hooks
from ury.ury.class_overrides.pos_invoice_merge_log import CustomPOSInvoiceMergeLog

FIRST = date(2026, 12, 1)
SECOND = date(2026, 12, 2)


class TestPostingDateConsolidation(unittest.TestCase):
	def check_closing(self, amounts, dates):
		path = hooks.override_doctype_class.get("POS Closing Entry")
		controller = getattr(importlib.import_module(path.rsplit(".", 1)[0]), path.rsplit(".", 1)[1]) if path else POSClosingEntry
		closing = object.__new__(controller)
		rows = [
			frappe._dict(pos_invoice=str(i), customer="Guest", posting_date=day,
			             grand_total=amount, is_return=int(amount < 0))
			for i, (day, amount) in enumerate(zip(dates, amounts, strict=True))
		]
		closing.__dict__.update(pos_invoices=rows, posting_date=SECOND, pos_opening_entry="Open",
		                        sales_invoices=[], set_status=Mock())
		with (
			patch.object(native, "get_checks_for_pl_and_bs_accounts", return_value=[]),
			patch.object(frappe, "db", Mock()) as db,
			patch.object(frappe, "publish_realtime"),
			patch.object(frappe, "in_test", False),
			patch.object(native, "enqueue_job") as enqueue,
			patch.object(native, "create_merge_logs") as worker,
		):
			db.get_value.return_value = {"cost_center": "Room", "project": None}
			closing.on_submit()
			if len(rows) >= 10:
				enqueue.assert_called_once()
				worker.assert_not_called()
				call = enqueue.call_args
				call.args[0](**call.kwargs)
			else:
				enqueue.assert_not_called()
			args, kwargs = worker.call_args
			groups = args[0] if args else kwargs["invoice_by_customer"]
			self.assertEqual(
				[[r.pos_invoice for r in group] for group in groups["Guest"].values()],
				[[r.pos_invoice for r in rows if r.posting_date == day] for day in sorted(set(dates))],
			)

	def test_sales_split(self):
		self.check_closing([4200, 38000, 800], [SECOND, FIRST, SECOND])

	def test_returns_split(self):
		self.check_closing([-38000, -4200], [FIRST, SECOND])

	def test_ten_invoices_queue_one_close(self):
		self.check_closing([100] * 10, [FIRST, SECOND] * 5)

	def test_submitted_documents_use_source_date(self):
		for is_return in (False, True):
			with self.subTest(is_return=is_return):
				log = object.__new__(CustomPOSInvoiceMergeLog)
				document = frappe._dict(name="Consolidated", save=Mock(), submit=Mock())
				log.__dict__.update(posting_date=SECOND, posting_time="18:00:00", pos_invoices=[],
				                    pos_closing_entry=None, get_new_sales_invoice=lambda: document,
				                    merge_pos_invoice_into=lambda target, rows: target)
				source = [frappe._dict(name="POS", posting_date=FIRST)]
				if is_return:
					log.process_merging_into_credit_notes({"Original": source})
					self.assertEqual(document.return_against, "Original")
				else:
					log.process_merging_into_sales_invoice(source)
				document.submit.assert_called_once()
				self.assertEqual(document.posting_date, FIRST)
