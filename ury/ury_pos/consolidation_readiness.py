"""Shared read-only consolidation readiness helpers (single source of truth).

Used by both ``CustomPOSInvoiceMergeLog._resolve_consolidated_receivable_account``
and ``till_controls._preflight_consolidation_issues`` so pre-close readiness
diagnostics never drift from actual closing-entry consolidation rules.
"""

from __future__ import annotations

import sys
from collections.abc import Callable, Iterable
from typing import Any


def _active_frappe(_frappe: Any = None) -> Any:
	if _frappe is not None:
		return _frappe
	return sys.modules.get("frappe")


def _safe_cint(value: Any, framework: Any) -> int:
	if not isinstance(value, (int, float, bool, str)):
		return 0
	utils = getattr(framework, "utils", None) if framework is not None else None
	cint_fn = getattr(utils, "cint", None)
	if callable(cint_fn):
		return int(cint_fn(value))
	try:
		return int(float(value or 0))
	except (TypeError, ValueError):
		return 0


def _field(obj: Any, key: str, default: Any = None) -> Any:
	if obj is None:
		return default
	if isinstance(obj, dict):
		return obj.get(key, default)
	getter = getattr(obj, "get", None)
	if callable(getter):
		val = getter(key)
		return default if val is None else val
	val = getattr(obj, key, default)
	return default if val is None else val


def _default_party_gle_currency(party_type: str, party: str, company: str) -> Any:
	try:
		from erpnext.accounts.party import get_party_gle_currency
	except ImportError:
		return None
	return get_party_gle_currency(party_type, party, company)


def resolve_consolidated_receivable_account(
	*,
	company: str | None,
	invoice_currency: str | None,
	customer: str | None = None,
	debit_to: str | None = None,
	party_account_currency: str | None = None,
	source_invoices: Iterable[Any] = (),
	get_party_gle_currency_fn: Callable[[str, str, str], Any] | None = None,
	_frappe: Any = None,
) -> dict[str, Any]:
	"""Resolve or validate the consolidated Receivable account for a customer/currency bucket.

	Read-only helper returning a structured dict:
	- ``ok``: True when consolidation can post without a receivable-currency error.
	- ``reason``: Deterministic resolution/failure code.
	- ``debit_to``: Matched Receivable account name (or existing ``debit_to``).
	- ``party_account_currency``: Matched currency (or effective fallback currency when blocked).
	- ``company``, ``company_currency``, ``invoice_currency``, ``customer``: Context metadata.
	"""
	f = _active_frappe(_frappe)
	sources = list(source_invoices or ())
	resolved_currency = invoice_currency or next(
		(_field(doc, "currency") for doc in sources if _field(doc, "currency")),
		None,
	)
	base_result = {
		"ok": True,
		"reason": "domestic",
		"debit_to": debit_to,
		"party_account_currency": party_account_currency,
		"company": company,
		"company_currency": None,
		"invoice_currency": resolved_currency,
		"customer": customer,
	}
	if f is None or not company or not resolved_currency:
		return base_result

	company_currency = None
	get_cached = getattr(f, "get_cached_value", None)
	if callable(get_cached):
		company_currency = get_cached("Company", company, "default_currency")
	if not company_currency and getattr(f, "db", None) is not None:
		company_currency = f.db.get_value("Company", company, "default_currency")
	base_result["company_currency"] = company_currency
	if not company_currency or resolved_currency == company_currency:
		return base_result

	def _is_matching_receivable(account: Any) -> bool:
		if not account or not isinstance(account, str):
			return False
		acct = f.db.get_value(
			"Account",
			account,
			["company", "account_type", "account_currency", "is_group", "disabled"],
			as_dict=True,
		)
		return bool(
			acct
			and _field(acct, "company") == company
			and _field(acct, "account_type") == "Receivable"
			and _field(acct, "account_currency") == resolved_currency
			and not _safe_cint(_field(acct, "is_group"), f)
			and not _safe_cint(_field(acct, "disabled"), f)
		)

	if _is_matching_receivable(debit_to):
		return {
			**base_result,
			"ok": True,
			"reason": "sales_invoice_debit_to",
			"debit_to": debit_to,
			"party_account_currency": resolved_currency,
		}

	for pos_inv in sources:
		candidate = _field(pos_inv, "debit_to")
		if _is_matching_receivable(candidate):
			return {
				**base_result,
				"ok": True,
				"reason": "source_invoice_debit_to",
				"debit_to": candidate,
				"party_account_currency": resolved_currency,
			}

	if customer:
		for acct in f.get_all(
			"Party Account",
			filters={"parenttype": "Customer", "parent": customer, "company": company},
			pluck="account",
		):
			if _is_matching_receivable(acct):
				return {
					**base_result,
					"ok": True,
					"reason": "customer_party_account",
					"debit_to": acct,
					"party_account_currency": resolved_currency,
				}
		customer_group = f.db.get_value("Customer", customer, "customer_group")
		if customer_group:
			for acct in f.get_all(
				"Party Account",
				filters={"parenttype": "Customer Group", "parent": customer_group, "company": company},
				pluck="account",
			):
				if _is_matching_receivable(acct):
					return {
						**base_result,
						"ok": True,
						"reason": "customer_group_party_account",
						"debit_to": acct,
						"party_account_currency": resolved_currency,
					}

	allow_single_party = _safe_cint(
		f.db.get_single_value(
			"Accounts Settings", "allow_multi_currency_invoices_against_single_party_account"
		),
		f,
	)
	if allow_single_party:
		return {**base_result, "ok": True, "reason": "single_party_account_allowed"}

	gle_fn = get_party_gle_currency_fn or _default_party_gle_currency
	party_gle_currency = gle_fn("Customer", customer, company) if customer else None
	if party_gle_currency:
		return {**base_result, "ok": True, "reason": "party_gle_currency"}

	effective_party_currency = (
		(f.db.get_value("Account", debit_to, "account_currency") if debit_to else None)
		or party_account_currency
		or company_currency
	)
	return {
		**base_result,
		"ok": False,
		"reason": "missing_foreign_receivable",
		"debit_to": debit_to,
		"party_account_currency": effective_party_currency,
	}
