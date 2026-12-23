from datetime import datetime, time, timedelta
from html import escape
from zoneinfo import ZoneInfo

import frappe
from erpnext.accounts.doctype.pos_invoice.pos_invoice import POSInvoice
from frappe import _
from frappe.utils import cint, flt

from ury.ury_pos.business_date import (
	business_day,
	done_audit,
	hotel_business_date,
	profile_day_cutoff,
	profile_property,
	shift_window,
	verified_replay,
)

try:
	from erpnext.accounts.doctype.pos_invoice.pos_invoice import ProductBundleStockValidationError
except ImportError:
	class ProductBundleStockValidationError(frappe.ValidationError):
		pass

try:
	from erpnext.accounts.doctype.pos_invoice.pos_invoice import (
		get_active_bundle_items,
		get_available_stock_qty,
		get_stock_item_details,
		is_stock_check_needed,
	)
except ImportError:
	# Earlier v16 releases answer the same questions one item at a time.
	def get_active_bundle_items(item_codes):
		bundles = {
			code: frappe.db.get_value("Product Bundle", {"new_item_code": code, "disabled": 0}, "name")
			for code in item_codes
		}
		return {
			code: frappe.get_all("Product Bundle Item", filters={"parent": name}, fields=["item_code", "qty"])
			for code, name in bundles.items()
			if name
		}

	def get_available_stock_qty(required_qty):
		from erpnext.accounts.doctype.pos_invoice.pos_invoice import get_bin_qty, get_pos_reserved_qty

		return {key: flt(get_bin_qty(*key)) - flt(get_pos_reserved_qty(*key)) for key in required_qty}, set()

	def get_stock_item_details(item_codes):
		rows = frappe.get_all(
			"Item",
			filters={"name": ["in", list(item_codes)]},
			fields=["name", "is_stock_item", "allow_negative_stock"],
		)
		return {row.name: row for row in rows}

	def is_stock_check_needed(item, has_reserved_stock):
		return bool(item and item.is_stock_item and not item.allow_negative_stock)


# A serialized printview document cannot supply this process-local identity.
_COPY_RENDER_MARKER = object()




class CustomPOSInvoice(POSInvoice):
	def validate(self):
		from ury.ury.api.kitchen_ticket_history import protect_issued_bindings

		protect_issued_bindings(self)
		# G41 coexistence with sales-time-pricing@1:
		# `Sales Time Pricing - POS Invoice` (Before Validate Server Script) runs AFTER
		# `ury_pos_invoice.before_validate` and overwrites `custom_transaction_local_time` /
		# `custom_transaction_weekday` with site `now_datetime()`. Re-apply the server-only
		# outlet-timezone stamp captured on `self.flags` right BEFORE `super().validate()`
		# evaluates ERPNext's `apply_pricing_rule()` so Pricing Rules ALWAYS evaluate against
		# the outlet's true local time (or verified offline capture window).
		flags = getattr(self, "flags", None)
		if flags is not None and not cint(self.get("is_return")):
			auth_time = getattr(flags, "_ury_auth_local_time", None)
			auth_wd = getattr(flags, "_ury_auth_weekday", None)
			if isinstance(auth_time, str) and auth_time.strip():
				self.custom_transaction_local_time = auth_time.strip()
			if isinstance(auth_wd, str) and auth_wd.strip():
				self.custom_transaction_weekday = auth_wd.strip()
			if hasattr(flags, "_ury_auth_serving_period"):
				auth_period = getattr(flags, "_ury_auth_serving_period", None)
				self.custom_serving_period = auth_period or None

		orig_spt = cint(self.get("set_posting_time"))
		temp_offline_spt = False
		if (
			flags is not None
			and getattr(flags, "ury_trusted_offline_capture", False)
			and not cint(self.get("is_return"))
		):
			offline_dt = getattr(flags, "_ury_offline_posting_dt", None)
			if offline_dt is not None:
				if not hasattr(offline_dt, "date"):
					try:
						offline_dt = frappe.utils.get_datetime(offline_dt)
					except Exception:
						offline_dt = None
				if offline_dt is not None and hasattr(offline_dt, "date"):
					self.posting_date = offline_dt.date()
					self.posting_time = offline_dt.time()
					if not orig_spt:
						self.set_posting_time = 1
						temp_offline_spt = True

		# Coexistence with sales-time-pricing@1 on same-second returns:
		# `Sales Time Pricing - POS Invoice` (Before Validate) already enforced SALES-TIME-005
		# and stamped whole-second `HH:MM:SS` (`.000000` microseconds) when `set_posting_time == 0`.
		# Meanwhile the original submitted POS Invoice stores microsecond precision from ERPNext's
		# `validate_posting_time()`, which runs AFTER `super(SalesInvoice, self).validate()` ->
		# `validate_return_against()`. Restore current server `now_datetime()` microsecond precision
		# right before `super().validate()` ONLY when `set_posting_time == 0` (never weakening
		# SALES-TIME-005 or altering explicit privileged posting times).
		if (
			cint(self.get("is_return")) == 1
			and not cint(self.get("set_posting_time"))
			and not getattr(frappe.flags, "in_import", False)
			and not getattr(flags, "from_restore", False)
		):
			now_dt = frappe.utils.now_datetime()
			if hasattr(now_dt, "strftime"):
				self.posting_date = now_dt.strftime("%Y-%m-%d")
				self.posting_time = now_dt.strftime("%H:%M:%S.%f")

		# Shield server-verified or persisted #152 overridden/open/comp rows from
		# ERPNext's apply_pricing_rule() re-applying sales-time-pricing@1 discounts.
		# Never shield unverified client-forged rows.
		protected_rows = self._snapshot_authorized_pricing_rows()
		staff_sale = self.get("staff_discount_policy") and self.get("custom_staff_beneficiary") and not self.get("is_return")
		if staff_sale:
			# The benefit already selected the row offers. Suppress transaction-wide stacking.
			original_ignore = self.get("ignore_pricing_rule")
			self.ignore_pricing_rule = 1
		try:
			res = super().validate()
			if protected_rows:
				self._restore_authorized_pricing_rows(protected_rows)
			return res
		finally:
			if staff_sale:
				self.ignore_pricing_rule = original_ignore
			if temp_offline_spt:
				self.set_posting_time = 0

	def validate_posting_time(self):
		if not frappe.get_meta("POS Invoice").has_field("custom_service_date"):
			return super().validate_posting_time()

		automatic_instant = None
		preserve_import_time = self.posting_date and (frappe.flags.in_import or self.flags.from_restore)
		if self.get("set_posting_time") or preserve_import_time:
			super().validate_posting_time()
		else:
			# ERPNext stores site wall time. Keep the aware instant for the outlet cutoff.
			automatic_instant = datetime.now(ZoneInfo(frappe.utils.get_system_timezone()))
			self.posting_date = automatic_instant.strftime("%Y-%m-%d")
			self.posting_time = automatic_instant.strftime("%H:%M:%S.%f")
		self._stamp_service_date(automatic_instant)

	def _profile_day_cutoff(self):
		return profile_day_cutoff(self.pos_profile)

	def _stamp_service_date(self, automatic_instant):
		from ury.ury_pos.dayparts import resolve_outlet_local_datetime

		before = self.get_doc_before_save()
		if before and before.get("custom_service_date"):
			self.custom_service_date = before.get("custom_service_date")
			return

		flags = getattr(self, "flags", None)
		moment = (before and before.get("ury_offline_captured_at")) or getattr(flags, "_ury_validated_at", None)
		capture = getattr(flags, "_ury_offline_posting_dt", None)
		if not moment and capture and verified_replay(self, capture):
			moment = capture
		if not moment:
			moment = automatic_instant or f"{self.posting_date} {self.posting_time or '00:00:00'}"
		local, _, _ = resolve_outlet_local_datetime(self.get("branch"), at=moment)
		self.custom_service_date = business_day(local, self._profile_day_cutoff() or time(4))

	def set_missing_item_details(self, for_validate=False):
		if not (self.get("ignore_pricing_rule") and self.get("staff_discount_policy")
		        and self.get("custom_staff_beneficiary") and not self.get("is_return")):
			return super().set_missing_item_details(for_validate)

		from ury.ury_pos import override
		from ury.ury_pos.discount import _is_auto_pricing_rule_row

		# Suppress transaction-wide stacking in validate(), but let ERPNext price
		# every line against the current basket, including new lines and quantity breaks.
		verified = any(override.has_verified_approval(self, privilege)
		               for privilege in ("staff_discount", "staff_discount_self"))
		before = self.get_doc_before_save()
		persisted = {row.name: row for row in before.items} if before else {}
		price_fields = ("price_list_rate", "rate", "discount_percentage", "discount_amount")
		staff_prices = []
		for row in self.items:
			if not flt(row.discount_amount) or _is_auto_pricing_rule_row(row):
				continue
			old = persisted.get(row.name)
			if verified or (old and not _is_auto_pricing_rule_row(old) and all(
				old.get(key) == row.get(key) for key in ("item_code", "uom", *price_fields)
			)):
				staff_prices.append((row, {key: row.get(key) for key in price_fields}))

		original_ignore = self.ignore_pricing_rule
		self.ignore_pricing_rule = 0
		try:
			result = super().set_missing_item_details(for_validate)
		finally:
			self.ignore_pricing_rule = original_ignore

		replaced = set()
		for row, staff in staff_prices:
			if _is_auto_pricing_rule_row(row) and flt(row.rate) > flt(staff["rate"]):
				row.update(staff)
				row.pricing_rules = ""
				replaced.add(row.name)
		if replaced:
			self.set("pricing_rules", [rule for rule in self.pricing_rules if rule.child_docname not in replaced])
		return result

	def validate_pos_opening_entry(self):
		from frappe.utils import get_datetime

		has_late_marker = frappe.get_meta("POS Invoice").has_field("custom_late_after_audit")
		if has_late_marker:
			self.custom_late_after_audit = 0

		if not self.posting_date:
			frappe.throw(_("POS-SHIFT-001: Posting date is required."))

		cutoff = self._profile_day_cutoff()
		prop = profile_property(self.pos_profile)
		hotel_date = hotel_business_date(prop)
		if cutoff is None and not hotel_date:
			return super().validate_pos_opening_entry()

		fields = ["name", "period_start_date"]
		if frappe.get_meta("POS Opening Entry").has_field("custom_business_date"):
			fields.append("custom_business_date")
		filters = {"pos_profile": self.pos_profile, "status": "Open", "docstatus": 1}
		required = _("POS-SHIFT-001: The POS profile must have exactly one open shift.")
		if cint(self.get("docstatus")) == 1:
			names = frappe.get_all("POS Opening Entry", filters=filters, pluck="name", limit_page_length=2)
			if len(names) != 1:
				frappe.throw(required)
			try:
				opening = frappe.db.get_value("POS Opening Entry", names[0],
					fields + ["pos_profile", "status", "docstatus"], as_dict=True, for_update=True)
			except Exception as exc:
				from ury.ury_pos.till_controls import _is_concurrent_row_change_error

				if _is_concurrent_row_change_error(exc):
					frappe.throw(_("POS-SHIFT-BUSY: The shift changed during payment. Retry the payment."))
				raise
			if not opening or opening.status != "Open" or opening.docstatus != 1 or opening.pos_profile != self.pos_profile:
				frappe.throw(required)
		else:
			entries = frappe.get_all("POS Opening Entry", fields=fields, filters=filters)
			if len(entries) != 1:
				frappe.throw(required)
			opening = entries[0]
		start = get_datetime(opening.period_start_date)
		posted = get_datetime(f"{self.posting_date} {self.posting_time or '00:00:00'}")
		day = opening.get("custom_business_date") or business_day(start, cutoff)
		from ury.ury_pos.business_date import _effective_shift_hours, profile_shift_policy
		policy = profile_shift_policy(self.pos_profile)
		effective_hotel_date = None if policy.get("business_date_source") == "POS Cutoff" else hotel_date
		max_hours = policy["max_shift_hours"]
		effective_hours = _effective_shift_hours(max_hours, policy["shift_mode"])
		untimed = effective_hours is None
		audit = done_audit(prop, day) if effective_hotel_date else None
		window = shift_window(
			start,
			day,
			cutoff,
			effective_hotel_date,
			audit_done=bool(audit),
			max_shift_hours=max_hours,
			shift_mode=policy["shift_mode"],
		)
		if posted < start:
			frappe.throw(_("POS-SHIFT-001: Posting time falls before open shift {0} started ({1}).").format(opening.name, start))
		if window["closed"]:
			flags = getattr(self, "flags", None)
			capture = getattr(flags, "_ury_offline_posting_dt", None)
			if (
				audit and capture and verified_replay(self, capture)
				and get_datetime(capture) == posted < get_datetime(audit["completed_at"])
				and (untimed or posted <= start + timedelta(hours=effective_hours))
			):
				if has_late_marker:
					self.custom_late_after_audit = 1
				return
		elif window["deadline"] is None or posted < window["deadline"]:
			return

		closed = _("POS-SHIFT-002: Business date {0} is closed. Close this shift to continue; open checks carry over.").format(day)
		if not untimed and posted > start + timedelta(hours=effective_hours):
			hours_label = int(effective_hours) if effective_hours.is_integer() else effective_hours
			message = _("POS-SHIFT-001: Open shift {0} (opened {1}) has exceeded {2} hours. Close this shift in Sessions → Close Shift and open a new shift.").format(opening.name, start, hours_label)
		else:
			posting_day = effective_hotel_date or business_day(posted, cutoff)
			if str(posting_day) == str(day):
				frappe.throw(closed)
			message = _("POS-SHIFT-001: Open shift {0} belongs to business date {1}, not {2}. Close this shift in Sessions → Close Shift and open a new shift.").format(opening.name, day, posting_day)
		# Payment clients use 002 to enter closed-business-day recovery.
		if window["reason"] != "max_duration":
			message = f"{message} {closed}"
		frappe.throw(message)

	def _snapshot_authorized_pricing_rows(self):
		if cint(self.get("is_return")):
			return {}
		flags = getattr(self, "flags", None)
		privileged_verified = bool(getattr(flags, "ury_privileged_action_verified", False))
		persisted_auth_names = set()
		if not privileged_verified:
			is_new_fn = getattr(self, "is_new", None)
			is_new = bool(is_new_fn()) if callable(is_new_fn) else not bool(self.get("name"))
			if not is_new:
				prev = None
				get_before = getattr(self, "get_doc_before_save", None)
				if callable(get_before):
					try:
						prev = get_before()
					except Exception:
						prev = None
				prev_items = (
					(prev.get("items") if hasattr(prev, "get") else getattr(prev, "items", None))
					if prev is not None
					else None
				)
				if prev_items is None and self.get("name"):
					try:
						prev_items = frappe.get_all(
							"POS Invoice Item",
							filters={"parent": self.get("name")},
							fields=[
								"name",
								"custom_price_overridden",
								"custom_is_open_item",
								"custom_is_complimentary",
							],
						)
					except Exception:
						prev_items = None
				for prow in prev_items or []:
					pname = prow.get("name") if hasattr(prow, "get") else getattr(prow, "name", None)
					if not pname:
						continue
					if (
						cint(prow.get("custom_price_overridden") if hasattr(prow, "get") else getattr(prow, "custom_price_overridden", 0)) == 1
						or cint(prow.get("custom_is_open_item") if hasattr(prow, "get") else getattr(prow, "custom_is_open_item", 0)) == 1
						or cint(prow.get("custom_is_complimentary") if hasattr(prow, "get") else getattr(prow, "custom_is_complimentary", 0)) == 1
					):
						persisted_auth_names.add(pname)

		snaps = {}
		for row in self.get("items") or []:
			if cint(row.get("is_disposable") if hasattr(row, "get") else getattr(row, "is_disposable", 0)) == 1:
				continue
			has_flag = (
				cint(row.get("custom_price_overridden") if hasattr(row, "get") else getattr(row, "custom_price_overridden", 0)) == 1
				or cint(row.get("custom_is_open_item") if hasattr(row, "get") else getattr(row, "custom_is_open_item", 0)) == 1
				or cint(row.get("custom_is_complimentary") if hasattr(row, "get") else getattr(row, "custom_is_complimentary", 0)) == 1
			)
			if not has_flag:
				continue
			rname = row.get("name") if hasattr(row, "get") else getattr(row, "name", None)
			if not privileged_verified and (not rname or rname not in persisted_auth_names):
				continue
			snaps[id(row)] = {
				"name": rname,
				"price_list_rate": flt(row.get("price_list_rate") if hasattr(row, "get") else getattr(row, "price_list_rate", 0)),
				"rate": flt(row.get("rate") if hasattr(row, "get") else getattr(row, "rate", 0)),
				"base_price_list_rate": flt(row.get("base_price_list_rate") if hasattr(row, "get") else getattr(row, "base_price_list_rate", 0)),
				"base_rate": flt(row.get("base_rate") if hasattr(row, "get") else getattr(row, "base_rate", 0)),
				"discount_percentage": flt(row.get("discount_percentage") if hasattr(row, "get") else getattr(row, "discount_percentage", 0)),
				"discount_amount": flt(row.get("discount_amount") if hasattr(row, "get") else getattr(row, "discount_amount", 0)),
				"pricing_rules": row.get("pricing_rules") if hasattr(row, "get") else getattr(row, "pricing_rules", None),
			}
		return snaps

	def _restore_authorized_pricing_rows(self, snaps):
		restored_names = set()
		changed = False
		for row in self.get("items") or []:
			snap = snaps.get(id(row))
			if snap is None:
				continue
			curr_rate = flt(row.get("rate") if hasattr(row, "get") else getattr(row, "rate", 0))
			curr_plr = flt(row.get("price_list_rate") if hasattr(row, "get") else getattr(row, "price_list_rate", 0))
			curr_disc_pct = flt(row.get("discount_percentage") if hasattr(row, "get") else getattr(row, "discount_percentage", 0))
			curr_disc_amt = flt(row.get("discount_amount") if hasattr(row, "get") else getattr(row, "discount_amount", 0))
			curr_pr = (row.get("pricing_rules") if hasattr(row, "get") else getattr(row, "pricing_rules", None)) or ""
			snap_pr = snap["pricing_rules"] or ""
			if (
				abs(curr_rate - snap["rate"]) > 1e-6
				or abs(curr_plr - snap["price_list_rate"]) > 1e-6
				or abs(curr_disc_pct - snap["discount_percentage"]) > 1e-6
				or abs(curr_disc_amt - snap["discount_amount"]) > 1e-6
				or curr_pr != snap_pr
			):
				for field in (
					"price_list_rate",
					"rate",
					"base_price_list_rate",
					"base_rate",
					"discount_percentage",
					"discount_amount",
					"pricing_rules",
				):
					setattr(row, field, snap[field])
				rname = (row.get("name") if hasattr(row, "get") else getattr(row, "name", None)) or snap["name"]
				if rname:
					restored_names.add(rname)
				changed = True
		if changed:
			pr_rows = self.get("pricing_rules")
			if isinstance(pr_rows, list) and restored_names:
				kept = [
					pr
					for pr in pr_rows
					if (pr.get("child_docname") if hasattr(pr, "get") else getattr(pr, "child_docname", None))
					not in restored_names
				]
				if callable(getattr(self, "set", None)):
					self.set("pricing_rules", kept)
				else:
					self.pricing_rules = kept
			if callable(getattr(self, "calculate_taxes_and_totals", None)):
				self.calculate_taxes_and_totals()

	def set_taxes(self):
		if getattr(self.flags, "ury_explicit_no_taxes", False):
			return
		return super().set_taxes()

	def set_missing_values(self, for_validate=False):
		protected_rows = self._snapshot_authorized_pricing_rows()
		res = super().set_missing_values(for_validate=for_validate)
		if protected_rows:
			self._restore_authorized_pricing_rows(protected_rows)
		return res

	def set_pos_fields(self, for_validate=False):
		# Open-check rate stability (G40): ERPNext's set_pos_fields() unconditionally resets
		# selling_price_list to POS Profile.selling_price_list on every validate(). Preserve ONLY
		# a server-authoritative price list (set by before_validate/sync_order/change_order_type)
		# or a persisted open check's stamped Serving Period price list — never an unvalidated
		# client payload on a new REST POST/PUT.
		preserved_pl = None
		flags = getattr(self, "flags", None)
		auth_pl = (getattr(flags, "ury_authoritative_price_list", None) or "").strip() if flags else ""
		if self.get("order_type") == "Aggregators":
			if auth_pl and self.get("pos_profile"):
				from ury.ury_pos.channel_pricing import resolve_channel_price_list

				profile = frappe.get_cached_doc("POS Profile", self.get("pos_profile"))
				if resolve_channel_price_list(profile, "Aggregators", invoice_currency=self.get("currency")) == auth_pl:
					preserved_pl = auth_pl
		elif auth_pl:
			preserved_pl = auth_pl
		elif not (callable(getattr(self, "is_new", None)) and self.is_new()):
			get_before = getattr(self, "get_doc_before_save", None)
			prev = get_before() if callable(get_before) else None
			prev_period = (
				(prev.get("custom_serving_period") if hasattr(prev, "get") else getattr(prev, "custom_serving_period", None))
				or ""
			).strip() if prev is not None else ""
			prev_pl = (
				(prev.get("selling_price_list") if hasattr(prev, "get") else getattr(prev, "selling_price_list", None))
				or ""
			).strip() if prev is not None else ""
			if prev_period and prev_pl:
				preserved_pl = prev_pl
		res = super().set_pos_fields(for_validate=for_validate)
		if preserved_pl:
			self.selling_price_list = preserved_pl
		# ERPNext copies this setting only while its own form fills in a new invoice. Checks are created
		# by the server, so carry it on every save: without it a bundle gets no Packed Items and its
		# ingredients are not reserved during the shift. A return keeps the setting of its original sale.
		if for_validate and res and not cint(self.get("is_return")):
			self.update_stock = cint(res.get("update_stock"))
		return res

	def set_qty_as_per_stock_uom(self):
		from ury.ury_pos.split_balances import get_saved_split_balance, restore_split_stock

		super().set_qty_as_per_stock_uom()
		restore_split_stock(self, get_saved_split_balance(self))

	def calculate_taxes_and_totals(self):
		from ury.ury.hooks.ury_pos_tender import calculate_taxes_and_totals_excluding_tip
		from ury.ury_pos.pricing_actions import calculate_taxes_and_totals_for_service_charge

		from ury.ury_pos.discount import with_currency_precision
		from ury.ury_pos.split_balances import _repricing_split_discount, get_saved_split_balance, restore_split_balance

		base_calculate = super().calculate_taxes_and_totals
		snapshot = get_saved_split_balance(self)
		if _repricing_split_discount(self) and self.flags.ury_split_tax_scopes:
			from ury.ury_pos.scoped_split_taxes import calculate_scoped_split_taxes

			base_calculate = lambda: calculate_scoped_split_taxes(self)
		if snapshot and not _repricing_split_discount(self):
			# Native pricing starts with a pre-discount pass. Rebuild its temporary breakup
			# before restoring the final, allocated charges and details below.
			for tax in self.taxes:
				if tax.dont_recompute_tax and tax.charge_type == "Actual":
					tax.dont_recompute_tax = 0
		# Preserve original item rates when creating a draft as well as when repricing a split.
		with with_currency_precision(self):
			result = calculate_taxes_and_totals_for_service_charge(
				self,
				lambda: calculate_taxes_and_totals_excluding_tip(self, base_calculate),
			)
			restore_split_balance(self, snapshot)
		return result

	def before_print(self, settings=None):
		from ury.ury.doctype.ury_order.ury_order import check_split_target_access
		from ury.ury.print_format.defaults import validate_pos_invoice_print_format

		# Enforce Print Format.disabled (closing Frappe v16 beta bypass) and block
		# XSS-vulnerable standard formats on hospitality POS Invoices without frame walking.
		form_dict = getattr(frappe, "form_dict", None)
		requested_fmt = None
		if isinstance(form_dict, dict):
			requested_fmt = form_dict.get("format") or form_dict.get("print_format")
		validate_pos_invoice_print_format(self, requested_fmt)

		is_internal_copy = getattr(self, "_ury_copy_render", None) is _COPY_RENDER_MARKER
		if is_internal_copy:
			self.copy_number = cint(getattr(self, "copy_number", None)) or 1
		else:
			# Never trust client-supplied copy_timestamp or non-integer copy_number from serialized doc payloads.
			self.copy_timestamp = None
			self.copy_number = None

		# Frappe printview also accepts a serialized document. Authorize the saved check.
		if self.name and frappe.db.exists("POS Invoice", self.name):
			permission = "read" if is_internal_copy else "write"
			saved = frappe.get_doc("POS Invoice", self.name)
			check_split_target_access(saved, permission)
			if saved.get("custom_merged_pos_invoice") and saved.get("custom_merged_pos_invoice") == self.get("custom_merged_pos_invoice"):
				partner = frappe.get_doc("POS Invoice", saved.custom_merged_pos_invoice, check_permission="read")
				check_split_target_access(partner, "read")
				self.ury_print_partner = partner
		if not is_internal_copy and isinstance(form_dict, dict) and (
			"URY Bill Copy" in (form_dict.get("format"), form_dict.get("print_format")) or form_dict.get("render_grant")
		):
			from ury.ury_pos.api import _consume_browser_render_grant

			if form_dict.get("doc") and form_dict["doc"] != "POS Invoice":
				frappe.throw(_("Open the saved receipt copy from the till."), frappe.PermissionError)
			self.copy_number = _consume_browser_render_grant(
				self.name, cint(form_dict.get("copy_number")), form_dict.get("render_grant")
			)
		super().before_print(settings)
		if flt(getattr(self, "outstanding_amount", 0)) > 0:
			# The native POS receipt renders terms. Add the balance to this print-only copy.
			line = _("Charged to account {0}: {1} {2}").format(self.customer, self.outstanding_amount, self.currency)
			self.terms = (self.terms or "") + "<p>" + escape(line) + "</p>"

	def check_phone_payments(self):
		"""Validate Phone payment rows against the sum of live confirmed Payment Requests.

		ERPNext's stock check_phone_payments() uses get_value(..., status='Paid'), which
		both skips validation when no Paid PR exists and breaks when a grown check has
		two Paid Payment Requests or a partially refunded Payment Request.
		"""
		from ury.ury.hooks.ury_pos_invoice import validate_confirmed_phone_payments

		validate_confirmed_phone_payments(self, "on_submit")

	def clear_unallocated_mode_of_payments(self):
		"""Preserve the 0-amount local change-account payment row when change_amount > 0.

		Stock POSInvoice.clear_unallocated_mode_of_payments() deletes every amount=0 row
		on submit. When an invoice is paid 100% in a foreign currency tender (whose
		default_account is FX Till Clearing, not account_for_change_amount), deleting the
		0-amount local Cash row causes POSClosingEntry.get_change_payment_row() to fall
		back to the first Cash-type row (the foreign Cash mode!) and wrongly deduct local
		change from the foreign currency tender.
		"""
		change_account = self.get("account_for_change_amount")
		if not self.get("is_return") and flt(self.get("change_amount")) > 0 and change_account:
			kept = [
				row
				for row in (self.get("payments") or [])
				if row.get("amount") not in (0, None, "") or row.get("account") == change_account
			]
			self.set("payments", kept)
			sip = frappe.qb.DocType("Sales Invoice Payment")
			(
				frappe.qb.from_(sip)
				.delete()
				.where(sip.parent == self.name)
				.where(sip.amount == 0)
				.where((sip.account.isnull()) | (sip.account != change_account))
				.run()
			)
			return
		super().clear_unallocated_mode_of_payments()

	def make_bundle_using_old_serial_batch_fields(self, table_name=None, via_landed_cost_voucher=False):
		"""Leave batch and serial picks for bundle ingredients to the closing, which posts their stock.

		Newer ERPNext releases also pick them here, and refuse the payment when one is short.
		"""
		if table_name != "packed_items":
			super().make_bundle_using_old_serial_batch_fields(table_name, via_landed_cost_voucher)

	def make_packed_item_bundles(self):
		"""The second place ERPNext picks them. See make_bundle_using_old_serial_batch_fields."""

	def validate_stock_availablility(self):
		"""Refuse what the outlet cannot supply when it is ordered, never when it is paid for.

		POS Profile.validate_stock_on_save decides whether a till refuses anything at all. When it
		does, quantities already saved on a check were accepted as orders and may have been served:
		they still count as demand, but only a quantity added since then can be refused. An invoice
		submitted without ever being sent or settled at a till keeps ERPNext's own check.
		"""
		if self.is_return or frappe.get_cached_doc("Stock Settings").allow_negative_stock:
			return

		ordering = self.docstatus.is_draft()
		at_till = ordering or self._was_served()
		if at_till and not frappe.db.get_value("POS Profile", self.pos_profile, "validate_stock_on_save"):
			return

		if self._records_earlier_orders():
			return

		branch = self.branch or frappe.db.get_value("POS Profile", self.pos_profile, "branch")
		before = self.get_doc_before_save() if at_till else None
		lines = self._stock_lines(self.get("items"), branch)
		accepted_lines = self._stock_lines(before.get("items") if before else None, branch)
		always_available, made_to_order = self._items_sold_without_stock(lines, branch)

		required_qty = self._total_demand(lines, always_available)
		accepted_qty = self._total_demand(accepted_lines, always_available)
		# The finished dish is received when the kitchen marks it ready, so it has no stock at order time.
		exempt = always_available | made_to_order if ordering else always_available
		added = {
			key: qty
			for key, qty in required_qty.items()
			if key[0] not in exempt and flt(qty - accepted_qty.get(key, 0), 6) > 0
		}
		if not added:
			return

		available_qty, reserved_stock_keys = get_available_stock_qty(added)
		items = get_stock_item_details({item_code for item_code, warehouse in added})
		short = {
			key
			for key, qty in added.items()
			if is_stock_check_needed(items.get(key[0]), key in reserved_stock_keys)
			and flt(qty - available_qty[key], 6) > 0
		}
		# Name the line that asks for more, not one already on the check.
		earlier = {row.name: demand for row, _is_bundle, demand in accepted_lines}
		for row, is_bundle, demand in lines:
			missing = [
				key
				for key, qty in demand.items()
				if key in short and flt(qty - earlier.get(row.name, {}).get(key, 0), 6) > 0
			]
			if missing and row.item_code not in always_available:
				self._refuse_shortage(row, is_bundle, missing, required_qty, available_qty)

	def _records_earlier_orders(self):
		"""Lines moved between checks, or taken while offline, were ordered before this save."""
		return any(
			getattr(frappe.flags, flag, False)
			for flag in ("ury_bill_split", "in_bill_merge_sync", "ury_reopen_adjust_copy")
		) or verified_replay(self, getattr(self.flags, "_ury_offline_posting_dt", None))

	def _was_served(self):
		"""A sent ticket is proof. Items handed over at the counter have none, so payment counts too."""
		from ury.ury_pos.guest_check import is_settling
		from ury.ury_pos.void_return_reopen import has_sent_kot_for_invoice

		return is_settling(self) or has_sent_kot_for_invoice(self.name, self)

	def _stock_lines(self, rows, branch):
		"""List (row, is_bundle, {(item, warehouse): qty}) using the stores the closing issues from."""
		from ury.ury.api.ury_bundle_resolver import (
			_resolve_component_warehouse,
			parse_bundle_overrides,
			resolve_bundle_components,
		)

		rows = [d for d in rows or () if d.item_code and not d.serial_and_batch_bundle]
		bundles = get_active_bundle_items({d.item_code for d in rows}) if rows else {}
		lines = []
		for d in rows:
			is_bundle = d.item_code in bundles
			choices = d.get("custom_bundle_overrides_json") if is_bundle else None
			if parse_bundle_overrides(choices):
				# Packed Items issue a chosen ingredient from its own department's store.
				parts = [
					(
						c["item_code"],
						_resolve_component_warehouse(c["item_code"], branch, self.company, d.warehouse)
						if c["was_substituted"]
						else d.warehouse,
						c["qty"],
					)
					for c in resolve_bundle_components(d.item_code, overrides=choices, qty=d.stock_qty)
				]
			elif is_bundle:
				parts = [
					(c.item_code, d.warehouse, flt(c.qty) * flt(d.stock_qty)) for c in bundles[d.item_code]
				]
			else:
				parts = [(d.item_code, d.warehouse, flt(d.stock_qty))]
			demand = {}
			for item_code, warehouse, qty in parts:
				demand[item_code, warehouse] = demand.get((item_code, warehouse), 0) + qty
			lines.append((d, is_bundle, demand))
		return lines

	@staticmethod
	def _total_demand(lines, always_available):
		total = {}
		for row, _is_bundle, demand in lines:
			if row.item_code not in always_available:
				for key, qty in demand.items():
					total[key] = total.get(key, 0) + qty
		return total

	@staticmethod
	def _items_sold_without_stock(lines, branch):
		"""Items the outlet's active setup sells without stock on hand: (always available, made to order)."""
		from ury.ury.api.ury_production_validation import MADE_TO_ORDER, normalize_production_policy

		codes = {row.item_code for row, _is_bundle, _demand in lines}
		codes.update(item_code for _row, _is_bundle, demand in lines for item_code, _warehouse in demand)
		if not branch or not codes:
			return set(), set()
		setups = frappe.get_all(
			"URY Item Production Configuration",
			filters={"item": ["in", list(codes)], "branch": branch, "active": 1},
			fields=["item", "availability_mode", "production_policy"],
		)
		return (
			{d.item for d in setups if d.availability_mode == "Always Available"},
			{d.item for d in setups if normalize_production_policy(d.production_policy) == MADE_TO_ORDER},
		)

	@staticmethod
	def _refuse_shortage(row, is_bundle, missing, required_qty, available_qty):
		def amounts(key):
			item_code, warehouse = key
			return (
				frappe.bold(item_code),
				frappe.bold(warehouse),
				frappe.bold(flt(available_qty[key], 2)),
				frappe.bold(flt(required_qty[key], 2)),
			)

		if is_bundle:
			packed = [
				_("<li>Packed Item {0} in warehouse {1}: Required {3}, Available {2}</li>").format(*amounts(key))
				for key in missing
			]
			frappe.throw(
				_(
					"<b>Row #{0}:</b> Bundle {1} in warehouse {2} has insufficient packed items:<br><div style='margin-top: 15px;'><ul style='line-height: 0.8;'>{3}</ul></div>"
				).format(row.idx, frappe.bold(row.item_code), frappe.bold(row.warehouse), "<br>".join(packed)),
				title=_("Insufficient Stock for Product Bundle Items"),
				exc=ProductBundleStockValidationError,
			)
		if available_qty[missing[0]] <= 0:
			frappe.throw(
				_("Row #{0}: Item {1} has no stock in warehouse {2}: Available {3}, Needed {4}.").format(
					row.idx, *amounts(missing[0])
				),
				title=_("Item Out of Stock"),
			)
		frappe.throw(
			_("Row #{0}: Item {1} in warehouse {2}: Available {3}, Needed {4}.").format(
				row.idx, *amounts(missing[0])
			),
			title=_("Insufficient Stock"),
		)
