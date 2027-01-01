import unittest
from datetime import date, datetime, timedelta, timezone
from unittest.mock import Mock, patch
from zoneinfo import ZoneInfo

import frappe
from erpnext.accounts.doctype.pos_invoice.pos_invoice import POSInvoice
from erpnext.accounts.doctype.sales_invoice import sales_invoice
from frappe.utils import getdate

from ury.ury.class_overrides.pos_invoice import CustomPOSInvoice


class TestShiftWindow(unittest.TestCase):
	def setUp(self):
		self.enterContext(patch("ury.ury_pos.dayparts.get_system_timezone", return_value="UTC"))
		self.invoice = object.__new__(CustomPOSInvoice)
		self.enterContext(patch.object(frappe, "flags", frappe._dict()))
		self.invoice.flags = frappe._dict()
		self.invoice.pos_profile = "Bar"
		self.invoice.posting_date = "2026-11-24"
		self.invoice.posting_time = "00:30:00"
		self.invoice.set_posting_time = 1
		self.invoice.is_return = 0
		self.opening = frappe._dict(name="Bar shift", period_start_date="2026-11-23 22:00:00")
		self.entries = self.enterContext(patch.object(frappe, "get_all", return_value=[self.opening]))
		self.db = self.enterContext(patch.object(frappe, "db", new=Mock()))
		self.db.exists.return_value = False
		self.meta = self.enterContext(patch.object(frappe, "get_meta", return_value=Mock()))
		self.cutoff = self.enterContext(patch.object(frappe, "get_cached_value", return_value="04:00:00"))
		self.enterContext(patch.object(sales_invoice, "getdate", side_effect=lambda d=None: getdate(d) if d else date(2026, 11, 24)))
		self.enterContext(patch("frappe.translate.get_all_translations", return_value={}))
		self.enterContext(patch.object(frappe, "throw", side_effect=self.throw))

	@staticmethod
	def throw(msg, **kwargs):
		raise frappe.ValidationError(msg)

	def check_allowed(self):
		fields = ("posting_date", "posting_time", "set_posting_time")
		before = [getattr(self.invoice, field) for field in fields]
		self.invoice.validate_pos_opening_entry()
		self.assertEqual(before, [getattr(self.invoice, field) for field in fields])

	def check_refused(self, code="001"):
		with self.assertRaisesRegex(frappe.ValidationError, "POS-SHIFT-" + code):
			self.invoice.validate_pos_opening_entry()

	def validate_service_date(self, finalize_posting=None):
		with (
			patch("ury.ury.api.kitchen_ticket_history.protect_issued_bindings"),
			patch.object(CustomPOSInvoice, "_snapshot_authorized_pricing_rows", return_value={}),
			patch.object(POSInvoice, "validate", side_effect=finalize_posting or self.invoice.validate_posting_time),
		):
			self.invoice.validate()
		return str(self.invoice.get("custom_service_date"))

	def test_service_date_uses_start_of_day_cutoff(self):
		for cutoff, posting_time, day in (
			(None, "03:30:00", "2026-11-23"),
			(None, "04:00:00", "2026-11-24"),
			(None, "07:30:00", "2026-11-24"),
			("06:00:00", "05:59:59", "2026-11-23"),
			(timedelta(0), "00:00:00", "2026-11-24"),
		):
			self.cutoff.return_value = cutoff
			self.invoice.posting_time = posting_time
			self.assertEqual(self.validate_service_date(), day, (cutoff, posting_time))

	def test_offline_replay_uses_capture_time(self):
		from ury.ury_pos.business_date import mark_verified_replay

		capture = datetime(2026, 11, 24, 3, 30)
		self.invoice.flags = frappe._dict()
		mark_verified_replay(self.invoice, capture)
		self.invoice.ury_offline_captured_at = capture
		self.invoice.posting_time = "08:30:00"
		self.assertEqual(self.validate_service_date(), "2026-11-23")

	def test_service_date_empty_explicit_posting_time_is_midnight(self):
		self.invoice.set_posting_time = 1
		for value in (None, ""):
			self.invoice.posting_time = value
			self.check_allowed()
			self.assertEqual(self.validate_service_date(), "2026-11-23")

	def test_service_date_automatic_posting_during_repeated_hour(self):
		site = ZoneInfo("America/New_York")
		self.invoice.set_posting_time = 0
		self.invoice.posting_date = "2026-11-01"
		self.invoice.posting_time = "01:30:00"
		self.cutoff.return_value = "06:00:00"

		with (
			patch("ury.ury_pos.dayparts.get_system_timezone", return_value=site.key),
			patch("ury.ury_pos.dayparts.get_outlet_timezone", return_value="UTC"),
			patch.object(frappe.utils, "get_system_timezone", return_value=site.key),
			patch("ury.ury.class_overrides.pos_invoice.datetime", wraps=datetime) as clock,
		):
			for fold, expected in ((0, "2026-10-31"), (1, "2026-11-01")):
				clock.now.return_value = datetime(2026, 11, 1, 1, 30, tzinfo=site, fold=fold)
				self.assertEqual(self.validate_service_date(), expected, fold)
				self.assertEqual(self.invoice.posting_time, "01:30:00.000000")

	def test_service_date_automatic_posting_crossing_cutoff(self):
		self.invoice.set_posting_time = 0
		before_cutoff = datetime(2026, 11, 24, 3, 59, 59, 999999, tzinfo=timezone.utc)
		after_cutoff = before_cutoff + timedelta(microseconds=1)

		with (
			patch("ury.ury.class_overrides.pos_invoice.datetime", wraps=datetime) as clock,
			patch.object(frappe.utils, "get_system_timezone", return_value="UTC"),
		):
			clock.now.side_effect = [before_cutoff, after_cutoff]

			def finalize_posting():
				self.invoice.validate_posting_time()
				outlet_clock = self.enterContext(patch("ury.ury_pos.dayparts.datetime", wraps=datetime))
				outlet_clock.now.return_value = after_cutoff

			self.assertEqual(self.validate_service_date(finalize_posting), "2026-11-23")
			clock.now.assert_called_once_with(ZoneInfo("UTC"))
		self.assertEqual(self.invoice.posting_date, "2026-11-24")
		self.assertEqual(self.invoice.posting_time, "03:59:59.999999")
		self.assertEqual(self.invoice.set_posting_time, 0)

	def test_service_date_verified_capture_precedes_finalized_posting_time(self):
		from ury.ury_pos.business_date import mark_verified_replay

		self.invoice.flags = frappe._dict()
		mark_verified_replay(self.invoice, "2026-11-24T03:30:00Z")

		def finalize_posting():
			self.invoice.posting_time = "08:30:00"
			self.invoice.validate_posting_time()

		self.assertEqual(self.validate_service_date(finalize_posting), "2026-11-23")
		self.assertEqual(self.invoice.posting_time, "08:30:00")

	def test_service_date_independent_of_hotel_bd(self):
		self.configure_hotel("2026-11-23")
		self.invoice.custom_business_date = "2026-11-23"
		self.invoice.posting_time = "07:30:00"
		self.assertEqual(self.validate_service_date(), "2026-11-24")

	def test_submit_preserves_saved_service_date(self):
		self.invoice._doc_before_save = frappe._dict(custom_service_date="2026-11-22")
		self.invoice.docstatus = 1
		self.invoice.custom_service_date = "2026-11-25"
		self.assertEqual(self.validate_service_date(), "2026-11-22")

	def test_return_preflight_accepts_previous_evening_shift_until_cutoff(self):
		from ury.ury_pos import void_return_reopen as returns

		self.db.table_exists.return_value = True
		self.opening.custom_business_date = "2026-11-23"
		original = frappe._dict(pos_profile=self.invoice.pos_profile, company="Test Company")
		with (
			patch.object(frappe, "new_doc", return_value=self.invoice) as new_doc,
			patch.object(returns, "_now_dt", return_value=datetime(2026, 11, 24, 0, 30)),
			patch.object(self.invoice, "validate_pos_opening_entry", wraps=self.invoice.validate_pos_opening_entry) as validate,
		):
			shift = returns._require_open_shift_for_return(original)
		new_doc.assert_called_once_with("POS Invoice")
		validate.assert_called_once_with()
		self.assertEqual(self.invoice.is_return, 1)
		self.assertEqual(shift["business_date"], "2026-11-23")

	def test_automatic_cross_midnight(self):
		self.invoice.set_posting_time = 0
		self.check_allowed()

	def test_explicit_cross_midnight(self):
		self.check_allowed()

	def test_pre_cutoff_opening(self):
		self.opening.period_start_date = "2026-11-24 02:30:00"
		self.invoice.posting_time = "03:15:00"
		self.check_allowed()

	def test_cutoff_ends_business_day(self):
		self.invoice.posting_time = "04:00:00"
		self.check_refused("002")

	def test_midnight_cutoff(self):
		self.cutoff.return_value = timedelta(0)
		self.check_refused("002")

	def configure_hotel(self, business_date):
		values = {
			("POS Profile", "Bar", "branch"): "Harbour",
			("Branch", "Harbour", "custom_property"): "Harbour Hotel",
			("Property", "Harbour Hotel", "business_date"): business_date,
		}
		self.db.exists.side_effect = lambda table, name: table == "DocType" and name in {
			"POS Profile", "Branch", "Property",
		}
		self.db.get_value.side_effect = lambda *key: values[key]

	def test_same_calendar_day_after_cutoff(self):
		self.opening.period_start_date = "2026-11-24 02:30:00"
		self.invoice.posting_time = "05:15:00"
		self.check_refused("002")

	def test_missing_posting_date(self):
		self.invoice.posting_date = None
		with self.assertRaisesRegex(frappe.ValidationError, "POS-SHIFT-001: Posting date is required"):
			self.invoice.validate_pos_opening_entry()

	def test_night_audit_rollover_before_profile_cutoff(self):
		self.opening.custom_business_date = "2026-11-23"
		self.configure_hotel("2026-11-23")
		self.check_allowed()
		self.configure_hotel("2026-11-24")
		self.check_refused("002")

	def test_blank_property_date_uses_profile_cutoff(self):
		self.configure_hotel(None)
		self.check_allowed()
		self.invoice.posting_time = "04:00:00"
		self.check_refused("002")

	def test_matching_hotel_date(self):
		self.configure_hotel("2026-11-23")
		self.invoice.posting_time = "05:00:00"
		self.opening.custom_business_date = date(2026, 11, 23)
		self.check_allowed()
		self.configure_hotel("2026-11-24")
		self.invoice.custom_business_date = "2026-11-23"
		self.check_refused("002")

	def test_forged_invoice_date_matching_opening_cannot_extend_shift(self):
		self.opening.custom_business_date = "2026-11-23"
		self.invoice.posting_time = "05:00:00"
		self.invoice.custom_business_date = "2026-11-23"
		self.check_refused("002")

	def test_hotel_date_cannot_extend_stale_shift(self):
		self.opening.period_start_date = "2026-11-22 22:00:00"
		self.opening.custom_business_date = self.invoice.custom_business_date = "2026-11-22"
		self.check_refused("002")

	def test_before_opening(self):
		self.invoice.posting_date = "2026-11-23"
		self.invoice.posting_time = "21:30:00"
		self.check_refused("001: Posting time falls before open shift Bar shift started")

	def test_same_evening(self):
		self.invoice.posting_date = "2026-11-23"
		self.invoice.posting_time = "23:00:00"
		self.check_allowed()

	def test_return(self):
		self.invoice.is_return = 1
		self.invoice.posting_time = "01:15:00"
		self.check_allowed()

	def test_offline_validate_uses_verified_capture(self):
		capture = datetime(2026, 11, 24, 1, 30)
		self.invoice.flags = frappe._dict(ury_trusted_offline_capture=True, _ury_offline_posting_dt=capture)
		self.invoice.posting_time = "07:00:00"
		self.invoice.set_posting_time = 0
		with (
			patch("ury.ury.api.kitchen_ticket_history.protect_issued_bindings"),
			patch.object(CustomPOSInvoice, "_snapshot_authorized_pricing_rows", return_value={}),
			patch.object(POSInvoice, "validate", self.invoice.validate_pos_opening_entry),
		):
			self.invoice.validate()
		self.assertEqual(self.invoice.posting_date, capture.date())
		self.assertEqual(self.invoice.posting_time, capture.time())
		self.assertEqual(self.invoice.set_posting_time, 0)

	def test_inclusive_hotel_cap(self):
		self.configure_hotel("2026-11-23")
		self.opening.custom_business_date = "2026-11-23"
		self.invoice.posting_time = "22:00:00"
		self.check_allowed()
		self.invoice.posting_time = "22:00:00.000001"
		self.check_refused(r"001: Open shift Bar shift .*has exceeded 24 hours.*Close Shift")

	def test_opening_date_only_delegates(self):
		self.meta.side_effect = lambda doctype: Mock(has_field=lambda field: doctype == "POS Opening Entry")
		with self.assertRaisesRegex(frappe.ValidationError, "same day"):
			self.invoice.validate_pos_opening_entry()
		self.cutoff.assert_not_called()

	def test_null_cutoff_delegates(self):
		self.cutoff.return_value = None
		with self.assertRaisesRegex(frappe.ValidationError, "same day"):
			self.invoice.validate_pos_opening_entry()

	def test_empty_cutoff_delegates(self):
		self.cutoff.return_value = ""
		with self.assertRaisesRegex(frappe.ValidationError, "same day"):
			self.invoice.validate_pos_opening_entry()

	def test_hotel_calendar_without_cutoff(self):
		self.cutoff.return_value = None
		self.configure_hotel("2026-11-23")
		self.opening.custom_business_date = "2026-11-23"
		self.invoice.posting_time = "05:00:00"
		self.check_allowed()

	def test_unconfigured_defers_to_native_validator(self):
		self.meta.return_value.has_field.return_value = False
		with self.assertRaisesRegex(frappe.ValidationError, "same day"):
			self.invoice.validate_pos_opening_entry()

	def test_opening_selection(self):
		self.check_allowed()
		self.assertEqual(self.entries.call_args.kwargs["filters"], {
			"pos_profile": "Bar", "status": "Open", "docstatus": 1,
		})
		for entries in ([], [self.opening, self.opening]):
			with self.subTest(entries=entries):
				self.entries.return_value = entries
				self.check_refused()

	def test_same_afternoon_after_audit(self):
		self.opening.period_start_date = "2026-11-24 08:00:00"
		self.opening.custom_business_date = "2026-11-23"
		self.invoice.posting_time = "15:09:00"
		self.configure_hotel("2026-11-24")
		self.check_refused("002")

	def configure_completed_audit(self):
		self.configure_hotel("2026-11-23")
		self.db.exists.side_effect = None
		self.db.exists.return_value = True
		base_get = self.db.get_value.side_effect
		def get(dt, *args, **kwargs):
			if dt == "Night Audit Run":
				self.assertEqual(args[0]["property"], "Harbour Hotel")
				self.assertEqual(str(args[0]["business_date"]), "2026-11-23")
				return frappe._dict(name="AUDIT", creation=datetime(2026, 11, 24, 1), modified=datetime(2026, 11, 24, 5))
			return base_get(dt, *args)
		self.db.get_value.side_effect = get

	def test_completed_audit_before_property_advance(self):
		self.configure_completed_audit()
		self.check_refused("002")

	def capture_lifecycle(self, replay=False):
		from ury.ury.hooks import ury_pos_invoice as hooks
		from ury.ury_pos import business_date

		self.configure_completed_audit()
		capture = datetime(2026, 11, 24, 0, 30)
		self.invoice.name = "Draft"
		self.invoice.branch = self.invoice.restaurant = "Harbour"
		self.invoice.flags = frappe._dict()
		self.invoice.ury_offline_captured_at = capture
		prev = frappe._dict(ury_offline_captured_at=capture, custom_transaction_local_time="00:30:00",
			custom_transaction_weekday="Tuesday")
		self.enterContext(patch.object(frappe, "flags", frappe._dict()))
		self.enterContext(patch.object(hooks, "_persisted_invoice_state", return_value=prev))
		self.enterContext(patch.object(hooks, "_is_privileged_clock_user", return_value=True))
		self.enterContext(patch.object(hooks, "validate_price_list", return_value=None))
		self.enterContext(patch.object(hooks, "sync_service_charge_on_before_validate"))
		self.enterContext(patch.object(hooks, "prepare_staff_discount_allocation"))
		self.enterContext(patch.object(hooks, "prorate_return_discount"))
		self.enterContext(patch("ury.ury.api.kitchen_ticket_history.protect_issued_bindings"))
		self.enterContext(patch.object(CustomPOSInvoice, "_snapshot_authorized_pricing_rows", return_value={}))
		self.enterContext(patch.object(POSInvoice, "validate", self.invoice.validate_pos_opening_entry))
		self.invoice.selling_price_list = "Retail"
		if replay:
			business_date.mark_verified_replay(self.invoice, capture)
		hooks.before_validate(self.invoice)
		self.invoice.validate()

	def test_online_save_of_offline_draft_after_audit(self):
		with self.assertRaisesRegex(frappe.ValidationError, "POS-SHIFT-002"):
			self.capture_lifecycle()

	def test_verified_offline_before_completed_audit(self):
		self.capture_lifecycle(replay=True)
		self.assertEqual(self.invoice.custom_late_after_audit, 1)

	def test_audit_rebuild_cannot_extend_capture_window(self):
		from ury.ury_pos.business_date import done_audit

		self.configure_completed_audit()
		self.assertEqual(done_audit("Harbour Hotel", "2026-11-23")["completed_at"], datetime(2026, 11, 24, 1))

	def test_submission_lock_rechecks_shift(self):
		self.invoice.docstatus = 1
		self.entries.return_value = [self.opening.name]
		self.opening.update(status="Closed", docstatus=1, pos_profile="Bar")
		self.db.get_value.return_value = self.opening
		self.check_refused()
		self.assertEqual(self.db.get_value.call_args.args[1], self.opening.name)
		self.assertTrue(self.db.get_value.call_args.kwargs["for_update"])

	def test_submission_conflict_returns_retry_code(self):
		self.invoice.docstatus = 1
		self.entries.return_value = [self.opening.name]
		for code in (1020, 1213):
			self.db.get_value.side_effect = Exception(code, "concurrent change")
			with self.assertRaisesRegex(frappe.ValidationError, "POS-SHIFT-BUSY"):
				self.invoice.validate_pos_opening_entry()
