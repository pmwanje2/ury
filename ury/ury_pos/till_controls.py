"""POS till cash controls & supervisor authorisation gates (B5b — Simphony / SAP parity).

Covers matrix rows 23-29 and 32 (tracker G23, G24, G34):
- Paid Out / Paid In above the till's limit with Manager PIN in place (never Desk),
  mandatory reason & reference, posting through #145's native Cash Entry Journal Entry path.
- Pickup (cash pull / safe drop) & Loan (float), with Cash Pull threshold prompt and
  PIN-approved logged Threshold Exception.
- No Sale (drawer kick) with reason, PIN when not allowed alone, immutable POS Drawer Event,
  counted on X/Z reports.
- Currency precision (including zero-decimal UGX) and foreign-currency drawer isolation.
- Physical cash drawer collision guard (two tills cannot operate one assigned physical drawer).
"""

from __future__ import annotations

import json
import math
import re
from datetime import date, datetime
from decimal import Decimal
from typing import Any

import frappe
from frappe import _
from frappe.utils import cint, flt


def now_datetime():
	return frappe.utils.now_datetime()


def nowdate():
	return frappe.utils.nowdate()


def get_datetime(val=None):
	return frappe.utils.get_datetime(val)


def get_time(val=None):
	return frappe.utils.get_time(val)

from ury.brand import coded_message
from ury.ury.hooks.ury_cash_movement import (
	LEAVES_DRAWER,
	_drawer_accounts,
	_is_fx_mode,
	_mode_account,
	_till_currency,
	build_movement_je_accounts,
	paid_out_threshold,
	till_cash_movements,
)
from ury.ury_pos.api import getBranch
from ury.ury_pos.approval_currency import (
	company_approval_amount,
	invoice_approval_currency,
	profile_approval_currency,
)
from ury.ury_pos.consolidation_readiness import resolve_consolidated_receivable_account

TILL_OPERATOR_ROLES = frozenset(
	{"URY Cashier", "URY Manager", "URY Admin", "POS Manager", "Accounts Manager", "System Manager"}
)
LEGACY_MANAGER_ROLES = frozenset({"URY Manager", "URY Admin", "Accounts Manager", "System Manager"})
ZERO_DECIMAL_CURRENCIES = frozenset(
	{"BIF", "CLP", "DJF", "GNF", "ISK", "JPY", "KMF", "KRW", "PYG", "RWF", "UGX", "VND", "VUV", "XAF", "XOF", "XPF"}
)
THREE_DECIMAL_CURRENCIES = frozenset({"BHD", "IQD", "JOD", "KWD", "LYD", "OMR", "TND"})
DRAWER_KICK_HEX = "1b700019fa"
DRAWER_KICK_COMMAND = "\x1b\x70\x00\x19\xfa"


def _load_override_module():
	"""Import B2a's `ury.ury_pos.override` when installed on this branch."""
	try:
		from ury.ury_pos import override as override_mod

		return override_mod
	except Exception:
		return None


def _resolve_privilege_code(override_mod, preferred: str, fallback: str | None = None) -> str:
	privileges = getattr(override_mod, "PRIVILEGES", None) or {}
	if preferred in privileges:
		return preferred
	if fallback and fallback in privileges:
		return fallback
	return preferred


def _has_configured_rules(company: str | None, privilege: str) -> bool:
	override_mod = _load_override_module()
	if not override_mod or not company:
		return False
	try:
		return bool(override_mod.is_policy_active(company))
	except Exception:
		return False


def _may_perform_till_privilege(
	user: str,
	profile,
	privilege: str,
	*,
	amount: float | None = None,
	fallback_privilege: str | None = None,
	allow_cashier_default: bool = False,
) -> bool:
	"""Check privilege via B2a override rules when active, else fail-safe legacy manager defaults.

	Keeps the till usable on sites with no POS Privilege Rule rows: today's manager roles may act,
	others need a manager PIN (unless the action explicitly permits cashiers by default, e.g. Pickup).
	"""
	if not user or user == "Guest":
		return False
	override_mod = _load_override_module()
	is_non_interactive = getattr(override_mod, "_is_non_interactive_or_agent_session", None) if override_mod else None
	if callable(is_non_interactive) and is_non_interactive(user):
		return False
	if user == "Administrator":
		return True
	if override_mod and _has_configured_rules(profile.company, privilege):
		code = _resolve_privilege_code(override_mod, privilege, fallback_privilege)
		return bool(override_mod.may_perform(user, profile.name, code, amount=amount))

	roles = set(frappe.get_roles(user))
	if user == "Administrator" or bool(LEGACY_MANAGER_ROLES & roles):
		return True
	approver_role = profile.get("custom_cash_movement_approver_role")
	if approver_role and approver_role in roles:
		return True
	if allow_cashier_default and bool(TILL_OPERATOR_ROLES & roles):
		return True
	return False


def _require_till_privilege(
	profile,
	privilege: str,
	reference_name: str,
	claim: dict[str, Any],
	*,
	reference_doctype: str = "POS Opening Entry",
	token: str | None = None,
	amount: float | None = None,
	approval_variances=None,
	fallback_privilege: str | None = None,
	allow_cashier_default: bool = False,
	require_second_person: bool = False,
	excluded_approvers: set[str] | None = None,
):
	"""Enforce a till privilege. Returns consumed approval dict when a PIN token was used, else None."""
	override_mod = _load_override_module()
	code = _resolve_privilege_code(override_mod, privilege, fallback_privilege) if override_mod else privilege

	if token:
		if not override_mod:
			frappe.throw(
				coded_message("AUTH-REQUIRED", _("Manager PIN approval service is unavailable.")),
				frappe.PermissionError,
			)
		approval = override_mod.consume(
			token, code, profile.name, reference_name, claim,
			approval_amount=amount, reference_doctype=reference_doctype,
			approval_variances=approval_variances,
		)
		approver = (approval.get("approver") or "").strip()
		excluded = {(frappe.session.user or "").casefold()}
		if excluded_approvers:
			excluded |= {u.casefold() for u in excluded_approvers if u}
		if approver.casefold() in excluded:
			frappe.throw(
				coded_message("AUTH-SELF", _("You cannot approve your own request. Ask another manager.")),
				frappe.PermissionError,
			)
		return approval

	if not require_second_person and _may_perform_till_privilege(
		frappe.session.user,
		profile,
		privilege,
		amount=amount,
		fallback_privilege=fallback_privilege,
		allow_cashier_default=allow_cashier_default,
	):
		return None

	frappe.throw(
		coded_message("AUTH-REQUIRED", _("A manager must approve this action with their PIN.")),
		frappe.PermissionError,
	)


def currency_precision(currency: str | None) -> int:
	"""Return decimal places for ``currency`` (0 for UGX/JPY/etc., honoring Currency master)."""
	code = (currency or "").strip().upper()
	if code:
		row = frappe.db.get_value(
			"Currency",
			code,
			["fraction_units", "smallest_currency_fraction_value"],
			as_dict=True,
		)
		if row:
			units = cint(row.get("fraction_units"))
			smallest = flt(row.get("smallest_currency_fraction_value"))
			if units == 1 or smallest >= 1:
				return 0
			if units == 1000:
				return 3
			if units == 100:
				return 2
		if code in ZERO_DECIMAL_CURRENCIES:
			return 0
		if code in THREE_DECIMAL_CURRENCIES:
			return 3
	return cint(frappe.get_precision("POS Closing Entry Detail", "expected_amount")) or 2


def parse_positive_amount(raw_amount: Any, currency: str | None) -> float:
	"""Parse a finite strictly-positive amount and enforce currency decimal precision."""
	if isinstance(raw_amount, bool) or raw_amount is None or raw_amount == "":
		frappe.throw(coded_message("CASH-AMOUNT", _("Amount must be greater than zero.")))
	try:
		value = float(raw_amount)
	except (TypeError, ValueError):
		frappe.throw(coded_message("CASH-AMOUNT", _("Amount must be a valid number greater than zero.")))
	if not math.isfinite(value) or value <= 0:
		frappe.throw(coded_message("CASH-AMOUNT", _("Amount must be greater than zero.")))

	precision = currency_precision(currency)
	rounded = flt(value, precision)
	if abs(value - rounded) > 1e-6:
		if precision == 0:
			frappe.throw(
				coded_message(
					"CASH-PRECISION",
					_("{0} amounts must be whole numbers without decimals.").format(currency or _("Currency")),
				)
			)
		frappe.throw(
			coded_message(
				"CASH-PRECISION",
				_("{0} amounts allow at most {1} decimal places.").format(currency or _("Currency"), precision),
			)
		)
	if rounded <= 0:
		frappe.throw(coded_message("CASH-AMOUNT", _("Amount must be greater than zero.")))
	return int(rounded) if precision == 0 else rounded


def _check_branch_company(branch, profile, *, allow_blank=False):
	company = frappe.db.get_value("Branch", branch, "company") if branch else None
	if (company or "").strip():
		if company == profile.company:
			return
	elif allow_blank:
		return
	frappe.throw(_("Not permitted to access this till."), frappe.PermissionError)


def _check_profile_access(profile):
	user = frappe.session.user
	if user == "Administrator":
		return
	roles = set(frappe.get_roles(user))
	if "System Manager" in roles:
		return
	user_branch = getBranch()
	if profile.get("branch") and user_branch != profile.get("branch"):
		frappe.throw(_("Not permitted outside your branch."), frappe.PermissionError)
	_check_branch_company(user_branch, profile)
	allowed = set(TILL_OPERATOR_ROLES)
	approver_role = profile.get("custom_cash_movement_approver_role")
	if approver_role:
		allowed.add(approver_role)
	for row in profile.get("role_allowed_for_billing") or []:
		if row.get("role"):
			allowed.add(row.role)
	if not allowed.intersection(roles):
		frappe.throw(_("Not permitted to operate this till."), frappe.PermissionError)


def _resolve_open_shift(profile, pos_opening_entry=None, required=True):
	if pos_opening_entry:
		opening = frappe.db.get_value(
			"POS Opening Entry",
			pos_opening_entry,
			["name", "pos_profile", "user", "company", "status", "docstatus", "period_start_date"],
			as_dict=True,
		)
		if (
			not opening
			or opening.pos_profile != profile.name
			or opening.company != profile.company
			or cint(opening.docstatus) != 1
			or opening.status != "Open"
		):
			if required:
				frappe.throw(
					coded_message(
						"CASH-SHIFT",
						_("This action requires an open POS shift on {0}.").format(profile.name),
					)
				)
			return None
		return opening

	rows = frappe.get_all(
		"POS Opening Entry",
		filters={"pos_profile": profile.name, "docstatus": 1, "status": "Open"},
		fields=["name", "pos_profile", "user", "company", "status", "docstatus", "period_start_date"],
		order_by="period_start_date desc, creation desc",
		limit_page_length=10,
	)
	if not rows:
		if required:
			frappe.throw(
				coded_message(
					"CASH-SHIFT",
					_("Open a POS shift on {0} first.").format(profile.name),
				)
			)
		return None
	own = next((row for row in rows if row.user == frappe.session.user), None)
	return own or rows[0]


def check_drawer_collision(profile, opening_entry_name: str | None = None) -> None:
	"""Refuse when another open POS Profile claims the same physical cash drawer ID."""
	drawer_id = (profile.get("custom_cash_drawer_id") or "").strip()
	if not drawer_id:
		return
	other_profiles = frappe.get_all(
		"POS Profile",
		filters={"company": profile.company, "custom_cash_drawer_id": drawer_id},
		pluck="name",
	)
	peers = [p for p in other_profiles if p and p != profile.name]
	if not peers:
		return
	active_peers = frappe.get_all(
		"POS Opening Entry",
		filters={"pos_profile": ["in", peers], "docstatus": 1, "status": "Open"},
		fields=["name", "pos_profile", "user"],
		limit_page_length=5,
	)
	conflict = next((row for row in active_peers if row.name != opening_entry_name), None)
	if conflict:
		frappe.throw(
			coded_message(
				"DRAWER-IN-USE",
				_(
					"Cash drawer {0} is already assigned to open till {1} ({2}). "
					"Close that shift or assign another drawer first."
				).format(drawer_id, conflict.pos_profile, conflict.name),
			)
		)


def _validate_reason_and_note(reason: str | None, note_or_ref: str | None, *, missing_code: str, note_code: str):
	clean_reason = (reason or "").strip()
	if not clean_reason:
		frappe.throw(coded_message(missing_code, _("Select or enter a reason first.")))
	clean_note = (note_or_ref or "").strip()
	if frappe.db.table_exists("POS Reason") and frappe.db.exists("POS Reason", clean_reason):
		reason_row = frappe.db.get_value(
			"POS Reason", clean_reason, ["disabled", "requires_note", "description"], as_dict=True
		)
		if reason_row:
			if cint(reason_row.get("disabled")):
				frappe.throw(coded_message(missing_code, _("That reason code is disabled.")))
			if cint(reason_row.get("requires_note")) and not clean_note:
				frappe.throw(
					coded_message(note_code, _("This reason requires a reference or note.")),
				)
	return clean_reason, clean_note


def _single_cash_drawer(profile):
	drawers = sorted(_drawer_accounts(profile, profile.company))
	if len(drawers) != 1:
		frappe.throw(
			coded_message(
				"CASH-DRAWER",
				_("Configure exactly one Cash payment mode with a company account on {0}.").format(profile.name),
			)
		)
	return drawers[0]


def _counter_account(profile, movement_type: str, paid_out_target: str):
	if movement_type in ("Pickup", "Loan"):
		safe = profile.get("custom_cash_safe_account")
		if not safe:
			frappe.throw(
				coded_message(
					"CASH-COUNTER",
					_("Set the POS Profile's Safe Account before recording a {0}.").format(movement_type),
				)
			)
		return safe
	if movement_type == "Paid In":
		paid_in = profile.get("custom_paid_in_account")
		if not paid_in:
			frappe.throw(
				coded_message(
					"CASH-COUNTER",
					_("Set the POS Profile's Paid In Account before recording a paid-in."),
				)
			)
		return paid_in
	if (paid_out_target or "expense").strip().lower() == "tips":
		tips = profile.get("custom_tips_payable_account")
		if not tips:
			frappe.throw(
				coded_message(
					"CASH-COUNTER",
					_("Set the POS Profile's Tips Payable Account before recording a tip payout."),
				)
			)
		return tips
	paid_out = profile.get("custom_paid_out_account")
	if not paid_out:
		frappe.throw(
			coded_message(
				"CASH-COUNTER",
				_("Set the POS Profile's Paid Out Account before recording a paid-out."),
			)
		)
	return paid_out


def _account_currency(account: str, company_currency: str) -> str:
	return frappe.db.get_value("Account", account, "account_currency") or company_currency


def _resolve_exchange_rate(source_currency: str, target_currency: str, posting_date: str) -> float:
	if not source_currency or not target_currency or source_currency == target_currency:
		return 1.0
	from erpnext.setup.utils import get_exchange_rate

	rate = flt(get_exchange_rate(source_currency, target_currency, posting_date))
	if rate <= 0:
		frappe.throw(
			coded_message(
				"CASH-EXCHANGE-RATE",
				_("Set an exchange rate from {0} to {1} before posting a foreign-currency drawer movement.").format(
					source_currency, target_currency
				),
			)
		)
	return rate


def _is_blind_masked_for_user(profile, user: str | None = None) -> bool:
	user = user or frappe.session.user
	if cint(profile.get("custom_blind_cash_count")):
		return True
	roles = set(frappe.get_roles(user))
	masked_roles = {row.get("role") for row in (profile.get("role_masked_for_amounts") or []) if row.get("role")}
	return bool(masked_roles & roles)


def _compute_expected_drawer_cash(profile, opening) -> float:
	"""Expected cash in this shift's drawer: opening float + submitted cash sales - change + submitted movements."""
	currency = profile.get("currency") or frappe.db.get_value("Company", profile.company, "default_currency")
	till_curr = _till_currency(profile, profile.company)
	precision = currency_precision(currency)
	cash_modes = [
		row.mode_of_payment
		for row in (profile.get("payments") or [])
		if frappe.get_cached_value("Mode of Payment", row.mode_of_payment, "type") == "Cash"
		and not _is_fx_mode(row.mode_of_payment, till_curr)
	]
	cash_mode_set = set(cash_modes)
	drawer_accounts = _drawer_accounts(profile, profile.company)

	# 1. Opening float for Cash tenders on this shift
	opening_doc = frappe.get_doc("POS Opening Entry", opening.name)
	total = 0.0
	for row in opening_doc.get("balance_details") or []:
		if row.get("mode_of_payment") in cash_mode_set:
			total += flt(row.get("opening_amount"))

	# 2. Submitted unconsolidated POS Invoices on this profile since shift start
	start_dt = get_datetime(opening.get("period_start_date")) if opening.get("period_start_date") else None
	invoices = frappe.get_all(
		"POS Invoice",
		filters={"docstatus": 1, "pos_profile": profile.name, "consolidated_invoice": ["is", "not set"]},
		fields=["name", "posting_date", "posting_time", "change_amount", "is_return"],
		limit_page_length=0,
	)
	for inv_row in invoices:
		if start_dt and inv_row.get("posting_date"):
			inv_ts = datetime.combine(
				get_datetime(inv_row.posting_date).date(),
				get_time(inv_row.get("posting_time") or "00:00:00"),
			)
			if inv_ts < start_dt:
				continue
		inv_doc = frappe.get_doc("POS Invoice", inv_row.name)
		cash_paid = 0.0
		for pay in inv_doc.get("payments") or []:
			if pay.get("mode_of_payment") in cash_mode_set:
				cash_paid += flt(pay.get("amount"))
		change = flt(inv_doc.get("change_amount")) if not inv_doc.get("is_return") else 0.0
		total += cash_paid - change

	# 3. Submitted cash movements linked strictly to THIS POS Opening Entry
	movements = till_cash_movements(opening.name, currency=currency)
	for acct, delta in movements.items():
		if acct in drawer_accounts:
			total += flt(delta)

	rounded = flt(total, precision)
	return int(rounded) if precision == 0 else rounded


def _insert_drawer_event(
	*,
	event_type: str,
	profile,
	opening_entry: str | None = None,
	closing_entry: str | None = None,
	approver: str | None = None,
	reason: str,
	note: str = "",
	drawer_expected_cash: float = 0,
	threshold_amount: float = 0,
	drawer_kick_sent: int = 0,
	open_checks_snapshot: str = "",
):
	ev = frappe.get_doc(
		{
			"doctype": "POS Drawer Event",
			"event_type": event_type,
			"company": profile.company,
			"pos_profile": profile.name,
			"branch": profile.get("branch"),
			"pos_opening_entry": opening_entry,
			"pos_closing_entry": closing_entry,
			"operator": frappe.session.user,
			"approver": approver,
			"reason": reason,
			"note": note,
			"drawer_expected_cash": drawer_expected_cash,
			"threshold_amount": threshold_amount,
			"drawer_kick_sent": cint(drawer_kick_sent),
			"open_checks_snapshot": open_checks_snapshot,
			"event_time": now_datetime(),
		}
	)
	ev.flags.pos_drawer_server_insert = True
	ev.flags.ignore_permissions = True
	ev.insert(ignore_permissions=True)
	return ev


def _user_full_name(user: str | None) -> str:
	if not user:
		return ""
	return frappe.db.get_value("User", user, "full_name") or user


def _record_cash_movement_impl(
	*,
	pos_profile: str,
	movement_type: str,
	amount: Any,
	reason: str | None = None,
	reference: str | None = None,
	paid_out_target: str = "expense",
	pos_opening_entry: str | None = None,
	approval_token: str | None = None,
	tip_server: str | None = None,
	allow_pending_draft: bool = False,
	return_entry: bool = False,
) -> Any:
	"""Canonical till cash movement implementation enforcing precision, drawer collision,
	privileges/PIN, Paid-Out Data threshold (None vs 0), multi-currency FX, and tip_server."""
	profile = frappe.get_doc("POS Profile", pos_profile)
	_check_profile_access(profile)

	movement_type = (movement_type or "").strip()
	if movement_type not in LEAVES_DRAWER:
		frappe.throw(
			coded_message("CASH-TYPE", _("Choose Pickup, Loan, Paid Out or Paid In for a till cash movement."))
		)

	currency = profile.get("currency") or frappe.db.get_value("Company", profile.company, "default_currency")
	amount_val = parse_positive_amount(amount, currency)

	opening = _resolve_open_shift(profile, pos_opening_entry=pos_opening_entry, required=True)
	check_drawer_collision(profile, opening.name)

	clean_reason = (reason or "").strip()
	clean_ref = (reference or "").strip()
	if movement_type in ("Paid Out", "Paid In"):
		clean_reason, clean_ref = _validate_reason_and_note(
			clean_reason,
			clean_ref,
			missing_code="CASH-REASON",
			note_code="CASH-REFERENCE",
		)

	clean_target = (paid_out_target or "expense").strip().lower()
	action_key = {
		"Paid Out": "paid_out",
		"Paid In": "paid_in",
		"Pickup": "cash_pickup",
		"Loan": "cash_loan",
	}[movement_type]
	claim = {
		"action": action_key,
		"movement_type": movement_type,
		"amount": amount_val,
		"reason": clean_reason,
		"reference": clean_ref,
		"paid_out_target": clean_target,
		"pos_opening_entry": opening.name,
	}

	posting_date = nowdate()
	approval_currency = profile_approval_currency(profile, frappe, posting_date=posting_date)
	approval_amount = company_approval_amount(profile, amount_val, frappe, currency_and_rate=approval_currency)
	approval = None
	save_as_pending_draft = False
	if movement_type == "Paid Out":
		threshold = paid_out_threshold(profile)
		if threshold is not None and amount_val > threshold:
			if allow_pending_draft and not approval_token:
				# Two-step touchscreen workflow: save Pending Approval draft; never submit
				# without a second authorized person approving.
				save_as_pending_draft = True
			else:
				# Above the till limit: strictly requires a second person (Manager PIN in place)
				approval = _require_till_privilege(
					profile,
					"paid_out",
					opening.name,
					claim,
					token=approval_token,
					amount=approval_amount,
					fallback_privilege="cash_movement",
					require_second_person=True,
				)
	elif movement_type == "Paid In":
		threshold = flt(profile.get("custom_paid_in_approval_threshold"))
		if amount_val > threshold:
			# Above the till limit: strictly requires a second person (Manager PIN in place)
			approval = _require_till_privilege(
				profile,
				"paid_out",
				opening.name,
				claim,
				token=approval_token,
				amount=approval_amount,
				fallback_privilege="cash_movement",
				require_second_person=True,
			)
	elif movement_type == "Loan":
		approval = _require_till_privilege(
			profile,
			"cash_loan",
			opening.name,
			claim,
			token=approval_token,
			amount=approval_amount,
			fallback_privilege="cash_movement",
			allow_cashier_default=False,
		)
	elif movement_type == "Pickup":
		approval = _require_till_privilege(
			profile,
			"cash_pickup",
			opening.name,
			claim,
			token=approval_token,
			amount=approval_amount,
			fallback_privilege="cash_movement",
			allow_cashier_default=True,
		)

	drawer = _single_cash_drawer(profile)
	counter = _counter_account(profile, movement_type, clean_target)
	leaves = LEAVES_DRAWER[movement_type]

	company_currency = approval_currency[0] or currency
	multi_currency, je_accounts = build_movement_je_accounts(
		drawer=drawer,
		counter=counter,
		drawer_leaves=leaves,
		profile_amount=amount_val,
		profile_currency=currency or company_currency,
		company_currency=company_currency,
		posting_date=posting_date,
		cost_center=profile.get("cost_center"),
	)

	clean_server = (
		(tip_server or "").strip() or None
		if movement_type == "Paid Out" and clean_target == "tips"
		else None
	)
	remark_parts = [clean_reason or _("{0} on shift {1}").format(movement_type, opening.name)]
	if clean_ref:
		remark_parts.append(f"Ref: {clean_ref}")

	entry = frappe.new_doc("Journal Entry")
	entry.voucher_type = "Cash Entry"
	entry.company = profile.company
	entry.posting_date = posting_date
	entry.custom_pos_opening_entry = opening.name
	entry.custom_cash_movement_type = movement_type
	entry.custom_cash_movement_reason = clean_reason or None
	entry.custom_cash_movement_reference = clean_ref or None
	entry.custom_tip_server = clean_server
	entry.user_remark = " · ".join(remark_parts)
	if multi_currency:
		entry.multi_currency = 1
	for row in je_accounts:
		entry.append("accounts", row)
	entry.flags.ignore_permissions = True
	if approval:
		entry.flags.cash_movement_approval = {
			"approver": approval.approver,
			"token_consumed": True,
		}
	entry.insert(ignore_permissions=True)
	if not save_as_pending_draft:
		entry.flags.ignore_permissions = True
		entry.submit()

	if return_entry:
		return entry, profile

	drawer_change = -amount_val if leaves else amount_val
	approver_user = entry.get("custom_cash_movement_approver") or (approval.approver if approval else None)
	return {
		"name": entry.name,
		"movement_type": movement_type,
		"amount": amount_val,
		"currency": currency,
		"drawer_change": drawer_change,
		"reason": clean_reason,
		"reference": clean_ref,
		"tip_server": clean_server or "",
		"tip_server_name": _user_full_name(clean_server),
		"docstatus": cint(entry.docstatus),
		"status": "Submitted" if cint(entry.docstatus) == 1 else "Pending Approval",
		"owner": entry.owner,
		"owner_name": _user_full_name(entry.owner),
		"approver": approver_user,
		"approver_name": _user_full_name(approver_user),
	}


@frappe.whitelist(methods=["POST"])
def record_cash_movement(
	pos_profile: str,
	movement_type: str,
	amount: Any,
	reason: str | None = None,
	reference: str | None = None,
	paid_out_target: str = "expense",
	pos_opening_entry: str | None = None,
	approval_token: str | None = None,
	tip_server: str | None = None,
) -> dict[str, Any]:
	"""Record & post a native Cash Entry Journal Entry (Pickup, Loan, Paid Out, Paid In)
	with in-place Manager PIN approval above limits — never requiring a trip to Desk."""
	return _record_cash_movement_impl(
		pos_profile=pos_profile,
		movement_type=movement_type,
		amount=amount,
		reason=reason,
		reference=reference,
		paid_out_target=paid_out_target,
		pos_opening_entry=pos_opening_entry,
		approval_token=approval_token,
		tip_server=tip_server,
		allow_pending_draft=False,
		return_entry=False,
	)


@frappe.whitelist(methods=["GET"])
def get_till_drawer_status(pos_profile: str, pos_opening_entry: str | None = None) -> dict[str, Any]:
	"""Return current drawer cash pull threshold status, respecting blind close masking."""
	profile = frappe.get_doc("POS Profile", pos_profile)
	_check_profile_access(profile)
	currency = profile.get("currency") or frappe.db.get_value("Company", profile.company, "default_currency")
	opening = _resolve_open_shift(profile, pos_opening_entry=pos_opening_entry, required=False)
	threshold = flt(profile.get("custom_cash_pull_threshold"))
	blind = _is_blind_masked_for_user(profile)

	if not opening:
		return {
			"pos_profile": profile.name,
			"currency": currency,
			"opening_entry": None,
			"blind_close": blind,
			"cash_pull_threshold": threshold,
			"threshold_exceeded": False,
			"expected_drawer_cash": None,
			"suggested_pickup_amount": None,
			"threshold_exception_count": 0,
			"no_sale_count": 0,
			"over_short_tolerance": flt(profile.get("custom_over_short_tolerance")),
			"paid_out_threshold": paid_out_threshold(profile),
			"paid_in_threshold": flt(profile.get("custom_paid_in_approval_threshold")),
		}

	expected_cash = _compute_expected_drawer_cash(profile, opening)
	threshold_exceeded = bool(threshold > 0 and expected_cash >= threshold)
	precision = currency_precision(currency)
	suggested = None
	if not blind and threshold_exceeded:
		diff = max(0.0, expected_cash - threshold * 0.5)
		suggested = int(flt(diff, 0)) if precision == 0 else flt(diff, precision)

	no_sale_count = frappe.db.count(
		"POS Drawer Event", {"pos_opening_entry": opening.name, "event_type": "No Sale"}
	)
	exc_count = frappe.db.count(
		"POS Drawer Event", {"pos_opening_entry": opening.name, "event_type": "Threshold Exception"}
	)
	return {
		"pos_profile": profile.name,
		"currency": currency,
		"opening_entry": opening.name,
		"opening_user": opening.user,
		"blind_close": blind,
		"cash_pull_threshold": threshold,
		"threshold_exceeded": threshold_exceeded,
		"expected_drawer_cash": None if blind else expected_cash,
		"suggested_pickup_amount": None if blind else suggested,
		"threshold_exception_count": cint(exc_count),
		"no_sale_count": cint(no_sale_count),
		"over_short_tolerance": flt(profile.get("custom_over_short_tolerance")),
		"paid_out_threshold": paid_out_threshold(profile),
		"paid_in_threshold": flt(profile.get("custom_paid_in_approval_threshold")),
	}


@frappe.whitelist(methods=["POST"])
def log_cash_pull_exception(
	pos_profile: str,
	reason: str,
	note: str = "",
	approval_token: str | None = None,
	pos_opening_entry: str | None = None,
) -> dict[str, Any]:
	"""Log a Simphony Opt 258 Threshold Level Exception with Manager PIN and mandatory reason."""
	profile = frappe.get_doc("POS Profile", pos_profile)
	_check_profile_access(profile)
	opening = _resolve_open_shift(profile, pos_opening_entry=pos_opening_entry, required=True)
	check_drawer_collision(profile, opening.name)

	clean_reason, clean_note = _validate_reason_and_note(
		reason, note, missing_code="CASH-REASON", note_code="CASH-REFERENCE"
	)
	currency = profile.get("currency") or frappe.db.get_value("Company", profile.company, "default_currency")
	precision = currency_precision(currency)
	raw_threshold = flt(profile.get("custom_cash_pull_threshold"), precision)
	threshold = int(raw_threshold) if precision == 0 else raw_threshold
	expected_cash = _compute_expected_drawer_cash(profile, opening)

	claim = {
		"action": "threshold_exception",
		"pos_profile": profile.name,
		"pos_opening_entry": opening.name,
		"threshold_amount": threshold,
		"reason": clean_reason,
	}
	# Simphony Opt 258 (Threshold Level Exception) is Manager-only
	approval = _require_till_privilege(
		profile,
		"cash_pickup",
		opening.name,
		claim,
		token=approval_token,
		amount=_company_till_amount(profile, expected_cash),
		fallback_privilege="cash_movement",
		allow_cashier_default=False,
	)
	approver = approval.approver if approval else None
	ev = _insert_drawer_event(
		event_type="Threshold Exception",
		profile=profile,
		opening_entry=opening.name,
		approver=approver,
		reason=clean_reason,
		note=clean_note,
		drawer_expected_cash=expected_cash,
		threshold_amount=threshold,
	)
	return {
		"name": ev.name,
		"event_type": ev.event_type,
		"pos_opening_entry": opening.name,
		"reason": clean_reason,
		"note": clean_note,
		"operator": ev.operator,
		"approver": approver,
		"approver_name": _user_full_name(approver),
		"event_time": str(ev.event_time),
	}


@frappe.whitelist(methods=["POST"])
def trigger_no_sale(
	pos_profile: str,
	reason: str,
	note: str = "",
	approval_token: str | None = None,
	pos_opening_entry: str | None = None,
) -> dict[str, Any]:
	"""Audited No Sale cash drawer kick with reason and Manager PIN when not allowed alone."""
	profile = frappe.get_doc("POS Profile", pos_profile)
	_check_profile_access(profile)
	opening = _resolve_open_shift(profile, pos_opening_entry=pos_opening_entry, required=True)
	check_drawer_collision(profile, opening.name)

	clean_reason, clean_note = _validate_reason_and_note(
		reason, note, missing_code="NO-SALE-REASON", note_code="NO-SALE-NOTE"
	)

	claim = {
		"action": "no_sale",
		"pos_profile": profile.name,
		"pos_opening_entry": opening.name,
		"reason": clean_reason,
		"note": clean_note,
	}
	approval = _require_till_privilege(
		profile,
		"no_sale",
		opening.name,
		claim,
		token=approval_token,
		allow_cashier_default=False,
	)
	approver = approval.approver if approval else None
	ev = _insert_drawer_event(
		event_type="No Sale",
		profile=profile,
		opening_entry=opening.name,
		approver=approver,
		reason=clean_reason,
		note=clean_note,
		drawer_kick_sent=1,
	)
	no_sale_count = frappe.db.count(
		"POS Drawer Event", {"pos_opening_entry": opening.name, "event_type": "No Sale"}
	)
	return {
		"event_name": ev.name,
		"event_type": "No Sale",
		"pos_opening_entry": opening.name,
		"reason": clean_reason,
		"note": clean_note,
		"operator": ev.operator,
		"approver": approver,
		"approver_name": _user_full_name(approver),
		"drawer_kick_sent": 1,
		"drawer_kick_hex": DRAWER_KICK_HEX,
		"drawer_kick_command": DRAWER_KICK_COMMAND,
		"no_sale_count_for_shift": cint(no_sale_count),
		"qz_print": cint(profile.get("qz_print")),
		"qz_host": profile.get("qz_host") or "",
		"event_time": str(ev.event_time),
	}


@frappe.whitelist(methods=["GET"])
def get_shift_x_report(pos_profile: str, pos_opening_entry: str | None = None) -> dict[str, Any]:
	"""Mid-shift X-report snapshot: No Sale count, cash movements, threshold exceptions, open checks."""
	profile = frappe.get_doc("POS Profile", pos_profile)
	_check_profile_access(profile)
	opening = _resolve_open_shift(profile, pos_opening_entry=pos_opening_entry, required=True)
	currency = profile.get("currency") or frappe.db.get_value("Company", profile.company, "default_currency")
	blind = _is_blind_masked_for_user(profile)

	no_sales = frappe.get_all(
		"POS Drawer Event",
		filters={"pos_opening_entry": opening.name, "event_type": "No Sale"},
		fields=["name", "operator", "approver", "reason", "note", "event_time"],
		order_by="event_time desc",
		limit_page_length=200,
	)
	exceptions = frappe.get_all(
		"POS Drawer Event",
		filters={"pos_opening_entry": opening.name, "event_type": "Threshold Exception"},
		fields=["name", "operator", "approver", "reason", "threshold_amount", "event_time"],
		order_by="event_time desc",
		limit_page_length=200,
	)
	jes = frappe.get_all(
		"Journal Entry",
		filters={"custom_pos_opening_entry": opening.name, "docstatus": ["in", [0, 1]]},
		fields=[
			"name",
			"custom_cash_movement_type",
			"custom_cash_movement_reason",
			"custom_cash_movement_reference",
			"custom_cash_movement_approver",
			"total_debit",
			"docstatus",
			"owner",
			"creation",
		],
		order_by="creation desc",
		limit_page_length=200,
	)
	drawer_accounts = _drawer_accounts(profile, profile.company)
	net_by_acct = till_cash_movements(opening.name, currency=currency)
	net_drawer_movement = sum(flt(v) for acct, v in net_by_acct.items() if acct in drawer_accounts)
	precision = currency_precision(currency)
	net_drawer_movement = int(flt(net_drawer_movement, 0)) if precision == 0 else flt(net_drawer_movement, precision)

	open_checks = frappe.get_all(
		"POS Invoice",
		filters={"pos_profile": profile.name, "docstatus": 0},
		fields=["name", "customer", "restaurant_table", "grand_total"],
		limit_page_length=200,
	)
	expected_cash = None if blind else _compute_expected_drawer_cash(profile, opening)
	return {
		"pos_profile": profile.name,
		"pos_opening_entry": opening.name,
		"opening_user": opening.user,
		"currency": currency,
		"blind_close": blind,
		"expected_drawer_cash": expected_cash,
		"net_drawer_movement": net_drawer_movement,
		"no_sale_count": len(no_sales),
		"no_sale_events": no_sales,
		"threshold_exception_count": len(exceptions),
		"threshold_exceptions": exceptions,
		"movements": jes,
		"open_checks_count": len(open_checks),
		"open_checks": open_checks,
	}


def _company_till_amount(profile, amount, *, posting_date=None, currency=None):
	approval_currency = profile_approval_currency(profile, frappe, posting_date=posting_date, currency=currency)
	return company_approval_amount(profile, amount, frappe, currency_and_rate=approval_currency)


def _can_perform_over_short_solo(user: str, profile, opening_user: str | None, max_abs_diff: float) -> bool:
	"""Whether ``user`` may submit an over-tolerance closing variance without a second-person PIN.

	- When POS Privilege Rule rows exist for the company: delegates to B2a's ``override.may_perform``
	  for ``over_short_close`` covering ``max_abs_diff`` (so ``may_perform=1`` roles may act alone
	  within their ``max_amount`` cap, while ``may_perform=0`` roles such as ``URY Cashier`` and
	  over-cap variances strictly require a second-person PIN).
	- Without an over_short_close rule, every operator needs an independent manager PIN.
	"""
	if not user or user == "Guest":
		return False
	override_mod = _load_override_module()
	is_non_interactive = getattr(override_mod, "_is_non_interactive_or_agent_session", None) if override_mod else None
	if callable(is_non_interactive) and is_non_interactive(user):
		return False
	if not frappe.db.exists("POS Privilege Rule", {"company": profile.company, "privilege": "over_short_close"}):
		return False
	if user == "Administrator":
		return True
	if override_mod:
		code = _resolve_privilege_code(override_mod, "over_short_close")
		return bool(override_mod.may_perform(user, profile.name, code, amount=_company_till_amount(profile, max_abs_diff)))

	return False


def _refuse_if_pending_movements(opening_name: str) -> None:
	pending = frappe.get_all(
		"Journal Entry",
		filters={"custom_pos_opening_entry": opening_name, "docstatus": 0},
		pluck="name",
	)
	if pending:
		frappe.throw(
			coded_message(
				"CLOSE-PENDING-MOVEMENT",
				_(
					"Submit or delete the shift's pending cash movements "
					"before closing: {0}."
				).format(", ".join(pending)),
			)
		)


def _cash_variances_above_tolerance(doc, profile):
	"""Return (exceeding_list, tolerance, precision) for Cash reconciliation rows beyond tolerance."""
	currency = profile.get("currency") or frappe.db.get_value("Company", profile.company, "default_currency")
	precision = currency_precision(currency)
	tolerance = flt(profile.get("custom_over_short_tolerance"), precision)
	if tolerance < 0:
		tolerance = 0.0
	exceeding = []
	for row in doc.get("payment_reconciliation") or []:
		if frappe.get_cached_value("Mode of Payment", row.mode_of_payment, "type") != "Cash":
			continue
		diff = flt(row.difference, precision)
		if abs(diff) > tolerance + 1e-9:
			exceeding.append((row.mode_of_payment, diff))
			continue
		tender_curr = (row.get("custom_tender_currency") or "").strip().upper()
		home_curr = (currency or "").strip().upper()
		if tolerance <= 0 and tender_curr and tender_curr != home_curr:
			fx_prec = currency_precision(tender_curr)
			fx_diff = flt(row.get("custom_foreign_difference"), fx_prec)
			if abs(fx_diff) > 1e-9:
				if abs(diff) <= 1e-9:
					foreign_expected = flt(row.get("custom_expected_foreign_amount"))
					if foreign_expected > 0 and flt(row.get("expected_amount")) > 0:
						rate = flt(row.get("expected_amount")) / foreign_expected
					else:
						rate = _resolve_exchange_rate(tender_curr, home_curr, doc.get("posting_date") or nowdate())
					diff = fx_diff * rate
				exceeding.append((row.mode_of_payment, diff))
	return exceeding, tolerance, precision


def _is_concurrent_row_change_error(exc: BaseException) -> bool:
	"""Detect MariaDB REPEATABLE-READ concurrent row-change / deadlock errors (errno 1020 / 1213)."""
	deadlock_cls = getattr(frappe, "QueryDeadlockError", None)
	if isinstance(deadlock_cls, type) and isinstance(exc, deadlock_cls):
		return True
	exc_mod = getattr(frappe, "exceptions", None)
	mod_deadlock = getattr(exc_mod, "QueryDeadlockError", None) if exc_mod else None
	if isinstance(mod_deadlock, type) and isinstance(exc, mod_deadlock):
		return True
	args = getattr(exc, "args", ()) or ()
	if args and args[0] in (1020, 1213):
		return True
	text = str(exc)
	return "1020" in text and "Record has changed since last read" in text


def _raise_already_closed_on_deadlock(pos_opening_entry: str) -> None:
	rollback_fn = getattr(frappe.db, "rollback", None)
	if callable(rollback_fn):
		rollback_fn()
	frappe.throw(
		coded_message(
			"CLOSE-ALREADY-CLOSED",
			_("This shift ({0}) is already closed.").format(pos_opening_entry),
		)
	)


def _lock_opening_entry_for_close(pos_opening_entry: str, fields: list[str]):
	deadlocked = False
	try:
		return frappe.db.get_value(
			"POS Opening Entry",
			pos_opening_entry,
			fields,
			as_dict=True,
			for_update=True,
		)
	except Exception as exc:
		if _is_concurrent_row_change_error(exc):
			deadlocked = True
		else:
			raise
	if deadlocked:
		_raise_already_closed_on_deadlock(pos_opening_entry)


def _blind_safe_variance_refusal(profile, tolerance: float) -> None:
	blind = _is_blind_masked_for_user(profile)
	if blind:
		msg = _(
			"Counted cash is outside this till's allowed variance. "
			"Recount the drawer or ask a manager to approve with their PIN and a reason."
		)
	else:
		msg = _(
			"Cash variance exceeds the till's allowed tolerance ({0}). "
			"Enter a reason and get manager PIN approval."
		).format(tolerance)
	frappe.throw(coded_message("CLOSE-VARIANCE-APPROVAL", msg), frappe.PermissionError)


def validate_closing_controls(doc, method=None) -> None:
	"""POS Closing Entry before_submit gate (runs for POS API, Desk, REST, and offline replay).

	Enforces:
	1. FOR UPDATE lock on POS Opening Entry + refuse closing an already-closed shift (no double close).
	2. Non-negative closing amounts.
	3. Close Another Person's Till (`close_other_till`) privilege / PIN gate.
	4. Over/Short variance tolerance (`over_short_close`) privilege / PIN + reason gate,
	   strictly hiding expected/variance figures in blind close mode.
	5. Server-stamped `custom_no_sale_count` for X/Z reports.
	"""
	for row in doc.get("payment_reconciliation") or []:
		if flt(row.get("closing_amount")) < 0:
			frappe.throw(
				coded_message(
					"CLOSE-NEGATIVE-AMOUNT",
					_("Counted closing amount for {0} cannot be negative.").format(row.get("mode_of_payment") or _("tender")),
				)
			)

	opening_name = doc.get("pos_opening_entry")
	if not opening_name:
		return

	# Lock the POS Opening Entry row to serialize concurrent close & settle and prevent double close
	opening = _lock_opening_entry_for_close(
		opening_name,
		["name", "status", "docstatus", "user", "pos_profile", "company"],
	)
	if not opening:
		return

	if cint(opening.docstatus) != 1 or opening.status != "Open":
		frappe.throw(
			coded_message(
				"CLOSE-ALREADY-CLOSED",
				_("This shift ({0}) is already closed.").format(opening_name),
			)
		)

	_refuse_if_existing_closing(opening_name, current_name=doc.get("name"))

	flags = getattr(doc, "flags", None)
	if not getattr(flags, "pos_force_close", False):
		_refuse_if_pending_movements(opening_name)

	profile_name = doc.get("pos_profile") or opening.pos_profile
	if not profile_name or not frappe.db.exists("POS Profile", profile_name):
		return
	profile = frappe.get_doc("POS Profile", profile_name)

	# Gate: closing another person's till
	session_user = frappe.session.user
	holder = opening.user or doc.get("user")
	if holder and session_user and holder.casefold() != session_user.casefold():
		close_other_approval = getattr(flags, "close_other_approval", None)
		if isinstance(close_other_approval, dict) and close_other_approval.get("token_consumed") and close_other_approval.get("approver"):
			doc.custom_close_approver = close_other_approval["approver"]
		elif not _may_perform_till_privilege(session_user, profile, "close_other_till"):
			frappe.throw(
				coded_message("AUTH-REQUIRED", _("Manager PIN approval is required to close another person's till.")),
				frappe.PermissionError,
			)
		else:
			doc.custom_close_approver = session_user

	# Gate: Over/Short variance above till tolerance
	exceeding, tolerance, _precision = _cash_variances_above_tolerance(doc, profile)
	if exceeding:
		max_abs_diff = max(abs(diff) for _mode, diff in exceeding)
		over_short_approval = getattr(flags, "over_short_approval", None)
		if isinstance(over_short_approval, dict) and over_short_approval.get("token_consumed") and over_short_approval.get("approver"):
			approver = str(over_short_approval["approver"]).strip()
			excluded = {(session_user or "").casefold(), (holder or "").casefold()}
			if approver.casefold() in excluded:
				frappe.throw(
					coded_message("AUTH-SELF", _("You cannot approve your own over/short variance. Ask another manager.")),
					frappe.PermissionError,
				)
			if not (doc.get("custom_over_short_reason") or "").strip():
				frappe.throw(
					coded_message("CLOSE-OVER-SHORT-REASON", _("Enter an Over/Short reason when variance exceeds tolerance."))
				)
			doc.custom_over_short_approver = approver
		elif not _can_perform_over_short_solo(session_user, profile, holder, max_abs_diff):
			blind = _is_blind_masked_for_user(profile, session_user)
			if blind:
				msg = _(
					"Counted cash is outside this till's allowed variance. "
					"Recount the drawer or ask a manager to approve with their PIN and a reason."
				)
			else:
				msg = _(
					"Cash variance exceeds the till's allowed tolerance ({0}). "
					"Enter a reason and get manager PIN approval."
				).format(tolerance)
			frappe.throw(coded_message("CLOSE-VARIANCE-APPROVAL", msg), frappe.PermissionError)

	# Server-stamp shift No Sale count for X/Z reports
	if frappe.db.table_exists("POS Drawer Event"):
		doc.custom_no_sale_count = cint(
			frappe.db.count("POS Drawer Event", {"pos_opening_entry": opening_name, "event_type": "No Sale"})
		)


def validate_closing_cancel(doc, method=None) -> None:
	"""POS Closing Entry before_cancel gate: reopening a closed till requires `reopen_till` privilege or PIN."""
	profile_name = doc.get("pos_profile")
	if not profile_name or not frappe.db.exists("POS Profile", profile_name):
		return
	profile = frappe.get_doc("POS Profile", profile_name)
	flags = getattr(doc, "flags", None)
	reopen_approval = getattr(flags, "reopen_till_approval", None)
	if isinstance(reopen_approval, dict) and reopen_approval.get("token_consumed") and reopen_approval.get("approver"):
		return
	if _may_perform_till_privilege(frappe.session.user, profile, "reopen_till"):
		return
	frappe.throw(
		coded_message("AUTH-REQUIRED", _("Manager PIN approval is required to reopen a closed till.")),
		frappe.PermissionError,
	)


def _mode_tender_currency(mode: str, home_currency: str | None) -> str | None:
	"""Return the foreign tender currency code for ``mode`` when distinct from ``home_currency``."""
	if not mode:
		return None
	try:
		curr = frappe.db.get_value("Mode of Payment", mode, "custom_tender_currency")
	except Exception:
		curr = None
	if not isinstance(curr, str) or not curr.strip():
		return None
	norm = curr.strip().upper()
	home = (home_currency or "").strip().upper()
	return norm if norm and norm != home else None


def _parse_counted_payments(counted_payments: Any, currency: str | None) -> list[dict[str, Any]]:
	if isinstance(counted_payments, str):
		counted_payments = frappe.parse_json(counted_payments) or []
	if not isinstance(counted_payments, (list, tuple)):
		frappe.throw(coded_message("CLOSE-INVALID-COUNT", _("Provide counted closing amounts per payment mode.")))
	precision = currency_precision(currency)
	parsed = []
	for row in counted_payments:
		if not isinstance(row, dict):
			continue
		mode = (row.get("mode_of_payment") or "").strip()
		if not mode:
			continue
		raw = row.get("closing_amount", 0)
		if isinstance(raw, bool) or raw is None or raw == "":
			val = 0.0
		else:
			try:
				val = float(raw)
			except (TypeError, ValueError):
				frappe.throw(coded_message("CLOSE-INVALID-COUNT", _("Counted amount for {0} must be a number.").format(mode)))
		if not math.isfinite(val):
			frappe.throw(coded_message("CLOSE-INVALID-COUNT", _("Counted amount for {0} must be finite.").format(mode)))
		if val < 0:
			frappe.throw(
				coded_message("CLOSE-NEGATIVE-AMOUNT", _("Counted closing amount for {0} cannot be negative.").format(mode))
			)
		rounded = flt(val, precision)
		if abs(val - rounded) > 1e-6:
			frappe.throw(
				coded_message(
					"CASH-PRECISION",
					_("{0} amounts must match currency decimal precision ({1}).").format(currency or _("Currency"), precision),
				)
			)
		amt = int(rounded) if precision == 0 else rounded
		entry: dict[str, Any] = {"mode_of_payment": mode, "closing_amount": amt}

		raw_fx = row.get("custom_closing_foreign_amount")
		if raw_fx is not None and raw_fx != "":
			fx_curr = _mode_tender_currency(mode, currency)
			if fx_curr:
				if isinstance(raw_fx, bool):
					frappe.throw(
						coded_message("CLOSE-INVALID-COUNT", _("Counted foreign amount for {0} must be a number.").format(mode))
					)
				try:
					fx_val = float(raw_fx)
				except (TypeError, ValueError):
					frappe.throw(
						coded_message("CLOSE-INVALID-COUNT", _("Counted foreign amount for {0} must be a number.").format(mode))
					)
				if not math.isfinite(fx_val):
					frappe.throw(
						coded_message("CLOSE-INVALID-COUNT", _("Counted foreign amount for {0} must be finite.").format(mode))
					)
				if fx_val < 0:
					frappe.throw(
						coded_message(
							"CLOSE-NEGATIVE-AMOUNT",
							_("Counted closing amount for {0} cannot be negative.").format(mode),
						)
					)
				fx_precision = currency_precision(fx_curr)
				fx_rounded = flt(fx_val, fx_precision)
				if abs(fx_val - fx_rounded) > 1e-6:
					frappe.throw(
						coded_message(
							"CASH-PRECISION",
							_("{0} amounts must match currency decimal precision ({1}).").format(fx_curr, fx_precision),
						)
					)
				entry["custom_closing_foreign_amount"] = int(fx_rounded) if fx_precision == 0 else fx_rounded

		parsed.append(entry)
	return parsed


def _new_counted_closing(profile, opening, counts, period_end_date):
	end_dt = get_datetime(period_end_date) if period_end_date else now_datetime()
	closing = frappe.new_doc("POS Closing Entry")
	closing.pos_opening_entry = opening.name
	closing.pos_profile = profile.name
	closing.company = profile.company
	# Native ERPNext rule: closing.user MUST equal opening.user (till holder)
	closing.user = opening.user
	closing.period_start_date = opening.period_start_date
	closing.period_end_date = end_dt.strftime("%Y-%m-%d %H:%M:%S.%f")
	closing.posting_date = end_dt.strftime("%Y-%m-%d")
	closing.posting_time = end_dt.strftime("%H:%M:%S.%f")
	for row in counts:
		rec_row: dict[str, Any] = {
			"mode_of_payment": row["mode_of_payment"],
			"closing_amount": row["closing_amount"],
		}
		if "custom_closing_foreign_amount" in row:
			rec_row["custom_closing_foreign_amount"] = row["custom_closing_foreign_amount"]
		closing.append("payment_reconciliation", rec_row)
	return closing


def _signed_cash_variances(closing, profile):
	"""Include both tender and company currency for FX cash rows, even within tolerance."""
	currency = (profile.get("currency") or frappe.db.get_value(
		"Company", profile.company, "default_currency"
	) or "").strip().upper()
	precision = currency_precision(currency)
	company_quote = None
	variances = []
	for row in closing.get("payment_reconciliation") or []:
		if frappe.get_cached_value("Mode of Payment", row.mode_of_payment, "type") != "Cash":
			continue
		difference = flt(row.get("difference"), precision)
		tender_currency = (row.get("custom_tender_currency") or "").strip().upper()
		foreign_variance = row.get("custom_foreign_difference")
		if tender_currency and tender_currency != currency and foreign_variance not in (None, ""):
			if company_quote is None:
				company_quote = profile_approval_currency(profile, frappe, posting_date=closing.get("posting_date"))
			company_amount = company_approval_amount(profile, difference, frappe, currency_and_rate=company_quote)
			variances.append((
				row.mode_of_payment,
				tender_currency,
				flt(foreign_variance, currency_precision(tender_currency)),
				company_quote[0],
				math.copysign(company_amount, difference),
			))
		else:
			variances.append((row.mode_of_payment, currency, difference))
	return tuple(sorted(variances))


def over_short_approval_amount(profile, opening_name, counted_payments, *, period_end_date=None):
	amount, _ = over_short_approval_context(profile, opening_name, counted_payments, period_end_date=period_end_date)
	return amount


def over_short_approval_context(profile, opening_name, counted_payments, *, period_end_date=None):
	"""Price the cap and collect signed tenders from an unsaved closing document."""
	from ury.ury.hooks import ury_pos_closing_entry

	opening = _resolve_open_shift(profile, pos_opening_entry=opening_name, required=True)
	currency = profile.get("currency") or frappe.db.get_value("Company", profile.company, "default_currency")
	counts = _parse_counted_payments(counted_payments, currency)
	closing = _new_counted_closing(profile, opening, counts, period_end_date)
	if ury_pos_closing_entry._is_pos_invoice_mode():
		ury_pos_closing_entry._set_expected_amounts(closing)
	ury_pos_closing_entry.calculate_closing_amount(closing, None)
	variances, _, _ = _cash_variances_above_tolerance(closing, profile)
	return _company_over_short_amount(closing, profile, variances), _signed_cash_variances(closing, profile)


def _company_over_short_amount(closing, profile, variances):
	max_abs_diff = max((abs(diff) for _, diff in variances), default=0.0)
	return _company_till_amount(profile, max_abs_diff, posting_date=closing.get("posting_date"))


@frappe.whitelist(methods=["GET"])
def list_open_tills(pos_profile: str, opening_entry: str | None = None) -> list[dict[str, Any]]:
	"""List all open shifts for ``pos_profile`` (no financial totals exposed; safe for blind mode)."""
	profile = frappe.get_doc("POS Profile", pos_profile)
	_check_profile_access(profile)
	filters = {"pos_profile": profile.name}
	fields = ["name", "pos_profile", "user", "period_start_date", "posting_date"]
	if opening_entry is None:
		filters.update(docstatus=1, status="Open")
	else:
		filters["name"] = opening_entry
		fields.extend(["docstatus", "status"])
	rows = frappe.get_all(
		"POS Opening Entry",
		filters=filters,
		fields=fields,
		order_by="period_start_date desc",
		limit_page_length=50,
	)
	if opening_entry is not None:
		rows = [row for row in rows if row.docstatus == 1 and row.status in ("Open", "Closed")]
		if not rows or not frappe.has_permission("POS Opening Entry", "read", doc=opening_entry):
			frappe.throw(_("Not permitted to access this till."), frappe.PermissionError)
		if rows[0].docstatus != 1 or rows[0].status != "Open":
			return []
	current = (frappe.session.user or "").casefold()
	return [
		{
			"name": r.name,
			"pos_profile": r.pos_profile,
			"user": r.user,
			"user_name": _user_full_name(r.user),
			"period_start_date": str(r.period_start_date or ""),
			"posting_date": str(r.posting_date or ""),
			"is_own": (r.user or "").casefold() == current,
		}
		for r in rows
	]


@frappe.whitelist(methods=["GET"])
def list_closed_tills(pos_profile: str, limit: int = 20) -> list[dict[str, Any]]:
	"""List recent submitted POS Closing Entries for ``pos_profile`` (for Reopen Till UI)."""
	profile = frappe.get_doc("POS Profile", pos_profile)
	_check_profile_access(profile)
	rows = frappe.get_all(
		"POS Closing Entry",
		filters={"pos_profile": profile.name, "docstatus": 1},
		fields=[
			"name",
			"pos_opening_entry",
			"user",
			"posting_date",
			"period_start_date",
			"period_end_date",
			"status",
			"custom_force_closed",
			"custom_no_sale_count",
		],
		order_by="period_end_date desc, creation desc",
		limit_page_length=min(max(1, cint(limit)), 50),
	)
	return [
		{
			"name": r.name,
			"pos_opening_entry": r.pos_opening_entry,
			"user": r.user,
			"user_name": _user_full_name(r.user),
			"posting_date": str(r.posting_date or ""),
			"period_start_date": str(r.period_start_date or ""),
			"period_end_date": str(r.period_end_date or ""),
			"status": r.status or "Submitted",
			"force_closed": bool(cint(r.get("custom_force_closed"))),
			"no_sale_count": cint(r.get("custom_no_sale_count")),
		}
		for r in rows
	]


@frappe.whitelist(methods=["GET"])
def get_target_close_context(pos_opening_entry: str):
	"""Resolve a readable open shift without changing the operator's active outlet."""
	if not frappe.db.exists("POS Opening Entry", pos_opening_entry) or not frappe.has_permission(
		"POS Opening Entry", "read", doc=pos_opening_entry
	):
		frappe.throw(_("Not permitted to access this till."), frappe.PermissionError)
	opening = frappe.get_doc("POS Opening Entry", pos_opening_entry)
	profile = frappe.get_doc("POS Profile", opening.pos_profile)
	_check_profile_access(profile)
	if opening.docstatus != 1 or opening.status != "Open":
		frappe.throw(coded_message("CLOSE-ALREADY-CLOSED", _("This shift is closed.")))
	from ury.ury_pos.api import _profile_payment_modes

	modes = _profile_payment_modes(profile)
	return {
		"profile": {
			"name": profile.name, "company": profile.company,
			"owner": next((row.user for row in profile.get("applicable_for_users") or [] if row.get("custom_main_cashier")), None),
			"currency": _till_currency(profile, profile.company),
			"multiple_cashier": cint(profile.get("custom_enable_multiple_cashier")),
			"custom_blind_cash_count": cint(_is_blind_masked_for_user(profile)),
			"require_tip_declaration": cint(profile.get("custom_require_tip_declaration")),
			"require_over_short_reason": cint(profile.get("custom_require_over_short_reason")),
			"over_short_reason_tolerance": flt(profile.get("custom_over_short_reason_tolerance")),
			"payment_mode_accounts": {m["mode_of_payment"]: m["default_account"] for m in modes},
			"payment_mode_meta": {m["mode_of_payment"]: {"type": m["type"], "overtender_rule": frappe.get_cached_value(
				"Mode of Payment", m["mode_of_payment"], "custom_overtender_rule") or "Refuse"} for m in modes},
		},
		"modes": modes,
	}


def _blocking_closing(opening_name: str, *, for_update=False, current_name=None):
	# A cancelled document remains active until its asynchronous reversal finishes.
	# Mutating callers hold the opening lock and must read current closing rows.
	filters = {"pos_opening_entry": opening_name}
	if current_name:
		filters["name"] = ["!=", current_name]
	for state in ({"docstatus": 2, "status": ["in", ["Queued", "Failed"]]}, {"docstatus": 1}):
		rows = frappe.db.get_values(
			"POS Closing Entry", {**filters, **state}, ["name", "status", "docstatus"],
			as_dict=True, order_by="creation desc", limit=1, for_update=for_update,
		)
		if rows:
			return rows[0]
	return None


def _refuse_if_existing_closing(opening_name: str, *, current_name: str | None = None) -> None:
	other = _blocking_closing(opening_name, for_update=True, current_name=current_name)
	if other:
		frappe.throw(coded_message("CLOSE-ALREADY-CLOSED", _(
			"This shift ({0}) already has a closing ({1}, status {2}). Open Close POS to retry or review it instead of closing again."
		).format(opening_name, other.name, other.status or "Submitted")))


def _may_retry_till_close(user: str | None, profile, closing) -> bool:
	if not user or user == "Guest" or not TILL_OPERATOR_ROLES.intersection(frappe.get_roles(user)):
		return False
	if (closing.owner or "").casefold() == user.casefold():
		return True
	return _may_perform_till_privilege(user, profile, "close_other_till")


# ERPNext's own shortage sentence. A later entry adds a date and voucher, which can name a customer.
_STOCK_SHORTAGE = re.compile(
	r"(\d[\d,.]* units of Item [^\n]+? needed in Warehouse [^\n]+?)"
	r"(?: on \d{4}-\d{2}-\d{2} [^\n]+?)?( to complete this transaction\.)"
)

_CONSOLIDATION_ERROR_RULES: tuple[tuple[str, tuple[re.Pattern[str], ...], str, str], ...] = (
	(
		"CLOSE-UNPAID-CONSOLIDATION",
		(
			re.compile(r"\bCLOSE-UNPAID-CONSOLIDATION\b", re.IGNORECASE),
			re.compile(r"at\s+least\s+one\s+mode\s+of\s+payment\s+is\s+required", re.IGNORECASE),
		),
		"On-account or zero-payment checks could not be consolidated because an invoice with no payment row was rejected. Ask a manager or administrator to verify POS consolidation settlement configuration and retry.",
		"Shift consolidation could not complete because of a payment-settlement configuration error. Ask a manager to review the details and retry.",
	),
	(
		"CLOSE-FOREIGN-RECEIVABLE",
		(
			re.compile(r"\bCLOSE-FOREIGN-RECEIVABLE\b", re.IGNORECASE),
			re.compile(r"party\s+account\s+currency\s+should\s+be\s+same\s+as", re.IGNORECASE),
			re.compile(r"accounting\s+entry\s+for\s+customer\b.*?\bcan\s+only\s+be\s+made\s+in\s+currency", re.IGNORECASE | re.DOTALL),
			re.compile(r"please\s+set\s+default\s+receivable\s+account", re.IGNORECASE),
			re.compile(r"not\s+a\s+receivable\s+account", re.IGNORECASE),
			re.compile(r"(?:receivable\s+account|debit\s+to)\b.*?\b(?:missing|mandatory|not\s+found|disabled|currency|different\s+company|must\s+be)", re.IGNORECASE | re.DOTALL),
		),
		"Missing or mismatched Receivable account for consolidated customer invoices. Configure a matching Receivable Party Account (or enable single-party multi-currency invoices in Accounts Settings) and retry.",
		"Shift consolidation is blocked by a receivable account configuration error. Ask a manager to review the accounting setup and retry.",
	),
	(
		"CLOSE-CHANGE-ACCOUNT",
		(
			re.compile(r"\bCLOSE-CHANGE-ACCOUNT\b", re.IGNORECASE),
			re.compile(r"\bHOSP-POS-TIP-NO-CASH-MODE\b", re.IGNORECASE),
			re.compile(r"please\s+set\s+account\s+for\s+change\s+amount", re.IGNORECASE),
			re.compile(r"account\s+for\s+change\s+amount\b.*?\b(?:required|missing|mandatory|not\s+found|disabled|does\s+not\s+belong|company|invalid)", re.IGNORECASE | re.DOTALL),
		),
		"Cash change account configuration is incomplete or invalid for this till. Configure a valid company Account for Change Amount on the POS Profile (and matching Cash Mode of Payment if required) and retry.",
		"Shift consolidation is blocked by a till change-account configuration error. Ask a manager to review the till setup and retry.",
	),
	(
		"CLOSE-MOP-ACCOUNT",
		(
			re.compile(r"\bCLOSE-MOP-ACCOUNT\b", re.IGNORECASE),
			re.compile(r"please\s+set\s+default\s+(?:cash\s+or\s+bank\s+)?account\s+in\s+mode\s+of\s+payment", re.IGNORECASE),
			re.compile(r"default\s+account\s+not\s+found\s+for\s+mode\s+of\s+payment", re.IGNORECASE),
			re.compile(r"mode\s+of\s+payment\b.*?\b(?:default\s+account|no\s+(?:default\s+)?account|missing\s+account)", re.IGNORECASE | re.DOTALL),
		),
		"A payment mode used in this shift is missing its company default account. Configure the company Mode of Payment Account and retry.",
		"Shift consolidation is blocked by a payment-mode account configuration error. Ask a manager to review the payment setup and retry.",
	),
	(
		"CLOSE-INSUFFICIENT-STOCK",
		(
			re.compile(r"\bCLOSE-INSUFFICIENT-STOCK\b", re.IGNORECASE),
			re.compile(r"\bNegativeStockError\b", re.IGNORECASE),
			re.compile(r"(?:insufficient|not\s+enough|negative)\s+stock", re.IGNORECASE),
			re.compile(r"stock\s+(?:qty\s+)?cannot\s+be\s+negative", re.IGNORECASE),
			re.compile(r"valuation\s+rate\b.*?\b(?:missing|required|mandatory|not\s+found|cannot\s+be\s+zero|is\s+missing|needed)", re.IGNORECASE | re.DOTALL),
			re.compile(r"(?:missing|no|mention|set|enter)\s+valuation\s+rate", re.IGNORECASE),
			_STOCK_SHORTAGE,
		),
		"A stock availability or item valuation error blocked consolidation. Ask a manager or inventory controller to verify stock levels and item valuation rates, then retry.",
		"Shift consolidation is blocked by an inventory or valuation error. Ask a manager to review the details and retry.",
	),
	(
		"CLOSE-PERIOD-LOCKED",
		(
			re.compile(r"\bCLOSE-PERIOD-LOCKED\b", re.IGNORECASE),
			re.compile(r"\bClosedAccountingPeriod\b", re.IGNORECASE),
			re.compile(r"\baccounting\s+period\b", re.IGNORECASE),
			re.compile(r"not\s+authorized\s+to\s+add\s+or\s+update\s+entries\s+before", re.IGNORECASE),
			re.compile(r"accounts?\s+(?:are|is)\s+frozen", re.IGNORECASE),
			re.compile(r"\bperiod\s+closing\s+voucher\b", re.IGNORECASE),
			re.compile(r"\bPERIOD_LOCKED\b", re.IGNORECASE),
		),
		"An accounting period covering this shift is closed or frozen for Sales Invoice posting. Ask finance or a manager to reopen the period or grant the exempted role, then retry.",
		"Shift consolidation is blocked because an accounting period is closed or frozen. Ask a manager to review the details and retry.",
	),
	(
		"CLOSE-CREDIT-LIMIT",
		(
			re.compile(r"\bCLOSE-CREDIT-LIMIT\b", re.IGNORECASE),
			re.compile(r"\bcredit\s+limit\b", re.IGNORECASE),
			re.compile(r"\boverdue\s+(?:limit|billing|threshold)\b", re.IGNORECASE),
			re.compile(r"\bon\s+credit\s+hold\b", re.IGNORECASE),
			re.compile(r"\bcredit_controller\b", re.IGNORECASE),
		),
		"Customer credit limit or overdue billing threshold blocked consolidation of an on-account invoice. Ask a manager or credit controller to review the customer limit or approve bypass, then retry.",
		"Shift consolidation is blocked by a customer credit-limit or overdue control. Ask a manager to review the details and retry.",
	),
)


def _normalize_close_error_text(message: str | None) -> str:
	text = (message or "").strip()
	if not text:
		return ""
	if text.startswith("["):
		try:
			decoded = json.loads(text)
		except ValueError:
			pass
		else:
			if isinstance(decoded, list):
				parts: list[str] = []
				for item in decoded:
					if isinstance(item, str):
						stripped = item.strip()
						if stripped.startswith("{"):
							try:
								inner = json.loads(stripped)
							except ValueError:
								parts.append(item)
							else:
								parts.append(str(inner.get("message", item)) if isinstance(inner, dict) else item)
						else:
							parts.append(item)
					elif isinstance(item, dict):
						parts.append(str(item.get("message", "")))
					else:
						parts.append(str(item))
				text = "\n".join(p for p in parts if p)
	strip_html = getattr(getattr(frappe, "utils", None), "strip_html", None)
	if callable(strip_html):
		text = strip_html(text)
	if "<" in text and ">" in text:
		text = re.sub(r"<[^>]+>", "", text)
	return str(text).strip()


def _classify_consolidation_error(raw_message: str | None, *, blind: bool) -> str | None:
	"""Translate known consolidation exceptions into deterministic white-label [POS-CLOSE-*] codes.

	Returns None for unrecognized errors so callers preserve their existing fallback path.
	Never echoes raw tracebacks, monetary figures, customer names, or vendor branding. A stock
	shortage names its item, store and quantity unless the close is blind.
	"""
	text = _normalize_close_error_text(raw_message)
	if not text:
		return None
	for code_key, patterns, normal_msg, blind_msg in _CONSOLIDATION_ERROR_RULES:
		if any(pat.search(text) for pat in patterns):
			message = _(blind_msg if blind else normal_msg)
			if code_key == "CLOSE-INSUFFICIENT-STOCK" and not blind:
				message = " ".join([message, *("".join(found) for found in _STOCK_SHORTAGE.findall(text))])
			return coded_message(code_key, message)
	return None


def _log_consolidation_failure(closing, detail: str, exc: Exception) -> None:
	"""Preserve the full raw consolidation failure and traceback in server-side Error Log."""
	log_fn = getattr(frappe, "log_error", None)
	if not callable(log_fn):
		return
	closing_name = closing.get("name") if isinstance(closing, dict) else getattr(closing, "name", None)
	title = f"POS Close Consolidation Failure ({closing_name or 'unsaved'})"
	tb = ""
	get_tb = getattr(frappe, "get_traceback", None)
	if callable(get_tb):
		try:
			val = get_tb()
			if isinstance(val, str):
				tb = val.strip()
		except Exception:
			tb = ""
	seen: set[str] = set()
	parts: list[str] = []
	for part in (str(detail or "").strip(), str(exc or "").strip(), tb):
		if part and part not in seen:
			seen.add(part)
			parts.append(part)
	message = "\n\n".join(parts) or title
	try:
		log_fn(title=title, message=message)
	except TypeError:
		try:
			log_fn(message, title)
		except Exception:
			pass
	except Exception:
		pass


def _blind_safe_close_error(message: str | None, *, blind: bool) -> str | None:
	text = _normalize_close_error_text(message)
	if not text:
		return None
	classified = _classify_consolidation_error(text, blind=blind)
	if classified:
		return classified
	if not blind:
		return text[:500]
	return _("Consolidation failed. A manager can review the details.")


def _posting_failure_message(closing, exc: Exception, *, blind: bool, previous_error=None) -> str:
	frappe.clear_messages()
	stored_error = frappe.db.get_value(
		"POS Closing Entry", closing.name, "error_message", for_update=True,
	) if closing.name else None
	detail = stored_error if stored_error and stored_error != previous_error else str(exc)
	_log_consolidation_failure(closing, detail, exc)
	classified = _classify_consolidation_error(detail, blind=blind)
	if classified:
		return classified
	text = _blind_safe_close_error(detail, blind=blind)
	return coded_message("CLOSE-POSTING-FAILED", text or _("Posting failed."))


# Only these application-defined codes may be copied into a blind refusal.
_BLIND_VALIDATION_CODES = frozenset({
	"TIP-REQUIRED", "CLOSE-LATE-INVOICE", "CLOSE-ORPHAN-INVOICE", "CLOSE-UNREADABLE-INVOICE",
	"CLOSE-TIP-DECLARATION-REQUIRED", "CLOSE-TIP-DUPLICATE-SERVER", "CLOSE-TIP-NEGATIVE",
	"CLOSE-ALREADY-CLOSED", "CLOSE-VARIANCE-APPROVAL", "CLOSE-NEGATIVE-AMOUNT",
	"CLOSE-CHANGE-NO-TILL-MODE", "CLOSE-MOVEMENT-NO-TILL-MODE", "CLOSE-OVER-SHORT-ACCOUNT",
	"CLOSE-OVER-SHORT-REASON", "CLOSE-PENDING-MOVEMENT", "CLOSE-OTHER-REASON", "CLOSE-INVALID-COUNT",
	"CLOSE-FOREIGN-RECEIVABLE", "CLOSE-CHANGE-ACCOUNT", "CLOSE-PERIOD-LOCKED", "CLOSE-MOP-ACCOUNT",
	"CLOSE-UNPAID-CONSOLIDATION", "CLOSE-INSUFFICIENT-STOCK", "CLOSE-CREDIT-LIMIT",
	"CASH-PRECISION", "REOPEN-LOCKED",
})


def _blind_validation_failure(exc):
	frappe.clear_messages()
	raw = str(exc)
	reported_code, delimiter, _detail = raw.partition("]")
	text = _("Closing validation failed. A manager can review the details.")
	for key in _BLIND_VALIDATION_CODES:
		if reported_code + delimiter == coded_message(key):
			return coded_message(key, text)
	classified = _classify_consolidation_error(raw, blind=True)
	if classified:
		return classified
	return coded_message("CLOSE-VALIDATION-FAILED", text)


def _existing_closing_payload(closing_name: str, profile, *, opening_status: str, user: str, blind: bool) -> dict[str, Any]:
	closing = frappe.get_doc("POS Closing Entry", closing_name)
	failed = closing.status == "Failed"
	blind = blind or not frappe.has_permission("POS Closing Entry", "read", doc=closing)
	return {
		"name": closing.name, "status": closing.status or "Submitted", "owner": closing.owner,
		"owner_name": _user_full_name(closing.owner), "creation": closing.creation, "modified": closing.modified,
		"error_message": _blind_safe_close_error(closing.error_message, blind=blind) if failed else None,
		"invoices_count": len(closing.get("pos_invoices") or []) + len(closing.get("sales_invoices") or []),
		"grand_total": None if blind else flt(closing.grand_total),
		"counted": None if blind else [{"mode_of_payment": r.mode_of_payment, "closing_amount": flt(r.closing_amount)}
			for r in closing.get("payment_reconciliation") or []],
		"can_retry": failed and _may_retry_till_close(user, profile, closing) and (
			(cint(closing.docstatus) == 1 and opening_status == "Open")
			or (cint(closing.docstatus) == 2 and frappe.has_permission("POS Closing Entry", "cancel", doc=closing.name))
		),
		"can_reopen": failed and cint(closing.docstatus) == 1,
	}


def _close_status_payload(opening_name: str, profile, *, closing_name: str | None = None) -> dict[str, Any]:
	opening_status = frappe.db.get_value("POS Opening Entry", opening_name, "status")
	blind = _is_blind_masked_for_user(profile)
	if closing_name is None:
		existing = _blocking_closing(opening_name)
	else:
		existing = frappe.db.get_value(
			"POS Closing Entry",
			{"name": closing_name, "pos_opening_entry": opening_name, "docstatus": ["in", [1, 2]]},
			["name", "docstatus"], as_dict=True,
		)
		if not existing:
			frappe.throw(_("Not permitted to access this till."), frappe.PermissionError)
	result = {"pos_opening_entry": opening_name, "opening_status": opening_status,
		"existing_closing": _existing_closing_payload(
			existing.name, profile, opening_status=opening_status, user=frappe.session.user, blind=blind
		) if existing else None}
	if existing and cint(existing.docstatus) == 1 and opening_status == "Closed":
		counted = result["existing_closing"]["counted"]
		if counted is not None:
			result["next_opening_defaults"] = [
				{"mode_of_payment": row["mode_of_payment"], "opening_amount": row["closing_amount"]}
				for row in counted if frappe.get_cached_value("Mode of Payment", row["mode_of_payment"], "type") == "Cash"
			]
	return result


def _require_opening_read(name):
	if not frappe.has_permission("POS Opening Entry", "read", doc=name):
		frappe.throw(_("Not permitted to access this till."), frappe.PermissionError)


def _require_recovery_operator(profile):
	_check_profile_access(profile)
	if not TILL_OPERATOR_ROLES.intersection(frappe.get_roles(frappe.session.user)):
		frappe.throw(_("Not permitted to operate this till."), frappe.PermissionError)


@frappe.whitelist(methods=["GET"])
def get_till_close_status(pos_opening_entry: str, pos_closing_entry: str | None = None) -> dict[str, Any]:
	opening = frappe.db.get_value("POS Opening Entry", pos_opening_entry, ["name", "docstatus", "pos_profile"], as_dict=True) if pos_opening_entry else None
	if not opening or cint(opening.docstatus) != 1:
		frappe.throw(_("Not permitted to access this till."), frappe.PermissionError)
	_require_opening_read(opening.name)
	profile = frappe.get_doc("POS Profile", opening.pos_profile)
	_check_profile_access(profile)
	return _close_status_payload(opening.name, profile, closing_name=pos_closing_entry)


@frappe.whitelist(methods=["POST"])
def retry_till_close(pos_opening_entry: str, pos_closing_entry: str | None = None) -> dict[str, Any]:
	return _retry_existing_closing(pos_opening_entry, closing_name=pos_closing_entry)


def _retry_existing_closing(pos_opening_entry, *, closing_name=None):
	from ury.ury_pos.business_date import publish_shift_close

	opening = _lock_opening_entry_for_close(pos_opening_entry, ["name", "pos_profile", "company", "user", "status", "docstatus"]) if pos_opening_entry else None
	if not opening or cint(opening.docstatus) != 1:
		frappe.throw(coded_message("CASH-SHIFT", _("Submitted shift not found.")))
	_require_opening_read(opening.name)
	profile = frappe.get_doc("POS Profile", opening.pos_profile)
	_require_recovery_operator(profile)
	requested_closing = closing_name
	if closing_name is None:
		active = _blocking_closing(opening.name, for_update=True)
		if not active:
			frappe.throw(coded_message("CLOSE-NOT-FOUND", _("No submitted closing found.")))
		closing_name = active.name
	elif not frappe.db.get_value(
		"POS Closing Entry", {"name": closing_name, "pos_opening_entry": opening.name}, "name", for_update=True,
	):
		frappe.throw(coded_message("CLOSE-NOT-FOUND", _("Closing not found on this till.")))
	closing = frappe.get_doc("POS Closing Entry", closing_name, for_update=True)
	if closing.pos_opening_entry != opening.name or cint(closing.docstatus) not in (1, 2):
		frappe.throw(coded_message("CLOSE-NOT-FOUND", _("Closing not found on this till.")))
	if closing.status == "Queued":
		frappe.throw(coded_message("CLOSE-QUEUED", _("Consolidation is already queued.")))
	if closing.status != "Failed" or (cint(closing.docstatus) == 1 and opening.status != "Open"):
		frappe.throw(coded_message("CLOSE-ALREADY-CLOSED", _("This closing cannot be retried.")))
	user = frappe.session.user
	if not _may_retry_till_close(user, profile, closing):
		frappe.throw(coded_message("AUTH-REQUIRED", _("Only {0} or a manager can retry this closing.").format(closing.owner)), frappe.PermissionError)
	if cint(closing.docstatus) == 2:
		closing.check_permission("cancel")
	if (closing.owner or "").casefold() != user.casefold():
		override_mod = _load_override_module()
		if override_mod is None:
			frappe.throw(coded_message("AUTH-REQUIRED", _("Retry audit service unavailable.")), frappe.PermissionError)
		override_mod._write_log(requester=user, approver=user, privilege="close_other_till", outcome="Approved",
			pos_profile=profile.name, company=profile.company, reference_doctype="POS Closing Entry", reference_name=closing.name,
			reason=_("Retry consolidation of {0}").format(closing.name), claim_json=override_mod._canonical_claim_json({
				"action": "retry_till_close", "pos_closing_entry": closing.name, "pos_opening_entry": opening.name,
				"closing_owner": closing.owner, "mode": "retry"}), isolated=True)
	can_read_closing = frappe.has_permission("POS Closing Entry", "read", doc=closing)
	mask_failure_details = not can_read_closing or _is_blind_masked_for_user(profile)
	closing.flags.ury_controlled_close = True
	closing.flags.ignore_permissions = True
	validation_failure = None
	try:
		if cint(closing.docstatus) == 2:
			closing.check_pce_is_cancellable()
		else:
			closing.validate_session_invoices_are_included()
	except frappe.PermissionError:
		raise
	except Exception as exc:
		if not mask_failure_details:
			raise
		validation_failure = _blind_validation_failure(exc)
	if validation_failure:
		frappe.throw(validation_failure)

	previous_error = closing.error_message
	posting_failure = None
	try:
		closing._run_consolidation_retry()
	except frappe.PermissionError:
		if can_read_closing:
			raise
		frappe.clear_messages()
		message = _("You do not have permission to complete this closing.")
		frappe.flags.error_message = message
		raise frappe.PermissionError(message) from None
	except Exception as exc:
		posting_failure = _posting_failure_message(closing, exc, blind=mask_failure_details, previous_error=previous_error)
	if posting_failure:
		frappe.throw(posting_failure)
	publish_shift_close(profile)
	return _close_status_payload(opening.name, profile, closing_name=requested_closing)


def _coerce_preflight_date(value: Any) -> date | None:
	if isinstance(value, datetime):
		return value.date()
	if isinstance(value, date):
		return value
	if not isinstance(value, str):
		return None
	text = value.strip()
	if not text:
		return None
	if re.match(r"^\d{4}-\d{2}-\d{2}(?:$|[T\s])", text):
		try:
			return date.fromisoformat(text[:10])
		except ValueError:
			return None
	getdate_fn = getattr(getattr(frappe, "utils", None), "getdate", None)
	if callable(getdate_fn):
		try:
			parsed = getdate_fn(text)
			if isinstance(parsed, datetime):
				return parsed.date()
			if isinstance(parsed, date):
				return parsed
			if isinstance(parsed, str) and len(parsed) >= 10:
				return date.fromisoformat(parsed[:10])
		except Exception:
			return None
	return None


def _is_valid_company_account(account: str | None, company: str | None) -> bool:
	if not account or not isinstance(account, str) or not company:
		return False
	acct = frappe.db.get_value(
		"Account",
		account,
		["company", "is_group", "disabled"],
		as_dict=True,
	)
	return bool(
		acct
		and acct.get("company") == company
		and not cint(acct.get("is_group"))
		and not cint(acct.get("disabled"))
	)


def _preflight_issue(code_key: str, severity: str, message: str, remediation: str) -> dict[str, str]:
	return {
		"code": coded_message(code_key).strip("[]"),
		"severity": severity,
		"message": coded_message(code_key, message),
		"remediation": remediation,
	}


def _collect_shift_tender_modes(invoices: list[Any]) -> set[str]:
	modes: set[str] = set()
	remaining: list[Any] = []
	for inv in invoices:
		embedded = inv.get("payments") if isinstance(inv, dict) else getattr(inv, "payments", None)
		if isinstance(embedded, (list, tuple)):
			for row in embedded:
				mode = (row.get("mode_of_payment") or "").strip() if isinstance(row, dict) else (getattr(row, "mode_of_payment", None) or "").strip()
				if mode and flt(row.get("amount") if isinstance(row, dict) else getattr(row, "amount", 0)) != 0:
					modes.add(mode)
		elif inv.get("name"):
			remaining.append(inv)
	if not remaining:
		return modes

	try:
		from erpnext.accounts.doctype.pos_closing_entry.pos_closing_entry import (
			get_payment_rows_by_invoice,
		)
	except ImportError:
		get_payment_rows_by_invoice = None

	if callable(get_payment_rows_by_invoice):
		normalized = [
			frappe._dict(name=inv.get("name"), doctype="POS Invoice")
			for inv in remaining
		]
		rows_by_invoice = get_payment_rows_by_invoice(normalized) or {}
		for inv_rows in rows_by_invoice.values():
			for row in inv_rows or ():
				mode = (row.get("mode_of_payment") or "").strip()
				if mode and flt(row.get("amount")) != 0:
					modes.add(mode)
		return modes

	inv_names = [inv.get("name") for inv in remaining if inv.get("name")]
	if inv_names:
		pay_rows = frappe.get_all(
			"Sales Invoice Payment",
			filters={"parenttype": "POS Invoice", "parent": ["in", inv_names]},
			fields=["mode_of_payment", "amount"],
			limit_page_length=0,
		)
		for row in pay_rows or ():
			mode = (row.get("mode_of_payment") or "").strip()
			if mode and flt(row.get("amount")) != 0:
				modes.add(mode)
	return modes


def _preflight_period_lock_issue(company: str, invoices: list[Any], *, blind: bool) -> dict[str, str] | None:
	invoice_dates = sorted({
		parsed
		for inv in invoices
		if (parsed := _coerce_preflight_date(inv.get("posting_date"))) is not None
	})
	if not invoice_dates:
		return None

	user_roles = set(frappe.get_roles(frappe.session.user))
	locked_periods: list[str] = []
	locked_dates: set[str] = set()

	periods = frappe.get_all(
		"Accounting Period",
		filters={"company": company, "disabled": 0},
		fields=["name", "start_date", "end_date"],
		limit_page_length=0,
	)
	for period in periods or ():
		start_d = _coerce_preflight_date(period.get("start_date"))
		end_d = _coerce_preflight_date(period.get("end_date"))
		if not start_d or not end_d:
			continue
		overlapping = [d for d in invoice_dates if start_d <= d <= end_d]
		if not overlapping:
			continue
		closed_rows = period.get("closed_documents")
		period_doc = period
		if closed_rows is None and period.get("name"):
			try:
				period_doc = frappe.get_doc("Accounting Period", period.get("name"))
			except Exception:
				continue
			closed_rows = period_doc.get("closed_documents") or []
		exempted_role = (period_doc.get("exempted_role") or "").strip()
		if exempted_role and exempted_role in user_roles:
			continue
		if any(
			row.get("document_type") == "Sales Invoice" and cint(row.get("closed"))
			for row in (closed_rows or ())
		):
			if period.get("name"):
				locked_periods.append(str(period.get("name")))
			locked_dates.update(d.isoformat() for d in overlapping)

	frozen_upto = (
		_coerce_preflight_date(
			frappe.db.get_value("Company", company, "accounts_frozen_till_date")
		)
		if company
		else None
	)
	frozen_dates: list[str] = []
	if frozen_upto:
		raw_modifier = frappe.db.get_value("Company", company, "role_allowed_for_frozen_entries")
		modifier_role = raw_modifier.strip() if isinstance(raw_modifier, str) else ""
		if (
			frappe.session.user == "Administrator"
			or not modifier_role
			or modifier_role not in user_roles
		):
			frozen_dates = [d.isoformat() for d in invoice_dates if d <= frozen_upto]

	if not locked_periods and not frozen_dates:
		return None

	remediation = _(
		"Ask finance or a manager to reopen the closed accounting period (or grant the exempted role) before closing this shift."
	)
	if blind:
		return _preflight_issue(
			"CLOSE-PERIOD-LOCKED",
			"error",
			_(
				"An accounting period covering this shift is closed or frozen for Sales Invoice posting. "
				"Ask a manager to review the period status before closing."
			),
			remediation,
		)
	if locked_periods:
		periods_label = ", ".join(sorted(set(locked_periods))[:3])
		dates_label = ", ".join(sorted(locked_dates)[:3])
		return _preflight_issue(
			"CLOSE-PERIOD-LOCKED",
			"error",
			_(
				"Accounting Period {0} is closed for Sales Invoice posting on {1}. "
				"Reopen the period or grant the exempted role before closing."
			).format(periods_label, dates_label),
			remediation,
		)
	return _preflight_issue(
		"CLOSE-PERIOD-LOCKED",
		"error",
		_(
			"Accounts are frozen through {0}, covering shift invoice date(s) {1}. "
			"Unfreeze accounts or close with the authorized modifier role."
		).format(frozen_upto.isoformat(), ", ".join(frozen_dates[:3])),
		remediation,
	)


def _preflight_foreign_receivable_issue(profile, invoices: list[Any], *, blind: bool) -> dict[str, str] | None:
	if not invoices:
		return None
	buckets: dict[tuple[str, str, str, int, str], list[Any]] = {}
	for inv in invoices:
		inv_curr = (inv.get("currency") or profile.get("currency") or "").strip()
		if not inv_curr:
			continue
		customer = (inv.get("customer") or "").strip()
		posting_day = str(inv.get("posting_date") or "")[:10]
		is_return = cint(inv.get("is_return"))
		return_against = str(inv.get("return_against") or "").strip() if is_return else ""
		buckets.setdefault((customer, inv_curr, posting_day, is_return, return_against), []).append(inv)

	missing_currencies: set[str] = set()
	missing_customers: set[str] = set()
	for (customer, inv_curr, _posting_day, _is_return, _return_against), bucket in sorted(buckets.items()):
		result = resolve_consolidated_receivable_account(
			company=profile.company,
			invoice_currency=inv_curr,
			customer=customer or None,
			debit_to=None,
			source_invoices=bucket,
			_frappe=frappe,
		)
		if not result["ok"]:
			missing_currencies.add(inv_curr)
			if customer:
				missing_customers.add(customer)

	if not missing_currencies:
		return None

	remediation = _(
		"Configure a matching-currency Receivable Party Account on the Customer or Customer Group, "
		"or enable 'Allow Multi-Currency Invoices against Single Party Account' in Accounts Settings."
	)
	if blind:
		return _preflight_issue(
			"CLOSE-FOREIGN-RECEIVABLE",
			"error",
			_(
				"A foreign-currency receivable account configuration is required before this shift can consolidate. "
				"Ask a manager to review the accounting setup before closing."
			),
			remediation,
		)
	curr_label = ", ".join(sorted(missing_currencies))
	cust_list = sorted(missing_customers)
	cust_label = ", ".join(cust_list[:3]) + (f" (+{len(cust_list) - 3})" if len(cust_list) > 3 else "")
	return _preflight_issue(
		"CLOSE-FOREIGN-RECEIVABLE",
		"error",
		_(
			"Missing {0} Receivable account for consolidated invoice customer(s): {1}. "
			"Configure a {0} Receivable Party Account or enable single-party multi-currency invoices in Accounts Settings."
		).format(curr_label, cust_label or _("Customer")),
		remediation,
	)


def _preflight_change_account_issue(profile, invoices: list[Any], *, blind: bool) -> dict[str, str] | None:
	missing_account = False
	invalid_accounts: set[str] = set()
	profile_change_acct = (profile.get("account_for_change_amount") or "").strip()

	for inv in invoices:
		if cint(inv.get("is_return")):
			continue
		if flt(inv.get("change_amount")) <= 0:
			continue
		inv_change_acct = (inv.get("account_for_change_amount") or "").strip()
		if not inv_change_acct:
			missing_account = True
		elif not _is_valid_company_account(inv_change_acct, profile.company):
			invalid_accounts.add(inv_change_acct)
		if profile_change_acct and not _is_valid_company_account(profile_change_acct, profile.company):
			invalid_accounts.add(profile_change_acct)

	if not missing_account and not invalid_accounts:
		return None

	remediation = _(
		"Configure an active company Account for Change Amount on the POS Profile before closing."
	)
	if blind:
		return _preflight_issue(
			"CLOSE-CHANGE-ACCOUNT",
			"error",
			_(
				"Cash change account configuration is incomplete or invalid for this till. "
				"Ask a manager to verify Account for Change Amount before closing."
			),
			remediation,
		)
	if invalid_accounts:
		return _preflight_issue(
			"CLOSE-CHANGE-ACCOUNT",
			"error",
			_(
				"Change account {0} is missing, disabled, a group account, or does not belong to {1}. "
				"Update Account for Change Amount before closing."
			).format(", ".join(sorted(invalid_accounts)[:3]), profile.company),
			remediation,
		)
	return _preflight_issue(
		"CLOSE-CHANGE-ACCOUNT",
		"error",
		_(
			"Account for Change Amount is missing on invoices with cash change for {0}. "
			"Configure an active {1} change account before closing."
		).format(profile.name, profile.company),
		remediation,
	)


def _preflight_mop_account_issue(profile, opening, invoices: list[Any], *, blind: bool) -> dict[str, str] | None:
	used_modes = _collect_shift_tender_modes(invoices)
	for row in (opening.get("balance_details") or () if opening else ()):
		mode = (row.get("mode_of_payment") or "").strip()
		if mode and flt(row.get("opening_amount")) > 0:
			used_modes.add(mode)

	profile_modes = {
		(row.get("mode_of_payment") or "").strip()
		for row in (profile.get("payments") or ())
		if (row.get("mode_of_payment") or "").strip()
	}

	def _has_valid_mop_account(mode: str) -> bool:
		acct = frappe.db.get_value(
			"Mode of Payment Account",
			{"parent": mode, "company": profile.company},
			"default_account",
		)
		return _is_valid_company_account(acct, profile.company)

	broken_used = sorted(m for m in used_modes if not _has_valid_mop_account(m))
	broken_unused = sorted(m for m in (profile_modes - used_modes) if not _has_valid_mop_account(m))
	if not broken_used and not broken_unused:
		return None

	severity = "error" if broken_used else "warning"
	remediation = _(
		"Configure an active company default account on each Mode of Payment used by this till."
	)
	if blind:
		return _preflight_issue(
			"CLOSE-MOP-ACCOUNT",
			severity,
			_(
				"A payment mode on this till is missing a valid company default account. "
				"Ask a manager to review the payment mode configuration before closing."
			),
			remediation,
		)
	if broken_used:
		return _preflight_issue(
			"CLOSE-MOP-ACCOUNT",
			"error",
			_(
				"Mode of Payment {0} used in this shift is missing an active default account for {1}. "
				"Configure its company account before closing."
			).format(", ".join(broken_used[:3]), profile.company),
			remediation,
		)
	return _preflight_issue(
		"CLOSE-MOP-ACCOUNT",
		"warning",
		_(
			"Configured Mode of Payment {0} on {1} is missing an active default account for {2}."
		).format(", ".join(broken_unused[:3]), profile.name, profile.company),
		remediation,
	)


def _preflight_consolidation_issues(
	profile,
	opening,
	invoices: list[Any],
	*,
	blind: bool,
) -> list[dict[str, str]]:
	"""Run lightweight read-only consolidation readiness checks before cash count/submit.

	Returns deterministic, deduplicated issues in canonical order. In blind mode, strictly
	withholds all amounts, invoice counts, invoice IDs, customer names, and dates.
	"""
	invoice_type = frappe.db.get_single_value("POS Settings", "invoice_type")
	if isinstance(invoice_type, str) and invoice_type.strip() == "Sales Invoice":
		return []

	issues: list[dict[str, str]] = []
	for issue in (
		_preflight_period_lock_issue(profile.company, invoices, blind=blind),
		_preflight_foreign_receivable_issue(profile, invoices, blind=blind),
		_preflight_change_account_issue(profile, invoices, blind=blind),
		_preflight_mop_account_issue(profile, opening, invoices, blind=blind),
	):
		if issue is not None:
			issues.append(issue)
	return issues


@frappe.whitelist(methods=["GET"])
def get_till_close_preview(pos_profile: str, pos_opening_entry: str | None = None) -> dict[str, Any]:
	"""Return shift close metadata & rows; strictly strips expected cash & sales totals in blind mode."""
	profile = frappe.get_doc("POS Profile", pos_profile)
	_check_profile_access(profile)
	opening = _resolve_open_shift(profile, pos_opening_entry=pos_opening_entry, required=True)
	_require_opening_read(opening.name)
	currency = profile.get("currency") or frappe.db.get_value("Company", profile.company, "default_currency")
	blind = _is_blind_masked_for_user(profile)
	precision = currency_precision(currency)

	opening_doc = frappe.get_doc("POS Opening Entry", opening.name)
	opening_by_mode = {}
	for row in opening_doc.get("balance_details") or []:
		opening_by_mode[row.mode_of_payment] = flt(opening_by_mode.get(row.mode_of_payment, 0) + flt(row.opening_amount), precision)

	expected_cash = _compute_expected_drawer_cash(profile, opening)
	open_checks = [] if blind else _open_checks(profile)
	open_count = frappe.db.count("POS Invoice", {"pos_profile": profile.name, "docstatus": 0}) if blind else len(open_checks)
	state = _carry_shift_state(opening)
	is_other = (opening.user or "").casefold() != (frappe.session.user or "").casefold()
	movement_filters = {"custom_pos_opening_entry": opening.name, "docstatus": 0}
	pending_count = frappe.db.count("Journal Entry", movement_filters)
	pending_movements = [] if blind else frappe.get_all(
		"Journal Entry", filters=movement_filters,
		fields=["name", "custom_cash_movement_type", "total_debit", "custom_cash_movement_reason"],
		limit_page_length=50,
	)
	no_sale_count = frappe.db.count(
		"POS Drawer Event", {"pos_opening_entry": opening.name, "event_type": "No Sale"}
	)

	till_curr = _till_currency(profile, profile.company)
	payment_rows = []
	modes = [p.mode_of_payment for p in profile.get("payments") or []]
	if blind:
		# Keep profile order, then append tenders held at opening in their original order.
		modes = list(dict.fromkeys([*modes, *opening_by_mode]))
	for mode in modes:
		is_cash = frappe.get_cached_value("Mode of Payment", mode, "type") == "Cash"
		is_fx = bool(is_cash and _is_fx_mode(mode, till_curr))
		payment_rows.append(
			{
				"mode_of_payment": mode,
				"is_cash": is_cash,
				"is_fx": is_fx,
				"opening_amount": opening_by_mode.get(mode, 0),
				"expected_amount": None if blind else (expected_cash if is_cash and not is_fx else opening_by_mode.get(mode, 0)),
			}
		)

	invs = frappe.get_all(
		"POS Invoice",
		filters={"pos_profile": profile.name, "docstatus": 1, "consolidated_invoice": ["is", "not set"]},
		fields=[
			"name",
			"customer",
			"currency",
			"debit_to",
			"party_account_currency",
			"posting_date",
			"posting_time",
			"grand_total",
			"change_amount",
			"account_for_change_amount",
			"is_return",
			"return_against",
		],
		limit_page_length=0,
	)
	grand_total = None if blind else flt(sum(flt(i.grand_total) for i in invs), precision)
	consolidation_issues = _preflight_consolidation_issues(
		profile,
		opening_doc,
		invs,
		blind=blind,
	)

	existing = _blocking_closing(opening.name)
	return {
		"existing_closing": _existing_closing_payload(
			existing.name, profile, opening_status=opening.status, user=frappe.session.user, blind=blind
		) if existing else None,
		"pos_profile": profile.name,
		"pos_opening_entry": opening.name,
		"opening_user": opening.user,
		"opening_user_name": _user_full_name(opening.user),
		"is_other_till": is_other,
		"close_other": {
			"is_other": is_other,
			"solo": bool(is_other and _may_perform_till_privilege(frappe.session.user, profile, "close_other_till")),
			"reason_required": is_other,
		},
		"business_date_state": state,
		"needs_carry_approval": bool(open_count) and (is_other or state not in {"closed", "expired"}),
		"open_checks_amount": None if blind else _carry_amount(open_checks),
		"carry_privilege": _resolve_privilege_code(_load_override_module(), "carry_open_checks", "close_other_till"),
		"currency": currency,
		"blind_close": blind,
		"require_tip_declaration": cint(profile.get("custom_require_tip_declaration")),
		"over_short_tolerance": flt(profile.get("custom_over_short_tolerance"), precision),
		"grand_total": grand_total,
		"no_sale_count": cint(no_sale_count),
		"open_checks_count": open_count,
		"open_checks": open_checks,
		"pending_movements_count": pending_count,
		"pending_movements": pending_movements,
		"payment_rows": payment_rows,
		"consolidation_issues": consolidation_issues,
	}


def _parse_tip_declarations(raw_rows: Any) -> list[dict[str, Any]]:
	if not raw_rows:
		return []
	if isinstance(raw_rows, str):
		try:
			raw_rows = frappe.parse_json(raw_rows)
		except (ValueError, TypeError):
			return []
	if not isinstance(raw_rows, (list, tuple)):
		return []
	out: list[dict[str, Any]] = []
	for item in raw_rows:
		if not isinstance(item, dict):
			continue
		row: dict[str, Any] = {
			"user": (item.get("user") or "").strip(),
			"currency": item.get("currency") or "",
			"charged_tips_collected": item.get("charged_tips_collected", 0),
			"tips_paid_from_till": item.get("tips_paid_from_till", 0),
			"net_tips_payable": item.get("net_tips_payable", 0),
			"declared_cash_tips": item.get("declared_cash_tips"),
			"remarks": item.get("remarks") or "",
		}
		if item.get("employee"):
			row["employee"] = item["employee"]
		out.append(row)
	return out


def _carry_shift_state(opening):
	from ury.ury_pos.outlet_context import shift_state

	pinned = frappe.db.get_value("POS Opening Entry", opening.name, "custom_business_date") if (
		frappe.get_meta("POS Opening Entry").has_field("custom_business_date")
	) else None
	return shift_state(opening.pos_profile, opening={**opening, "custom_business_date": pinned})["business_date_state"]


def _open_checks(profile):
	fields = ["name", "customer", "restaurant_table", "grand_total"]
	if frappe.get_meta("POS Invoice").has_field("custom_business_date"):
		fields.append("custom_business_date")
	return frappe.get_all("POS Invoice", filters={"pos_profile": profile.name, "docstatus": 0},
		fields=fields, limit_page_length=0, order_by="name")


def _carry_amount(checks):
	total = sum(Decimal(str(row.grand_total or 0)) for row in checks)
	return int(total) if total == int(total) else float(total)


def _stamp_carry(closing, checks):
	meta = frappe.get_meta("POS Closing Entry")
	if meta.has_field("custom_carried_open_checks"):
		closing.custom_carried_open_checks = len(checks)
	if meta.has_field("custom_carried_open_checks_amount"):
		closing.custom_carried_open_checks_amount = _carry_amount(checks)
	if meta.has_field("custom_carried_checks"):
		for row in checks:
			closing.append("custom_carried_checks", {"pos_invoice": row.name, "grand_total": row.grand_total,
				"restaurant_table": row.restaurant_table, "business_date": row.get("custom_business_date")})


@frappe.whitelist(methods=["POST"])
def close_till_with_controls(
	pos_profile: str,
	pos_opening_entry: str,
	counted_payments: Any,
	over_short_reason: str | None = None,
	over_short_approval_token: str | None = None,
	close_other_approval_token: str | None = None,
	close_other_reason: str | None = None,
	period_end_date: str | None = None,
	tip_declarations: Any = None,
	carry_open_checks=0,
	carry_approval_token: str | None = None,
	carry_reason: str | None = None,
) -> dict[str, Any]:
	"""Close an open till through native POS Closing Entry with Over/Short tolerance PIN,
	blind-close protection, close-another-till PIN, and FOR UPDATE lock against double-close."""
	profile = frappe.get_doc("POS Profile", pos_profile)
	_check_profile_access(profile)
	currency = profile.get("currency") or frappe.db.get_value("Company", profile.company, "default_currency")
	parsed_counts = _parse_counted_payments(counted_payments, currency)

	# Lock opening entry before checking status so two concurrent closes never both proceed
	opening = _lock_opening_entry_for_close(
		pos_opening_entry,
		["name", "pos_profile", "company", "user", "status", "docstatus", "period_start_date"],
	)
	if not opening or opening.pos_profile != profile.name or opening.company != profile.company:
		frappe.throw(coded_message("CASH-SHIFT", _("POS shift not found on {0}.").format(profile.name)))
	if cint(opening.docstatus) != 1 or opening.status != "Open":
		frappe.throw(coded_message("CLOSE-ALREADY-CLOSED", _("This shift ({0}) is already closed.").format(opening.name)))
	_refuse_if_existing_closing(opening.name)

	_refuse_if_pending_movements(opening.name)

	# Fail fast when closing another person's till without permission or PIN token,
	# but DEFER override.consume(close_other_approval_token) until after variance checks
	# succeed so blind-close variance refusals never prematurely burn close_other_approval_token.
	is_other_till = (opening.user or "").casefold() != (frappe.session.user or "").casefold()
	solo_close_other = is_other_till and not close_other_approval_token
	clean_other_reason = (close_other_reason or "").strip()
	override_mod = _load_override_module() if solo_close_other else None
	if solo_close_other and (
		override_mod is None or not _may_perform_till_privilege(frappe.session.user, profile, "close_other_till")
	):
		frappe.throw(
			coded_message("AUTH-REQUIRED", _("A manager must approve this action with their PIN.")),
			frappe.PermissionError,
		)
	if is_other_till and not clean_other_reason:
		frappe.throw(coded_message("CLOSE-OTHER-REASON", _("Enter a reason for closing this shift.")))

	closing = _new_counted_closing(profile, opening, parsed_counts, period_end_date)
	closing.flags.ury_controlled_close = True
	checks = _open_checks(profile)
	needs_carry_approval = False
	if checks:
		if not cint(carry_open_checks):
			frappe.throw(_("POS-TILL-OPEN-CHECKS: Select carry open checks to close a till with draft checks."))
		needs_carry_approval = is_other_till or _carry_shift_state(opening) not in {"closed", "expired"}
		if needs_carry_approval and not carry_approval_token:
			frappe.throw(coded_message("AUTH-REQUIRED", _("A manager must approve this action with their PIN.")),
				frappe.PermissionError)
		_stamp_carry(closing, checks)
		if not needs_carry_approval:
			closing.flags.pos_carry_open_checks = True
	for tip_row in _parse_tip_declarations(tip_declarations):
		closing.append("custom_tip_declarations", tip_row)
	closing.flags.ignore_permissions = True
	validation_failure = None
	deadlocked = False
	try:
		closing.insert(ignore_permissions=True)
	except frappe.PermissionError:
		raise
	except Exception as exc:
		if _is_concurrent_row_change_error(exc):
			deadlocked = True
		elif _is_blind_masked_for_user(profile):
			validation_failure = _blind_validation_failure(exc)
		else:
			raise
	if deadlocked:
		_raise_already_closed_on_deadlock(opening.name)
	if validation_failure:
		frappe.throw(validation_failure)

	# Evaluate server-computed cash variances against till tolerance BEFORE consuming any token
	exceeding, tolerance, _precision = _cash_variances_above_tolerance(closing, profile)
	clean_os_reason = (over_short_reason or "").strip()
	max_abs_diff = 0.0
	if exceeding:
		max_abs_diff = max(abs(diff) for _m, diff in exceeding)
		if over_short_approval_token:
			if not clean_os_reason:
				frappe.throw(
					coded_message("CLOSE-OVER-SHORT-REASON", _("Enter an Over/Short reason when variance exceeds tolerance."))
				)
		elif not _can_perform_over_short_solo(frappe.session.user, profile, opening.user, max_abs_diff):
			_blind_safe_variance_refusal(profile, tolerance)

	# All pre-checks passed: now consume approval tokens atomically right before submit.
	over_short_approval = None
	if exceeding and over_short_approval_token:
		os_claim = {
			"action": "over_short_close",
			"pos_profile": profile.name,
			"pos_opening_entry": opening.name,
			"counted_payments": parsed_counts,
			"reason": clean_os_reason,
		}
		if period_end_date:
			os_claim["period_end_date"] = period_end_date
		over_short_approval = _require_till_privilege(
			profile,
			"over_short_close",
			opening.name,
			os_claim,
			token=over_short_approval_token,
			amount=_company_over_short_amount(closing, profile, exceeding),
			approval_variances=_signed_cash_variances(closing, profile),
			require_second_person=True,
			excluded_approvers={frappe.session.user, opening.user},
		)

	close_other_approval = None
	if is_other_till and close_other_approval_token:
		other_claim = {
			"action": "close_other_till",
			"pos_profile": profile.name,
			"pos_opening_entry": opening.name,
			"opening_user": opening.user,
			"reason": clean_other_reason,
		}
		close_other_approval = _require_till_privilege(
			profile,
			"close_other_till",
			opening.name,
			other_claim,
			token=close_other_approval_token,
			allow_cashier_default=False,
		)

	if needs_carry_approval:
		carry_claim = {
			"action": "carry_open_checks", "pos_profile": profile.name, "pos_opening_entry": opening.name,
			"carried_open_checks": len(checks),
			"carried_open_checks_amount": _carry_amount(checks),
		}
		clean_carry_reason = (carry_reason or "").strip()
		if clean_carry_reason:
			carry_claim["reason"] = clean_carry_reason
		_require_till_privilege(profile, "carry_open_checks", opening.name, carry_claim,
			token=carry_approval_token, fallback_privilege="close_other_till", require_second_person=True,
			excluded_approvers={opening.user})
		closing.flags.pos_carry_open_checks = True

	if solo_close_other:
		closing.custom_close_approver = frappe.session.user
		override_mod._write_log(
			requester=frappe.session.user, approver=frappe.session.user,
			privilege="close_other_till", outcome="Approved", pos_profile=profile.name,
			company=profile.company, reference_doctype="POS Opening Entry", reference_name=opening.name,
			reason=clean_other_reason, isolated=False,
			claim_json=override_mod._canonical_claim_json({
				"opening_entry": opening.name, "pos_profile": profile.name,
				"shift_holder": opening.user, "reason": clean_other_reason, "mode": "solo",
			}),
		)
	if clean_os_reason:
		closing.custom_over_short_reason = clean_os_reason
	if over_short_approval:
		closing.flags.over_short_approval = {
			"approver": over_short_approval.approver,
			"token_consumed": True,
		}
	if close_other_approval:
		closing.flags.close_other_approval = {
			"approver": close_other_approval.approver,
			"token_consumed": True,
		}

	closing.flags.ignore_permissions = True
	prev_ignore = bool(getattr(frappe.flags, "ignore_permissions", False))
	posting_failure = None
	deadlocked = False
	try:
		frappe.flags.ignore_permissions = True
		closing.submit()
	except frappe.PermissionError:
		raise
	except Exception as exc:
		if _is_concurrent_row_change_error(exc):
			deadlocked = True
		elif getattr(closing.flags, "pos_posting_started", False):
			posting_failure = _posting_failure_message(closing, exc, blind=_is_blind_masked_for_user(profile))
		elif _is_blind_masked_for_user(profile):
			posting_failure = _blind_validation_failure(exc)
		else:
			raise
	finally:
		frappe.flags.ignore_permissions = prev_ignore
	if deadlocked:
		_raise_already_closed_on_deadlock(opening.name)
	if posting_failure:
		frappe.throw(posting_failure)
	closing.reload()
	from ury.ury_pos.business_date import publish_shift_close

	publish_shift_close(profile)
	return {
		"next_opening_defaults": [
			{"mode_of_payment": row["mode_of_payment"], "opening_amount": row["closing_amount"]}
			for row in parsed_counts if frappe.get_cached_value("Mode of Payment", row["mode_of_payment"], "type") == "Cash"
		],
		"name": closing.name,
		"pos_opening_entry": opening.name,
		"docstatus": cint(closing.docstatus),
		"user": closing.user,
		"over_short_approver": closing.get("custom_over_short_approver"),
		"over_short_reason": closing.get("custom_over_short_reason"),
		"close_approver": closing.get("custom_close_approver"),
		"no_sale_count": cint(closing.get("custom_no_sale_count")),
	}


@frappe.whitelist(methods=["POST"])
def reopen_till(
	pos_closing_entry: str,
	reason: str,
	approval_token: str | None = None,
) -> dict[str, Any]:
	"""Reopen a closed till by cancelling its POS Closing Entry natively (unconsolidating once
	and restoring POS Opening Entry to Open), guarded by `reopen_till` Manager PIN + locks."""
	clean_reason = (reason or "").strip()
	if not clean_reason:
		frappe.throw(coded_message("REOPEN-REASON", _("Enter a reason before reopening a closed till.")))

	opening_name = frappe.db.get_value("POS Closing Entry", pos_closing_entry, "pos_opening_entry")
	if not opening_name:
		frappe.throw(coded_message("REOPEN-NOT-FOUND", _("POS Closing Entry not found.")))
	# Lock the POS Opening Entry row and verify no conflicting open shift exists
	opening_meta = frappe.db.get_value(
		"POS Opening Entry",
		opening_name,
		["name", "status", "docstatus", "user", "pos_profile"],
		as_dict=True,
		for_update=True,
	)
	if not opening_meta:
		frappe.throw(coded_message("CASH-SHIFT", _("Linked POS Opening Entry not found.")))

	closing_meta = frappe.db.get_value(
		"POS Closing Entry",
		pos_closing_entry,
		["name", "pos_profile", "pos_opening_entry", "company", "user", "docstatus", "status"],
		as_dict=True,
		for_update=True,
	)
	if not closing_meta or closing_meta.pos_opening_entry != opening_name:
		frappe.throw(coded_message("REOPEN-NOT-FOUND", _("POS Closing Entry not found.")))
	if cint(closing_meta.docstatus) != 1:
		frappe.throw(coded_message("REOPEN-NOT-CLOSED", _("Only a submitted POS Closing Entry can be reopened.")))
	if (closing_meta.status or "").strip() == "Queued":
		frappe.throw(
			coded_message("REOPEN-IN-PROGRESS", _("Consolidation is still running for this closing. Try again shortly."))
		)

	profile = frappe.get_doc("POS Profile", closing_meta.pos_profile)
	_check_profile_access(profile)

	other_open = frappe.get_all(
		"POS Opening Entry",
		filters={"pos_profile": profile.name, "user": opening_meta.user, "docstatus": 1, "status": "Open"},
		pluck="name",
		limit_page_length=2,
	)
	if any(name != opening_meta.name for name in other_open):
		frappe.throw(
			coded_message(
				"REOPEN-CONFLICT",
				_("Another shift is already open for this cashier on {0}. Close it before reopening {1}.").format(
					profile.name, closing_meta.name
				),
			)
		)

	# Refuse reopening if any consolidated Sales Invoice has already been fiscalised (EFRIS).
	# Guard column existence so non-Uganda sites without uganda_compliance don't hit Unknown column 1054.
	has_col = getattr(frappe.db, "has_column", None)
	efris_cols = [
		col
		for col in ("custom_efris_fdn", "custom_efris_irn")
		if (has_col("Sales Invoice", col) if callable(has_col) else True)
	]
	if efris_cols:
		consolidated_sis = frappe.get_all(
			"Sales Invoice",
			filters={"pos_closing_entry": closing_meta.name, "docstatus": 1},
			fields=["name", *efris_cols],
			limit_page_length=50,
		)
		for si in consolidated_sis:
			if any(si.get(col) for col in efris_cols):
				frappe.throw(
					coded_message(
						"REOPEN-LOCKED",
						_("Consolidated invoice {0} is already fiscalised and cannot be reopened.").format(si.name),
					)
				)

	claim = {
		"action": "reopen_till",
		"pos_profile": profile.name,
		"pos_closing_entry": closing_meta.name,
		"pos_opening_entry": opening_meta.name,
		"reason": clean_reason,
	}
	approval = _require_till_privilege(
		profile,
		"reopen_till",
		closing_meta.name,
		claim,
		reference_doctype="POS Closing Entry",
		token=approval_token,
		allow_cashier_default=False,
	)
	approver = approval.approver if approval else None

	closing_doc = frappe.get_doc("POS Closing Entry", closing_meta.name, for_update=True)
	closing_doc.flags.ury_controlled_close = True
	closing_doc.flags.reopen_till_approval = {
		"approver": approver or frappe.session.user,
		"token_consumed": bool(approval),
	}
	closing_doc.flags.ignore_permissions = True
	orig_user = frappe.session.user
	set_user_fn = getattr(frappe, "set_user", None)
	try:
		if callable(set_user_fn):
			set_user_fn("Administrator")
		if frappe.session.user != "Administrator":
			frappe.session.user = "Administrator"
		closing_doc.cancel()
	finally:
		if callable(set_user_fn):
			set_user_fn(orig_user)
		if frappe.session.user != orig_user:
			frappe.session.user = orig_user

	ev = _insert_drawer_event(
		event_type="Till Reopen",
		profile=profile,
		opening_entry=opening_meta.name,
		closing_entry=closing_meta.name,
		approver=approver,
		reason=clean_reason,
	)
	return {
		"event_name": ev.name,
		"pos_closing_entry": closing_meta.name,
		"pos_opening_entry": opening_meta.name,
		"status": "Open",
		"approver": approver,
		"approver_name": _user_full_name(approver),
		"reason": clean_reason,
	}


@frappe.whitelist(methods=["POST"])
def force_close_till(
	pos_profile: str,
	pos_opening_entry: str,
	counted_payments: Any,
	reason: str,
	discard_pending_movements: Any = False,
	approval_token: str | None = None,
	over_short_reason: str | None = None,
	over_short_approval_token: str | None = None,
	period_end_date: str | None = None,
	tip_declarations: Any = None,
) -> dict[str, Any]:
	"""Manager-PIN Force Close: snapshots open draft checks, optionally discards pending draft
	cash movements when explicitly confirmed, and submits native POS Closing Entry so every
	submitted sale is consolidated once and nothing is lost."""
	clean_reason = (reason or "").strip()
	if not clean_reason:
		frappe.throw(coded_message("FORCE-CLOSE-REASON", _("Enter a reason before force-closing a till.")))

	profile = frappe.get_doc("POS Profile", pos_profile)
	_check_profile_access(profile)
	currency = profile.get("currency") or frappe.db.get_value("Company", profile.company, "default_currency")
	parsed_counts = _parse_counted_payments(counted_payments, currency)
	discard_pending = bool(cint(discard_pending_movements)) if not isinstance(discard_pending_movements, bool) else discard_pending_movements

	opening = _lock_opening_entry_for_close(
		pos_opening_entry,
		["name", "pos_profile", "company", "user", "status", "docstatus", "period_start_date"],
	)
	if not opening or opening.pos_profile != profile.name or opening.company != profile.company:
		frappe.throw(coded_message("CASH-SHIFT", _("POS shift not found on {0}.").format(profile.name)))
	if cint(opening.docstatus) != 1 or opening.status != "Open":
		frappe.throw(coded_message("CLOSE-ALREADY-CLOSED", _("This shift ({0}) is already closed.").format(opening.name)))
	_refuse_if_existing_closing(opening.name)

	# Fail fast when neither force-close token nor solo privilege exists,
	# but defer consuming approval_token until variance/over_short_close gates succeed.
	if not approval_token and not _may_perform_till_privilege(
		frappe.session.user,
		profile,
		"reopen_till",
		fallback_privilege="close_other_till",
		allow_cashier_default=False,
	):
		frappe.throw(
			coded_message("AUTH-REQUIRED", _("A manager must approve this action with their PIN.")),
			frappe.PermissionError,
		)

	closing = _new_counted_closing(profile, opening, parsed_counts, period_end_date)
	closing.flags.ury_controlled_close = True
	checks = _open_checks(profile)
	_stamp_carry(closing, checks)
	if checks:
		closing.flags.pos_carry_open_checks = True
	closing.custom_force_closed = 1
	closing.custom_force_close_reason = clean_reason
	for tip_row in _parse_tip_declarations(tip_declarations):
		closing.append("custom_tip_declarations", tip_row)
	closing.flags.ignore_permissions = True
	closing.flags.pos_force_close = True
	deadlocked = False
	try:
		closing.insert(ignore_permissions=True)
	except Exception as exc:
		if _is_concurrent_row_change_error(exc):
			deadlocked = True
		else:
			raise
	if deadlocked:
		_raise_already_closed_on_deadlock(opening.name)

	# Enforce over_short_close privilege & max_amount when variance exceeds tolerance —
	# NEVER stamp closing.flags.over_short_approval unchecked from a reopen_till force-close PIN.
	exceeding, tolerance, _prec = _cash_variances_above_tolerance(closing, profile)
	os_app = None
	effective_os_reason = ""
	if exceeding:
		max_abs_diff = max(abs(d) for _m, d in exceeding)
		effective_os_reason = (over_short_reason or "").strip() or clean_reason
		if not over_short_approval_token and not _can_perform_over_short_solo(
			frappe.session.user, profile, opening.user, max_abs_diff
		):
			_blind_safe_variance_refusal(profile, tolerance)

	# All pre-checks passed: now consume over_short and force_close approval tokens.
	if exceeding and over_short_approval_token:
		os_claim = {
			"action": "over_short_close",
			"pos_profile": profile.name,
			"pos_opening_entry": opening.name,
			"counted_payments": parsed_counts,
			"reason": effective_os_reason,
		}
		if period_end_date:
			os_claim["period_end_date"] = period_end_date
		os_app = _require_till_privilege(
			profile,
			"over_short_close",
			opening.name,
			os_claim,
			token=over_short_approval_token,
			amount=_company_over_short_amount(closing, profile, exceeding),
			approval_variances=_signed_cash_variances(closing, profile),
			require_second_person=True,
			excluded_approvers={frappe.session.user, opening.user},
		)

	claim = {
		"action": "force_close",
		"pos_profile": profile.name,
		"pos_opening_entry": opening.name,
		"reason": clean_reason,
		"discard_pending_movements": discard_pending,
	}
	approval = _require_till_privilege(
		profile,
		"reopen_till",
		opening.name,
		claim,
		token=approval_token,
		fallback_privilege="close_other_till",
		allow_cashier_default=False,
	)
	approver = approval.approver if approval else None

	open_checks = [row.name for row in checks]
	discarded_names = []
	if discard_pending:
		pending_jes = frappe.get_all(
			"Journal Entry",
			filters={"custom_pos_opening_entry": opening.name, "docstatus": 0},
			pluck="name",
			limit_page_length=50,
		)
		for je_name in pending_jes:
			frappe.delete_doc("Journal Entry", je_name, ignore_permissions=True)
			discarded_names.append(je_name)

	closing.custom_close_approver = approver or frappe.session.user
	if effective_os_reason:
		closing.custom_over_short_reason = effective_os_reason
	if os_app:
		closing.flags.over_short_approval = {"approver": os_app.approver, "token_consumed": True}

	closing.flags.pos_force_close = True
	closing.flags.close_other_approval = {
		"approver": approver or frappe.session.user,
		"token_consumed": bool(approval),
	}
	closing.flags.ignore_permissions = True
	prev_ignore = bool(getattr(frappe.flags, "ignore_permissions", False))
	posting_failure = None
	deadlocked = False
	try:
		frappe.flags.ignore_permissions = True
		closing.submit()
	except frappe.PermissionError:
		raise
	except Exception as exc:
		if _is_concurrent_row_change_error(exc):
			deadlocked = True
		elif getattr(closing.flags, "pos_posting_started", False):
			posting_failure = _posting_failure_message(closing, exc, blind=_is_blind_masked_for_user(profile))
		elif _is_blind_masked_for_user(profile):
			posting_failure = _blind_validation_failure(exc)
		else:
			raise
	finally:
		frappe.flags.ignore_permissions = prev_ignore
	if deadlocked:
		_raise_already_closed_on_deadlock(opening.name)
	if posting_failure:
		frappe.throw(posting_failure)
	closing.reload()
	from ury.ury_pos.business_date import publish_shift_close

	publish_shift_close(profile)


	note_parts = []
	if discarded_names:
		note_parts.append(f"Discarded pending movements: {', '.join(discarded_names)}")
	ev = _insert_drawer_event(
		event_type="Force Close",
		profile=profile,
		opening_entry=opening.name,
		closing_entry=closing.name,
		approver=approver,
		reason=clean_reason,
		note="; ".join(note_parts),
		open_checks_snapshot=", ".join(open_checks),
	)
	return {
		"name": closing.name,
		"event_name": ev.name,
		"pos_opening_entry": opening.name,
		"docstatus": cint(closing.docstatus),
		"force_closed": True,
		"open_checks_snapshot": open_checks,
		"discarded_pending_movements": discarded_names,
		"approver": approver,
		"approver_name": _user_full_name(approver),
	}


def lock_open_shift_for_settlement(pos_profile: str):
	"""Acquire a FOR UPDATE lock on the active POS Opening Entry for ``pos_profile`` so
	concurrent bill settlement and till closing serialize cleanly without losing consolidation."""
	if not pos_profile:
		return None
	open_names = frappe.get_all(
		"POS Opening Entry",
		filters={"pos_profile": pos_profile, "docstatus": 1, "status": "Open"},
		pluck="name",
		order_by="period_start_date desc",
		limit_page_length=1,
	)
	if not open_names:
		return None
	return frappe.db.get_value(
		"POS Opening Entry",
		open_names[0],
		["name", "status", "period_start_date"],
		as_dict=True,
		for_update=True,
	)


def validate_offline_settlement_shift(
	pos_profile: str,
	offline_captured_at: Any = None,
	client_order_id: str | None = None,
) -> None:
	"""Refuse offline settlement replay if the shift it belongs to has already closed."""
	if not client_order_id and not offline_captured_at:
		return
	open_shift = lock_open_shift_for_settlement(pos_profile)
	if not open_shift or open_shift.get("status") != "Open":
		frappe.throw(
			coded_message(
				"OFFLINE-AFTER-CLOSE",
				_(
					"Cannot replay offline settlement: the shift on {0} has already closed. "
					"Reopen the till or review this offline check with a manager."
				).format(pos_profile),
			)
		)
	if not offline_captured_at:
		return
	captured_dt = get_datetime(offline_captured_at)
	closed_rows = frappe.get_all(
		"POS Closing Entry",
		filters={"pos_profile": pos_profile, "docstatus": 1},
		fields=["name", "period_end_date"],
		order_by="period_end_date desc",
		limit_page_length=5,
	)
	for closed in closed_rows:
		if closed.get("period_end_date") and get_datetime(closed.period_end_date) >= captured_dt:
			frappe.throw(
				coded_message(
					"OFFLINE-AFTER-CLOSE",
					_(
						"Offline check was captured before shift closing {0} ({1}). "
						"Reopen that till or settle under manager review."
					).format(closed.name, closed.period_end_date),
				)
			)


def over_halo_tenders_for_invoice(doc) -> list[dict[str, Any]]:
	"""Return sorted list of ``{mode_of_payment, amount, halo}`` for tenders exceeding Mode of Payment HALO.

	Sums multiple rows of the same ``mode_of_payment`` so splitting a single mistyped tender
	across duplicate rows cannot evade HALO.
	"""
	if doc.get("is_return"):
		return []
	currency = doc.get("currency")
	if not currency and doc.get("pos_profile"):
		currency = frappe.db.get_value("POS Profile", doc.pos_profile, "currency")
	precision = currency_precision(currency)

	totals_by_mode: dict[str, float] = {}
	for row in doc.get("payments") or []:
		mode = (row.get("mode_of_payment") or "").strip()
		if not mode:
			continue
		amt = flt(row.get("amount"))
		if amt <= 0:
			continue
		totals_by_mode[mode] = flt(totals_by_mode.get(mode, 0.0) + amt, precision)

	exceeded = []
	approval_currency = None
	for mode in sorted(totals_by_mode):
		total_amt = totals_by_mode[mode]
		halo = flt(frappe.db.get_value("Mode of Payment", mode, "custom_halo_max_amount"))
		if halo <= 0:
			continue
		if approval_currency is None:
			approval_currency = invoice_approval_currency(doc, frappe)
		approval_amount = company_approval_amount(doc, total_amt, frappe, currency_and_rate=approval_currency)
		if approval_amount > halo + 1e-9:
			exceeded.append({
				"mode_of_payment": mode,
				"amount": int(total_amt) if precision == 0 else total_amt,
				"halo": flt(halo / float(approval_currency[1]), precision),
				"approval_amount": approval_amount,
			})
	return exceeded


def apply_halo_approval_token(doc, approval_token: str | None, reason: str | None = None):
	"""Consume a single-use `over_halo_tender` Manager PIN token and stamp server-only
	``doc.flags.over_halo_approval`` so ``ury_pos_tender.before_validate`` permits the tenders."""
	if not approval_token:
		return None
	exceeded = over_halo_tenders_for_invoice(doc)
	if not exceeded:
		return None
	pos_profile = doc.get("pos_profile")
	if not pos_profile or not frappe.db.exists("POS Profile", pos_profile):
		frappe.throw(coded_message("AUTH-REQUIRED", _("A valid POS Profile is required for HALO approval.")), frappe.PermissionError)
	profile = frappe.get_doc("POS Profile", pos_profile)
	claim_tenders = [{"mode_of_payment": r["mode_of_payment"], "amount": r["amount"]} for r in exceeded]
	claim = {
		"action": "over_halo_tender",
		"invoice": doc.get("name") or "",
		"pos_profile": profile.name,
		"tenders": claim_tenders,
	}
	clean_reason = (reason or "").strip()
	if clean_reason:
		claim["reason"] = clean_reason
	approval = _require_till_privilege(
		profile,
		"over_halo_tender",
		doc.get("name") or "",
		claim,
		reference_doctype="POS Invoice",
		token=approval_token,
		amount=max(r["approval_amount"] for r in exceeded),
		allow_cashier_default=False,
	)
	if not hasattr(doc, "flags") or doc.flags is None:
		doc.flags = frappe._dict()
	doc.flags.over_halo_approval = {
		"approver": approval.approver,
		"token_consumed": True,
		"tenders": {r["mode_of_payment"]: r["amount"] for r in exceeded},
	}
	return approval


