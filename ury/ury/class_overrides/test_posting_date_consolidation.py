"""Exercise the registered closing controller and the v16 worker payload without a site."""

import importlib
import unittest
from datetime import date, time, timedelta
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
		controller = (
			getattr(importlib.import_module(path.rsplit(".", 1)[0]), path.rsplit(".", 1)[1])
			if path
			else POSClosingEntry
		)
		closing = object.__new__(controller)
		rows = [
			frappe._dict(
				pos_invoice=str(i),
				customer="Guest",
				posting_date=day,
				grand_total=amount,
				is_return=int(amount < 0),
			)
			for i, (day, amount) in enumerate(zip(dates, amounts, strict=True))
		]
		closing.__dict__.update(
			pos_invoices=rows,
			posting_date=SECOND,
			pos_opening_entry="Open",
			sales_invoices=[],
			set_status=Mock(),
		)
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
			for source_day, close_time, expected in (
				(FIRST, "01:30:00", time(21)),
				(SECOND, "19:00:00", time(21)),
				(SECOND, "22:15:00", time(22, 15)),
				(SECOND, None, time(21)),
			):
				with self.subTest(is_return=is_return, source_day=source_day, close_time=close_time):
					log = object.__new__(CustomPOSInvoiceMergeLog)
					document = frappe._dict(name="Consolidated", save=Mock(), submit=Mock())
					log.__dict__.update(
						posting_date=source_day,
						posting_time="01:30:00",
						pos_invoices=[],
						pos_closing_entry="Closing",
						get_new_sales_invoice=lambda: document,
						merge_pos_invoice_into=lambda target, rows: target,
					)
					source = [
						frappe._dict(name="Later", posting_date=source_day, posting_time=timedelta(hours=21)),
						frappe._dict(name="Earlier", posting_date=source_day, posting_time="20:00:00"),
					]
					closing = frappe._dict(posting_date=SECOND, posting_time=close_time)
					with patch.object(frappe, "db", Mock()) as db:
						db.get_value.return_value = closing
						if is_return:
							log.process_merging_into_credit_notes({"Original": source})
							self.assertEqual(document.return_against, "Original")
						else:
							log.process_merging_into_sales_invoice(source)
					document.submit.assert_called_once()
					self.assertEqual(document.posting_date, source_day)
					self.assertEqual(document.posting_time, expected)
