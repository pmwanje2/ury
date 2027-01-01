"""URY PR-3: Backend pre-close consolidation readiness diagnostics, shared receivable
resolution helper, and coded [POS-CLOSE-*] error translator with strict blind-close
masking. Site-less (in-memory Frappe double, runnable via pytest or unittest).
"""

from __future__ import annotations

import importlib.util
import json
import sys
import unittest
from types import ModuleType, SimpleNamespace
from unittest.mock import MagicMock, patch

from ury.ury_pos.test_till_cash_controls import (
    APP,
    FakeDoc,
    Refused,
    Row,
)
from ury.ury_pos.test_till_close_controls import ClosingFakeDoc, LoadedSlice2

MERGE_LOG_PY = APP / "ury" / "class_overrides" / "pos_invoice_merge_log.py"
CLOSING_ENTRY_PY = APP / "ury" / "class_overrides" / "pos_closing_entry.py"


def _load_merge_log_module(frappe_mod, *, party_gle_currency_fn=None):
    """Load CustomPOSInvoiceMergeLog against in-memory Frappe/ERPNext stubs."""
    base_mod = ModuleType("erpnext.accounts.doctype.pos_invoice_merge_log.pos_invoice_merge_log")

    class _BasePOSInvoiceMergeLog:
        def validate(self):
            pass

        def on_submit(self):
            pass

    base_mod.POSInvoiceMergeLog = _BasePOSInvoiceMergeLog

    party_mod = ModuleType("erpnext.accounts.party")
    party_mod.get_party_gle_currency = party_gle_currency_fn or (lambda *_args, **_kwargs: None)

    stub_modules = {
        "erpnext.accounts.doctype.pos_invoice_merge_log": ModuleType(
            "erpnext.accounts.doctype.pos_invoice_merge_log"
        ),
        "erpnext.accounts.doctype.pos_invoice_merge_log.pos_invoice_merge_log": base_mod,
        "erpnext.accounts.party": party_mod,
    }
    spec = importlib.util.spec_from_file_location(
        "ury.ury.class_overrides.pos_invoice_merge_log", MERGE_LOG_PY
    )
    mod = importlib.util.module_from_spec(spec)
    return mod, spec, stub_modules


class ConsolidationReadinessBase(LoadedSlice2):
    """Extends LoadedSlice2 with Accounting Period, Customer, Party Account, and Accounts Settings."""

    def setUp(self):
        super().setUp()
        self.customers: dict[str, Row] = {
            "Walk-in": Row(name="Walk-in", customer_group="Individual"),
            "Mr Placeholder": Row(name="Mr Placeholder", customer_group="Corporate"),
            "USD Guest": Row(name="USD Guest", customer_group="Foreign VIP"),
            "USD Group Guest": Row(name="USD Group Guest", customer_group="USD Corporate"),
        }
        self.party_accounts: list[Row] = []
        self.accounting_periods: dict[str, FakeDoc] = {}
        self.single_values: dict[tuple[str, str], object] = {
            ("POS Settings", "invoice_type"): "POS Invoice",
            ("Accounts Settings", "allow_multi_currency_invoices_against_single_party_account"): 0,
        }
        self.party_gle_currency_map: dict[tuple[str, str, str], str | None] = {}

        # Add receivable accounts for domestic & foreign tests
        self.store.accounts.update(
            {
                "Debtors - HC": Row(
                    name="Debtors - HC",
                    company="Hotel Co",
                    root_type="Asset",
                    account_type="Receivable",
                    account_currency="UGX",
                    is_group=0,
                    disabled=0,
                ),
                "Debtors USD - HC": Row(
                    name="Debtors USD - HC",
                    company="Hotel Co",
                    root_type="Asset",
                    account_type="Receivable",
                    account_currency="USD",
                    is_group=0,
                    disabled=0,
                ),
                "Debtors USD Disabled - HC": Row(
                    name="Debtors USD Disabled - HC",
                    company="Hotel Co",
                    root_type="Asset",
                    account_type="Receivable",
                    account_currency="USD",
                    is_group=0,
                    disabled=1,
                ),
                "Debtors USD Group - HC": Row(
                    name="Debtors USD Group - HC",
                    company="Hotel Co",
                    root_type="Asset",
                    account_type="Receivable",
                    account_currency="USD",
                    is_group=1,
                    disabled=0,
                ),
                "Debtors USD - OTHER": Row(
                    name="Debtors USD - OTHER",
                    company="Other Co",
                    root_type="Asset",
                    account_type="Receivable",
                    account_currency="USD",
                    is_group=0,
                    disabled=0,
                ),
                "Cash - OTHER": Row(
                    name="Cash - OTHER",
                    company="Other Co",
                    root_type="Asset",
                    account_type="Cash",
                    account_currency="UGX",
                    is_group=0,
                    disabled=0,
                ),
                "Disabled Cash - HC": Row(
                    name="Disabled Cash - HC",
                    company="Hotel Co",
                    root_type="Asset",
                    account_type="Cash",
                    account_currency="UGX",
                    is_group=0,
                    disabled=1,
                ),
            }
        )

        # Install erpnext.accounts.party stub backed by self.party_gle_currency_map
        party_mod = ModuleType("erpnext.accounts.party")
        party_mod.get_party_gle_currency = (
            lambda party_type, party, company: self.party_gle_currency_map.get(
                (party_type, party, company)
            )
        )
        self.enterContext(patch.dict(sys.modules, {"erpnext.accounts.party": party_mod}))

        orig_get_value = self.frappe.db.get_value.side_effect
        orig_get_all = self.frappe.get_all.side_effect
        orig_get_doc = self.frappe.get_doc.side_effect

        def _match(row, filters):
            if not filters:
                return True
            if isinstance(filters, str):
                return row.get("name") == filters
            for k, cond in filters.items():
                val = row.get(k)
                if isinstance(cond, (list, tuple)) and len(cond) == 2:
                    op, arg = str(cond[0]).lower(), cond[1]
                    if op == "in" and val not in arg:
                        return False
                    if op == "not in" and val in arg:
                        return False
                    if op == "=" and val != arg:
                        return False
                    if op == "!=" and val == arg:
                        return False
                    if op == "is" and arg == "not set" and val:
                        return False
                    if op == "is" and arg == "set" and not val:
                        return False
                elif val != cond:
                    return False
            return True

        def get_value(doctype, filters=None, fieldname=None, as_dict=False, for_update=False, **kwargs):
            if doctype == "Customer":
                row = next((c for c in self.customers.values() if _match(c, filters)), None)
                if not row:
                    return None
                if isinstance(fieldname, (list, tuple)):
                    data = {f: row.get(f) for f in fieldname}
                    return Row(data) if as_dict else tuple(data[f] for f in fieldname)
                return row.get(fieldname)
            if doctype == "Accounting Period":
                row = next((p for p in self.accounting_periods.values() if _match(p, filters)), None)
                if not row:
                    return None
                if isinstance(fieldname, (list, tuple)):
                    data = {f: row.get(f) for f in fieldname}
                    return Row(data) if as_dict else tuple(data[f] for f in fieldname)
                return row.get(fieldname)
            return orig_get_value(
                doctype, filters, fieldname, as_dict=as_dict, for_update=for_update, **kwargs
            )

        def get_all(
            doctype,
            filters=None,
            fields=None,
            pluck=None,
            order_by=None,
            limit_page_length=None,
            **kwargs,
        ):
            if doctype == "Party Account":
                rows = [r for r in self.party_accounts if _match(r, filters)]
                if pluck:
                    return [r.get(pluck) for r in rows]
                if fields:
                    return [Row({f: r.get(f) for f in fields}) for r in rows]
                return rows
            if doctype == "Accounting Period":
                rows = [p for p in self.accounting_periods.values() if _match(p, filters)]
                if pluck:
                    return [r.get(pluck) for r in rows]
                if fields:
                    return [Row({f: r.get(f) for f in fields}) for r in rows]
                return rows
            return orig_get_all(
                doctype,
                filters=filters,
                fields=fields,
                pluck=pluck,
                order_by=order_by,
                limit_page_length=limit_page_length,
                **kwargs,
            )

        def get_doc(arg1, arg2=None, for_update=False, **kwargs):
            if arg1 == "Accounting Period":
                if arg2 not in self.accounting_periods:
                    raise KeyError(f"Accounting Period {arg2} not found")
                return self.accounting_periods[arg2]
            return orig_get_doc(arg1, arg2, for_update=for_update, **kwargs)

        self.frappe.db.get_value.side_effect = get_value
        self.frappe.get_cached_value.side_effect = get_value
        self.frappe.get_value.side_effect = get_value
        self.frappe.get_all.side_effect = get_all
        self.frappe.get_list.side_effect = get_all
        self.frappe.get_doc.side_effect = get_doc
        def get_single_value(dt, fieldname, *args, **kwargs):
            if (dt, fieldname) not in self.single_values:
                self.frappe.throw(f"Field {fieldname} does not exist on {dt}")
            return self.single_values[(dt, fieldname)]

        self.frappe.db.get_single_value.side_effect = get_single_value
        self.frappe.utils.strip_html = lambda text: text
        self.frappe.utils.getdate = lambda v: v
        self.frappe.log_error = MagicMock()
        self.frappe.get_traceback = MagicMock(return_value="Traceback (most recent call last):\n  File x.py")


class TestSharedReceivableResolution(ConsolidationReadinessBase):
    """Single source of truth between CustomPOSInvoiceMergeLog and get_till_close_preview."""

    def _load_merge_log(self):
        mod, spec, stubs = _load_merge_log_module(
            self.frappe,
            party_gle_currency_fn=lambda pt, p, c: self.party_gle_currency_map.get((pt, p, c)),
        )
        self.enterContext(patch.dict(sys.modules, {**stubs, mod.__name__: mod}))
        spec.loader.exec_module(mod)
        return mod

    def test_shared_helper_stays_in_sync_between_merge_log_and_preflight(self):
        from ury.ury_pos.consolidation_readiness import resolve_consolidated_receivable_account

        merge_mod = self._load_merge_log()
        self.assertIs(merge_mod.resolve_consolidated_receivable_account, resolve_consolidated_receivable_account)

        # Case 1: Domestic currency -> ok without changes
        res_dom = resolve_consolidated_receivable_account(
            company="Hotel Co",
            invoice_currency="UGX",
            customer="Walk-in",
            debit_to="Debtors - HC",
            source_invoices=[Row(debit_to="Debtors - HC", currency="UGX")],
            _frappe=self.frappe,
        )
        self.assertTrue(res_dom["ok"])
        self.assertEqual(res_dom["reason"], "domestic")

        # Case 2: Source POS Invoice carries matching USD debit_to
        merge_log = object.__new__(merge_mod.CustomPOSInvoiceMergeLog)
        merge_log.company = "Hotel Co"
        merge_log.customer = "Walk-in"
        si_from_pos = Row(
            company="Hotel Co",
            customer="Walk-in",
            currency="USD",
            debit_to="Debtors - HC",
            party_account_currency="UGX",
        )
        merge_log._resolve_consolidated_receivable_account(
            si_from_pos, [Row(debit_to="Debtors USD - HC", currency="USD")]
        )
        self.assertEqual(si_from_pos.debit_to, "Debtors USD - HC")
        self.assertEqual(si_from_pos.party_account_currency, "USD")

        # Case 3: Customer Group Party Account resolves USD receivable
        self.party_accounts.append(
            Row(
                parenttype="Customer Group",
                parent="USD Corporate",
                company="Hotel Co",
                account="Debtors USD - HC",
            )
        )
        si_from_group = Row(
            company="Hotel Co",
            customer="USD Group Guest",
            currency="USD",
            debit_to="Debtors - HC",
            party_account_currency="UGX",
        )
        merge_log._resolve_consolidated_receivable_account(
            si_from_group, [Row(debit_to="Debtors - HC", currency="USD")]
        )
        self.assertEqual(si_from_group.debit_to, "Debtors USD - HC")
        self.assertEqual(si_from_group.party_account_currency, "USD")

        # Same customer in USD Till preflight passes with zero issues
        self.store.pos_invoices.clear()
        self.store.pos_invoices["POS-USD-GRP"] = FakeDoc(
            {
                "doctype": "POS Invoice",
                "name": "POS-USD-GRP",
                "docstatus": 1,
                "pos_profile": "USD Till",
                "customer": "USD Group Guest",
                "currency": "USD",
                "debit_to": "Debtors - HC",
                "consolidated_invoice": None,
                "posting_date": "2026-11-24",
                "posting_time": "10:00:00",
                "grand_total": 100,
                "change_amount": 0,
                "is_return": 0,
                "payments": [],
            },
            store=self.store,
        )
        preview = self.tc.get_till_close_preview("USD Till", "OPEN-USD-1")
        self.assertEqual(preview["consolidation_issues"], [])

    def test_disabled_group_and_wrong_company_receivable_rejected_by_both_paths(self):
        merge_mod = self._load_merge_log()
        merge_log = object.__new__(merge_mod.CustomPOSInvoiceMergeLog)
        merge_log.company = "Hotel Co"
        merge_log.customer = "Mr Placeholder"

        for bad_acct in (
            "Debtors USD Disabled - HC",
            "Debtors USD Group - HC",
            "Debtors USD - OTHER",
            "Cash USD - HC",
        ):
            with self.subTest(bad_acct=bad_acct):
                si_bad = Row(
                    company="Hotel Co",
                    customer="Mr Placeholder",
                    currency="USD",
                    debit_to="Debtors - HC",
                    party_account_currency="UGX",
                )
                with self.assertRaisesRegex(Refused, r"\[POS-CLOSE-FOREIGN-RECEIVABLE\]"):
                    merge_log._resolve_consolidated_receivable_account(
                        si_bad, [Row(debit_to=bad_acct, currency="USD")]
                    )

                self.store.pos_invoices.clear()
                self.store.pos_invoices["POS-USD-BAD"] = FakeDoc(
                    {
                        "doctype": "POS Invoice",
                        "name": "POS-USD-BAD",
                        "docstatus": 1,
                        "pos_profile": "USD Till",
                        "customer": "Mr Placeholder",
                        "currency": "USD",
                        "debit_to": bad_acct,
                        "consolidated_invoice": None,
                        "posting_date": "2026-11-24",
                        "posting_time": "10:00:00",
                        "grand_total": 100,
                        "change_amount": 0,
                        "is_return": 0,
                        "payments": [],
                    },
                    store=self.store,
                )
                preview = self.tc.get_till_close_preview("USD Till", "OPEN-USD-1")
                codes = [issue["code"] for issue in preview["consolidation_issues"]]
                self.assertIn("POS-CLOSE-FOREIGN-RECEIVABLE", codes)

    def test_single_party_setting_and_party_gle_currency_permit_foreign_consolidation(self):
        self.store.pos_invoices.clear()
        self.store.pos_invoices["POS-USD-OA"] = FakeDoc(
            {
                "doctype": "POS Invoice",
                "name": "POS-USD-OA",
                "docstatus": 1,
                "pos_profile": "USD Till",
                "customer": "Mr Placeholder",
                "currency": "USD",
                "debit_to": "Debtors - HC",
                "consolidated_invoice": None,
                "posting_date": "2026-11-24",
                "posting_time": "10:00:00",
                "grand_total": 100,
                "change_amount": 0,
                "is_return": 0,
                "payments": [],
            },
            store=self.store,
        )

        # Blocked initially
        preview = self.tc.get_till_close_preview("USD Till", "OPEN-USD-1")
        self.assertEqual([i["code"] for i in preview["consolidation_issues"]], ["POS-CLOSE-FOREIGN-RECEIVABLE"])

        # Allowed when single-party multi-currency is enabled
        self.single_values[("Accounts Settings", "allow_multi_currency_invoices_against_single_party_account")] = 1
        preview_single = self.tc.get_till_close_preview("USD Till", "OPEN-USD-1")
        self.assertEqual(preview_single["consolidation_issues"], [])

        # Allowed via existing party GLE currency even when single-party setting is off
        self.single_values[("Accounts Settings", "allow_multi_currency_invoices_against_single_party_account")] = 0
        self.party_gle_currency_map[("Customer", "Mr Placeholder", "Hotel Co")] = "UGX"
        preview_gle = self.tc.get_till_close_preview("USD Till", "OPEN-USD-1")
        self.assertEqual(preview_gle["consolidation_issues"], [])


class TestPreCloseReadinessDiagnostics(ConsolidationReadinessBase):
    """Pre-close consolidation_issues diagnostics in get_till_close_preview."""

    def test_happy_path_on_account_only_shift_has_zero_issues(self):
        self.store.pos_invoices.clear()
        self.store.pos_invoices["EXH00110"] = FakeDoc(
            {
                "doctype": "POS Invoice",
                "name": "EXH00110",
                "docstatus": 1,
                "pos_profile": "Main Till",
                "customer": "Mr Placeholder",
                "currency": "UGX",
                "debit_to": "Debtors - HC",
                "consolidated_invoice": None,
                "posting_date": "2026-11-24",
                "posting_time": "11:00:00",
                "grand_total": 72000,
                "paid_amount": 0,
                "outstanding_amount": 72000,
                "change_amount": 0,
                "account_for_change_amount": None,
                "is_return": 0,
                "payments": [],
            },
            store=self.store,
        )
        preview = self.tc.get_till_close_preview("Main Till", "OPEN-MAIN-1")
        self.assertEqual(preview["consolidation_issues"], [])

    def test_happy_path_mixed_cash_card_on_account_comp_and_return_shift(self):
        self.store.pos_invoices.clear()
        for name, data in (
            (
                "EXH00109",
                {
                    "customer": "Walk-in",
                    "grand_total": 0,
                    "paid_amount": 0,
                    "outstanding_amount": 0,
                    "payments": [],
                },
            ),
            (
                "EXH00111",
                {
                    "customer": "Walk-in",
                    "grand_total": 0,
                    "paid_amount": 0,
                    "outstanding_amount": 0,
                    "payments": [],
                },
            ),
            (
                "EXH00112",
                {
                    "customer": "Walk-in",
                    "grand_total": 48000,
                    "paid_amount": 48000,
                    "outstanding_amount": 0,
                    "payments": [Row(mode_of_payment="Card", amount=48000, account="Card - HC")],
                },
            ),
            (
                "EXH00110",
                {
                    "customer": "Mr Placeholder",
                    "grand_total": 72000,
                    "paid_amount": 0,
                    "outstanding_amount": 72000,
                    "payments": [],
                },
            ),
            (
                "EXH00113",
                {
                    "customer": "Walk-in",
                    "grand_total": 45000,
                    "paid_amount": 50000,
                    "change_amount": 5000,
                    "account_for_change_amount": "Cash - HC",
                    "payments": [Row(mode_of_payment="Cash", amount=50000, account="Cash - HC")],
                },
            ),
            (
                "EXH00114-RET",
                {
                    "customer": "Mr Placeholder",
                    "grand_total": -72000,
                    "paid_amount": 0,
                    "outstanding_amount": 0,
                    "is_return": 1,
                    "return_against": "EXH00110",
                    "payments": [],
                },
            ),
        ):
            self.store.pos_invoices[name] = FakeDoc(
                {
                    "doctype": "POS Invoice",
                    "name": name,
                    "docstatus": 1,
                    "pos_profile": "Main Till",
                    "currency": "UGX",
                    "debit_to": "Debtors - HC",
                    "consolidated_invoice": None,
                    "posting_date": "2026-11-24",
                    "posting_time": "11:00:00",
                    "change_amount": 0,
                    "account_for_change_amount": "Cash - HC",
                    "is_return": 0,
                    **data,
                },
                store=self.store,
            )
        preview = self.tc.get_till_close_preview("Main Till", "OPEN-MAIN-1")
        self.assertEqual(preview["consolidation_issues"], [])

    def test_happy_path_cashless_till_with_zero_change_has_zero_issues(self):
        self.store.profiles["Main Till"]["payments"] = [Row(mode_of_payment="Card", default=1)]
        self.store.profiles["Main Till"]["account_for_change_amount"] = None
        self.store.openings["OPEN-MAIN-1"]["balance_details"] = []
        self.store.pos_invoices.clear()
        self.store.pos_invoices["POS-CARD-1"] = FakeDoc(
            {
                "doctype": "POS Invoice",
                "name": "POS-CARD-1",
                "docstatus": 1,
                "pos_profile": "Main Till",
                "customer": "Walk-in",
                "currency": "UGX",
                "consolidated_invoice": None,
                "posting_date": "2026-11-24",
                "posting_time": "11:00:00",
                "grand_total": 48000,
                "change_amount": 0,
                "account_for_change_amount": None,
                "is_return": 0,
                "payments": [Row(mode_of_payment="Card", amount=48000, account="Card - HC")],
            },
            store=self.store,
        )
        preview = self.tc.get_till_close_preview("Main Till", "OPEN-MAIN-1")
        self.assertEqual(preview["consolidation_issues"], [])

    def test_detects_missing_wrong_company_and_disabled_change_account(self):
        for label, change_acct, is_return, expect_blocker in (
            ("blank", None, 0, True),
            ("wrong_company", "Cash - OTHER", 0, True),
            ("disabled", "Disabled Cash - HC", 0, True),
            ("nonexistent", "No Such Account - HC", 0, True),
            ("return_ignored", None, 1, False),
            ("valid", "Cash - HC", 0, False),
        ):
            with self.subTest(label=label):
                self.store.pos_invoices.clear()
                self.store.pos_invoices["POS-CHG-1"] = FakeDoc(
                    {
                        "doctype": "POS Invoice",
                        "name": "POS-CHG-1",
                        "docstatus": 1,
                        "pos_profile": "Main Till",
                        "customer": "Walk-in",
                        "currency": "UGX",
                        "consolidated_invoice": None,
                        "posting_date": "2026-11-24",
                        "posting_time": "10:15:00",
                        "grand_total": -45000 if is_return else 45000,
                        "change_amount": 5000,
                        "account_for_change_amount": change_acct,
                        "is_return": is_return,
                        "payments": [Row(mode_of_payment="Cash", amount=50000, account="Cash - HC")],
                    },
                    store=self.store,
                )
                preview = self.tc.get_till_close_preview("Main Till", "OPEN-MAIN-1")
                issues = preview["consolidation_issues"]
                if expect_blocker:
                    self.assertEqual(len(issues), 1)
                    self.assertEqual(issues[0]["code"], "POS-CLOSE-CHANGE-ACCOUNT")
                    self.assertEqual(issues[0]["severity"], "error")
                    self.assertIn("[POS-CLOSE-CHANGE-ACCOUNT]", issues[0]["message"])
                    self.assertTrue(issues[0].get("remediation"))
                else:
                    self.assertEqual(issues, [])

    def test_detects_closed_accounting_period_and_respects_exemption_and_disabled(self):
        self.accounting_periods["AP-NOV-2026"] = FakeDoc(
            {
                "doctype": "Accounting Period",
                "name": "AP-NOV-2026",
                "company": "Hotel Co",
                "disabled": 0,
                "start_date": "2026-11-01",
                "end_date": "2026-11-30",
                "exempted_role": "Accounts Manager",
                "closed_documents": [
                    Row(document_type="Sales Invoice", closed=1),
                ],
            },
            store=self.store,
        )
        # Cashier is not exempted -> error
        preview = self.tc.get_till_close_preview("Main Till", "OPEN-MAIN-1")
        self.assertEqual(len(preview["consolidation_issues"]), 1)
        issue = preview["consolidation_issues"][0]
        self.assertEqual(issue["code"], "POS-CLOSE-PERIOD-LOCKED")
        self.assertEqual(issue["severity"], "error")
        self.assertIn("[POS-CLOSE-PERIOD-LOCKED]", issue["message"])
        self.assertIn("AP-NOV-2026", issue["message"])

        # Exempted role clears blocker
        self.store.user_roles["cashier@example.com"] = ["URY Cashier", "Accounts Manager"]
        self.assertEqual(self.tc.get_till_close_preview("Main Till", "OPEN-MAIN-1")["consolidation_issues"], [])
        self.store.user_roles["cashier@example.com"] = ["URY Cashier"]

        # Disabled period clears blocker
        self.accounting_periods["AP-NOV-2026"]["disabled"] = 1
        self.assertEqual(self.tc.get_till_close_preview("Main Till", "OPEN-MAIN-1")["consolidation_issues"], [])
        self.accounting_periods["AP-NOV-2026"]["disabled"] = 0

        # Period closing only Purchase Invoice does not block Sales Invoice
        self.accounting_periods["AP-NOV-2026"]["closed_documents"] = [
            Row(document_type="Purchase Invoice", closed=1),
            Row(document_type="Sales Invoice", closed=0),
        ]
        self.assertEqual(self.tc.get_till_close_preview("Main Till", "OPEN-MAIN-1")["consolidation_issues"], [])

        # Frozen accounting date on another company does not block this shift's company
        self.accounting_periods.clear()
        self.store.companies["Other Co"] = Row(
            name="Other Co",
            default_currency="UGX",
            accounts_frozen_till_date="2026-11-30",
        )
        self.assertEqual(self.tc.get_till_close_preview("Main Till", "OPEN-MAIN-1")["consolidation_issues"], [])

        # Dates strictly after Company.accounts_frozen_till_date are not frozen; on or before are frozen
        self.store.companies["Hotel Co"]["accounts_frozen_till_date"] = "2026-11-23"
        self.assertEqual(self.tc.get_till_close_preview("Main Till", "OPEN-MAIN-1")["consolidation_issues"], [])

        self.store.companies["Hotel Co"]["accounts_frozen_till_date"] = "2026-11-24"
        equal_preview = self.tc.get_till_close_preview("Main Till", "OPEN-MAIN-1")
        self.assertEqual([i["code"] for i in equal_preview["consolidation_issues"]], ["POS-CLOSE-PERIOD-LOCKED"])
        self.assertEqual(equal_preview["consolidation_issues"][0]["severity"], "error")

        # Frozen accounting date on Company blocks non-exempt operator and Administrator, exempts allowed role
        self.store.companies["Hotel Co"]["accounts_frozen_till_date"] = "2026-11-30"
        self.store.companies["Hotel Co"]["role_allowed_for_frozen_entries"] = None
        no_role_preview = self.tc.get_till_close_preview("Main Till", "OPEN-MAIN-1")
        self.assertEqual([i["code"] for i in no_role_preview["consolidation_issues"]], ["POS-CLOSE-PERIOD-LOCKED"])

        self.store.companies["Hotel Co"]["role_allowed_for_frozen_entries"] = "Accounts Manager"
        frozen_preview = self.tc.get_till_close_preview("Main Till", "OPEN-MAIN-1")
        self.assertEqual([i["code"] for i in frozen_preview["consolidation_issues"]], ["POS-CLOSE-PERIOD-LOCKED"])
        self.assertEqual(frozen_preview["consolidation_issues"][0]["severity"], "error")

        self.store.user_roles["cashier@example.com"] = ["URY Cashier", "Accounts Manager"]
        self.assertEqual(self.tc.get_till_close_preview("Main Till", "OPEN-MAIN-1")["consolidation_issues"], [])

        self.store.current_user = "Administrator"
        self.store.user_roles["Administrator"] = ["System Manager", "Accounts Manager"]
        admin_preview = self.tc.get_till_close_preview("Main Till", "OPEN-MAIN-1")
        self.assertEqual([i["code"] for i in admin_preview["consolidation_issues"]], ["POS-CLOSE-PERIOD-LOCKED"])
        self.assertEqual(admin_preview["consolidation_issues"][0]["severity"], "error")

    def test_detects_missing_and_invalid_mode_of_payment_account(self):
        # Tendered MOP missing company default_account -> error
        self.store.modes["Mobile Money"] = Row(name="Mobile Money", type="Bank")
        self.store.profiles["Main Till"]["payments"].append(Row(mode_of_payment="Mobile Money", default=0))
        self.store.pos_invoices["POS-MOMO-1"] = FakeDoc(
            {
                "doctype": "POS Invoice",
                "name": "POS-MOMO-1",
                "docstatus": 1,
                "pos_profile": "Main Till",
                "customer": "Walk-in",
                "currency": "UGX",
                "consolidated_invoice": None,
                "posting_date": "2026-11-24",
                "posting_time": "10:15:00",
                "grand_total": 25000,
                "change_amount": 0,
                "is_return": 0,
                "payments": [Row(mode_of_payment="Mobile Money", amount=25000, account=None)],
            },
            store=self.store,
        )
        preview = self.tc.get_till_close_preview("Main Till", "OPEN-MAIN-1")
        self.assertEqual(len(preview["consolidation_issues"]), 1)
        self.assertEqual(preview["consolidation_issues"][0]["code"], "POS-CLOSE-MOP-ACCOUNT")
        self.assertEqual(preview["consolidation_issues"][0]["severity"], "error")
        self.assertIn("Mobile Money", preview["consolidation_issues"][0]["message"])

        # Wrong-company account on tendered MOP -> error
        self.store.mode_accounts[("Mobile Money", "Hotel Co")] = "Cash - OTHER"
        preview_other = self.tc.get_till_close_preview("Main Till", "OPEN-MAIN-1")
        self.assertEqual(preview_other["consolidation_issues"][0]["code"], "POS-CLOSE-MOP-ACCOUNT")
        self.assertEqual(preview_other["consolidation_issues"][0]["severity"], "error")

        # Unused profile MOP missing account -> warning advisory (does not deadlock shift close)
        self.store.pos_invoices.pop("POS-MOMO-1")
        self.store.mode_accounts.pop(("Mobile Money", "Hotel Co"))
        preview_warn = self.tc.get_till_close_preview("Main Till", "OPEN-MAIN-1")
        self.assertEqual(len(preview_warn["consolidation_issues"]), 1)
        self.assertEqual(preview_warn["consolidation_issues"][0]["code"], "POS-CLOSE-MOP-ACCOUNT")
        self.assertEqual(preview_warn["consolidation_issues"][0]["severity"], "warning")

    def test_custom_message_prefix_and_deterministic_deduplicated_ordering(self):
        self.frappe.conf["ury_message_code_prefix"] = "MAX"
        self.accounting_periods["AP-NOV-2026"] = FakeDoc(
            {
                "doctype": "Accounting Period",
                "name": "AP-NOV-2026",
                "company": "Hotel Co",
                "disabled": 0,
                "start_date": "2026-11-01",
                "end_date": "2026-11-30",
                "closed_documents": [Row(document_type="Sales Invoice", closed=1)],
            },
            store=self.store,
        )
        self.store.modes["Mobile Money"] = Row(name="Mobile Money", type="Bank")
        self.store.profiles["USD Till"]["payments"].append(Row(mode_of_payment="Mobile Money", default=0))
        self.store.pos_invoices.clear()
        for idx in (1, 2):
            self.store.pos_invoices[f"POS-MULTI-{idx}"] = FakeDoc(
                {
                    "doctype": "POS Invoice",
                    "name": f"POS-MULTI-{idx}",
                    "docstatus": 1,
                    "pos_profile": "USD Till",
                    "customer": f"Guest {idx}",
                    "currency": "USD",
                    "debit_to": "Debtors - HC",
                    "consolidated_invoice": None,
                    "posting_date": "2026-11-24",
                    "posting_time": f"10:0{idx}:00",
                    "grand_total": 100 * idx,
                    "change_amount": 5,
                    "account_for_change_amount": None,
                    "is_return": 0,
                    "payments": [Row(mode_of_payment="Mobile Money", amount=105 * idx, account=None)],
                },
                store=self.store,
            )
        preview = self.tc.get_till_close_preview("USD Till", "OPEN-USD-1")
        codes = [issue["code"] for issue in preview["consolidation_issues"]]
        self.assertEqual(
            codes,
            [
                "MAX-CLOSE-PERIOD-LOCKED",
                "MAX-CLOSE-FOREIGN-RECEIVABLE",
                "MAX-CLOSE-CHANGE-ACCOUNT",
                "MAX-CLOSE-MOP-ACCOUNT",
            ],
        )
        self.assertTrue(all(issue["severity"] == "error" for issue in preview["consolidation_issues"]))

    def test_sales_invoice_mode_skips_pos_consolidation_preflight(self):
        self.single_values[("POS Settings", "invoice_type")] = "Sales Invoice"
        self.accounting_periods["AP-NOV-2026"] = FakeDoc(
            {
                "doctype": "Accounting Period",
                "name": "AP-NOV-2026",
                "company": "Hotel Co",
                "disabled": 0,
                "start_date": "2026-11-01",
                "end_date": "2026-11-30",
                "closed_documents": [Row(document_type="Sales Invoice", closed=1)],
            },
            store=self.store,
        )
        preview = self.tc.get_till_close_preview("Main Till", "OPEN-MAIN-1")
        self.assertEqual(preview["consolidation_issues"], [])


class TestBlindClosePreflightMasking(ConsolidationReadinessBase):
    """Strict blind-close masking: zero amounts, counts, customer names, or invoice IDs leaked."""

    def _seed_all_four_blockers_with_canaries(self):
        self.accounting_periods["AP-SECRET-NOV"] = FakeDoc(
            {
                "doctype": "Accounting Period",
                "name": "AP-SECRET-NOV",
                "company": "Hotel Co",
                "disabled": 0,
                "start_date": "2026-11-01",
                "end_date": "2026-11-30",
                "closed_documents": [Row(document_type="Sales Invoice", closed=1)],
            },
            store=self.store,
        )
        self.store.modes["VIP Wallet"] = Row(name="VIP Wallet", type="Bank")
        self.store.profiles["USD Till"]["payments"].append(Row(mode_of_payment="VIP Wallet", default=0))
        self.store.pos_invoices.clear()
        for name, cust, total, chg in (
            ("POS-SECRET-7771", "Secret VIP Placeholder", 71543, 7321),
            ("POS-SECRET-7772", "Hidden Guest Sampleton", 142888, 0),
        ):
            self.store.pos_invoices[name] = FakeDoc(
                {
                    "doctype": "POS Invoice",
                    "name": name,
                    "docstatus": 1,
                    "pos_profile": "USD Till",
                    "customer": cust,
                    "currency": "USD",
                    "debit_to": "Debtors - HC",
                    "consolidated_invoice": None,
                    "posting_date": "2026-11-24",
                    "posting_time": "10:15:00",
                    "grand_total": total,
                    "change_amount": chg,
                    "account_for_change_amount": None,
                    "is_return": 0,
                    "payments": [Row(mode_of_payment="VIP Wallet", amount=total, account=None)],
                },
                store=self.store,
            )

    def test_blind_cash_count_and_role_masked_profiles_never_leak_financial_or_customer_details(self):
        self._seed_all_four_blockers_with_canaries()
        for mode in ("custom_blind_cash_count", "role_masked_for_amounts"):
            with self.subTest(mode=mode):
                if mode == "custom_blind_cash_count":
                    self.store.profiles["USD Till"]["custom_blind_cash_count"] = 1
                    self.store.profiles["USD Till"]["role_masked_for_amounts"] = []
                else:
                    self.store.profiles["USD Till"]["custom_blind_cash_count"] = 0
                    self.store.profiles["USD Till"]["role_masked_for_amounts"] = [Row(role="URY Cashier")]

                preview = self.tc.get_till_close_preview("USD Till", "OPEN-USD-1")
                self.assertTrue(preview["blind_close"])
                self.assertIsNone(preview["grand_total"])
                self.assertTrue(all(r["expected_amount"] is None for r in preview["payment_rows"]))

                issues = preview["consolidation_issues"]
                self.assertEqual(
                    [i["code"] for i in issues],
                    [
                        "POS-CLOSE-PERIOD-LOCKED",
                        "POS-CLOSE-FOREIGN-RECEIVABLE",
                        "POS-CLOSE-CHANGE-ACCOUNT",
                        "POS-CLOSE-MOP-ACCOUNT",
                    ],
                )
                serialized = json.dumps(issues)
                for secret in (
                    "Placeholder",
                    "Sampleton",
                    "Secret VIP",
                    "POS-SECRET-7771",
                    "POS-SECRET-7772",
                    "71543",
                    "142888",
                    "214431",
                    "7321",
                    "AP-SECRET-NOV",
                    "VIP Wallet",
                    "2026-11-24",
                    "invoice_count",
                    "ERPNext",
                    "Frappe",
                    "URY",
                ):
                    self.assertNotIn(secret, serialized, f"Leaked {secret!r} in blind consolidation_issues")


class TestCodedConsolidationErrorTranslator(ConsolidationReadinessBase):
    """Coded [POS-CLOSE-*] translator, server-side audit logging, and blind-close safety."""

    RAW_CASES = (
        (
            "unpaid_plain",
            "At least one mode of payment is required for POS invoice.",
            "CLOSE-UNPAID-CONSOLIDATION",
            (),
        ),
        (
            "unpaid_traceback_and_json",
            json.dumps(
                [
                    json.dumps(
                        {
                            "message": (
                                "Traceback (most recent call last):\n"
                                '  File "apps/erpnext/erpnext/accounts/doctype/sales_invoice/sales_invoice.py", '
                                "line 636, in validate_pos_paid_amount\n"
                                "frappe.exceptions.ValidationError: "
                                "At least one mode of payment is required for POS invoice."
                            )
                        }
                    )
                ]
            ),
            "CLOSE-UNPAID-CONSOLIDATION",
            ("Traceback", "sales_invoice.py"),
        ),
        (
            "hosp_tip_no_cash_mode",
            "[HOSP-POS-TIP-NO-CASH-MODE] Configure a Cash Mode of Payment on Main Till before closing.",
            "CLOSE-CHANGE-ACCOUNT",
            ("Main Till",),
        ),
        (
            "missing_change_account",
            "Please set Account for Change Amount in POS Profile Main Till",
            "CLOSE-CHANGE-ACCOUNT",
            ("Main Till",),
        ),
        (
            "valuation_rate_missing",
            "Valuation Rate for the Item Ribeye-Secret is missing, cannot submit Sales Invoice SINV-99",
            "CLOSE-INSUFFICIENT-STOCK",
            ("Ribeye-Secret", "SINV-99"),
        ),
        (
            "closed_accounting_period",
            "You cannot create or cancel any accounting entries with in the closed Accounting Period AP-NOV-2026",
            "CLOSE-PERIOD-LOCKED",
            ("AP-NOV-2026",),
        ),
        (
            "frozen_accounting_date",
            "You are not authorized to add or update entries before 2026-11-30",
            "CLOSE-PERIOD-LOCKED",
            ("2026-11-30",),
        ),
        (
            "credit_limit_crossed",
            "<b>Credit limit</b> has been crossed for customer <b>Mr Placeholder</b> (71,543 / 50,000)",
            "CLOSE-CREDIT-LIMIT",
            ("Mr Placeholder", "71,543", "50,000"),
        ),
        (
            "overdue_billing_threshold",
            "Customer Mr Placeholder has exceeded Overdue Limit of 30 days (balance 71,543)",
            "CLOSE-CREDIT-LIMIT",
            ("Mr Placeholder", "71,543"),
        ),
        (
            "foreign_receivable",
            "[POS-CLOSE-FOREIGN-RECEIVABLE] Cannot consolidate USD POS invoices for Mr Placeholder "
            "against UGX receivable account Debtors - HC.",
            "CLOSE-FOREIGN-RECEIVABLE",
            ("Mr Placeholder", "Debtors - HC"),
        ),
        (
            "missing_mop_default_account",
            "Please set default Cash or Bank account in Mode of Payment Mobile Money",
            "CLOSE-MOP-ACCOUNT",
            ("Mobile Money",),
        ),
    )

    def test_classify_consolidation_error_covers_every_mapping_and_masks_blind(self):
        for label, raw, expected_key, secrets in self.RAW_CASES:
            for blind in (False, True):
                with self.subTest(label=label, blind=blind):
                    out = self.tc._classify_consolidation_error(raw, blind=blind)
                    self.assertIsNotNone(out)
                    self.assertTrue(
                        out.startswith(f"[POS-{expected_key}] "),
                        f"Expected [POS-{expected_key}] prefix, got {out!r}",
                    )
                    for forbidden in ("Traceback", ".py", "ERPNext", "Frappe", "URY", "<b>"):
                        self.assertNotIn(forbidden, out)
                    for secret in secrets:
                        self.assertNotIn(secret, out)
                    if blind:
                        self.assertIn("manager", out.lower())

    # What ERPNext stores in POS Closing Entry.error_message, and what a manager needs from it.
    STOCK_SHORTAGES = (
        (
            "stock_ledger",
            "erpnext.stock.stock_ledger.NegativeStockError: -2.0 units of Item BEER-SECRET-99 "
            "needed in Warehouse Bar-Secret to complete this transaction.",
            ("BEER-SECRET-99", "Bar-Secret", "2.0"),
        ),
        (
            "stock_ledger_links_and_later_voucher",
            '<strong>1.5</strong> units of <a href="/desk/item/SODA-1" style="font-weight: bold;">'
            'Item SODA-1: Soda (330 ml)</a> needed in <a href="/desk/warehouse/Bar%20-%20T" '
            'style="font-weight: bold;">Warehouse Bar - T</a> on 2026-12-01 21:14:00 for '
            '<a href="/desk/sales-invoice/SINV-99" style="font-weight: bold;">Sales Invoice Guest-Secret</a> '
            "to complete this transaction. As <strong>4.0</strong> units are reserved for other sales "
            "orders, you are allowed to consume only <strong>3.0</strong> units.",
            ("1.5 units of Item SODA-1: Soda (330 ml) needed in Warehouse Bar - T to complete this transaction.",),
        ),
        (
            "several_items",
            "<strong>3.0</strong> units of <a>Item Gin</a> needed in <a>Warehouse Bar - T</a> to complete this "
            "transaction.\n\n<strong>7.0</strong> units of <a>Item Flour</a> needed in "
            "<a>Warehouse Kitchen - T</a> to complete this transaction.",
            ("Gin", "Bar - T", "3.0", "Flour", "Kitchen - T", "7.0"),
        ),
        (
            "json_and_traceback",
            json.dumps([json.dumps({"message": (
                "Traceback (most recent call last):\n"
                '  File "apps/erpnext/erpnext/stock/stock_ledger.py", line 1, in raise_exceptions\n'
                "    raise NegativeStockError(Guest-Secret)\n"
                "erpnext.stock.stock_ledger.NegativeStockError: 2.0 units of Item Soda needed in "
                "Warehouse Bar - T to complete this transaction.")})]),
            ("Soda", "Bar - T", "2.0"),
        ),
    )

    def test_stock_shortage_tells_a_manager_item_store_and_quantity_but_not_a_blind_cashier(self):
        for label, raw, details in self.STOCK_SHORTAGES:
            for blind in (False, True):
                with self.subTest(label=label, blind=blind):
                    out = self.tc._classify_consolidation_error(raw, blind=blind)
                    self.assertTrue((out or "").startswith("[POS-CLOSE-INSUFFICIENT-STOCK] "), out)
                    for detail in details:
                        (self.assertNotIn if blind else self.assertIn)(detail, out)
                    for forbidden in ("Traceback", ".py", "File ", "NegativeStockError", "ERPNext", "erpnext", "Frappe",
                                      "URY", "<", "/desk/", "Guest-Secret", "SINV-99", "2026-12-01", "21:14"):
                        self.assertNotIn(forbidden, out)
                    if blind:
                        self.assertIn("manager", out.lower())

    def test_failed_closing_shows_the_shortage_only_to_those_who_may_read_it(self):
        raw = ("<strong>2.0</strong> units of <a>Item Soda</a> needed in <a>Warehouse Bar - T</a> "
               "to complete this transaction.")
        self.assertRegex(self.tc._blind_safe_close_error(raw, blind=False), r"2\.0.*Soda.*Bar - T")
        masked = self.tc._blind_safe_close_error(raw, blind=True)
        self.assertTrue(masked.startswith("[POS-CLOSE-INSUFFICIENT-STOCK] "), masked)
        for secret in ("Soda", "Bar - T", "2.0"):
            self.assertNotIn(secret, masked)

    def test_classify_consolidation_error_honors_custom_prefix_and_returns_none_for_unknown(self):
        self.frappe.conf["ury_message_code_prefix"] = "MAX"
        out = self.tc._classify_consolidation_error(
            "At least one mode of payment is required for POS invoice.", blind=False
        )
        self.assertTrue(out.startswith("[MAX-CLOSE-UNPAID-CONSOLIDATION] "))
        self.assertIsNone(self.tc._classify_consolidation_error("Worker unavailable", blind=False))
        self.assertIsNone(
            self.tc._classify_consolidation_error("Expected UGX-98765 ACC-SINV-2026-00034 993750", blind=True)
        )

    def test_sync_close_failure_translates_error_preserves_audit_log_and_hides_blind_details(self):
        raw_error = (
            "Traceback (most recent call last):\n"
            '  File "sales_invoice.py", line 636\n'
            "ValidationError: At least one mode of payment is required for POS invoice. (UGX 71,543 Mr Placeholder)"
        )
        for blind in (False, True):
            with self.subTest(blind=blind):
                self.cs.closings.clear()
                self.frappe.log_error.reset_mock()
                self.store.profiles["Main Till"]["custom_blind_cash_count"] = int(blind)
                self.frappe.local = SimpleNamespace(message_log=[])
                self.frappe.clear_messages = self.frappe.local.message_log.clear

                def fail_submit(doc):
                    doc.flags.pos_posting_started = True
                    self.frappe.local.message_log.append({"message": raw_error})
                    raise ValueError(raw_error)

                with patch.object(ClosingFakeDoc, "submit", autospec=True, side_effect=fail_submit):
                    with self.assertRaisesRegex(Refused, r"^\[POS-CLOSE-UNPAID-CONSOLIDATION\] ") as err:
                        self.tc.close_till_with_controls(
                            "Main Till",
                            "OPEN-MAIN-1",
                            [{"mode_of_payment": "Cash", "closing_amount": 150000}],
                        )

                msg = str(err.exception)
                for secret in ("Traceback", "sales_invoice.py", "71,543", "Mr Placeholder"):
                    self.assertNotIn(secret, msg)
                self.assertEqual(self.frappe.local.message_log, [])
                # Full server-side audit log must preserve the raw failure detail
                self.frappe.log_error.assert_called_once()
                logged = str(self.frappe.log_error.call_args)
                self.assertIn("At least one mode of payment is required", logged)

    def test_existing_failed_closing_and_retry_translate_raw_erpnext_error_blind_safely(self):
        closing = ClosingFakeDoc(
            dict(
                name="CLOSE-ERR-1",
                pos_opening_entry="OPEN-MAIN-1",
                docstatus=1,
                status="Failed",
                owner=self.store.current_user,
                error_message="Credit limit has been crossed for customer Mr Placeholder (71,543 / 50,000)",
                grand_total=71543,
                pos_invoices=[Row()],
                sales_invoices=[],
                payment_reconciliation=[Row(mode_of_payment="Cash", closing_amount=150000, expected_amount=150000)],
            ),
            self.store,
            self.cs,
        )
        self.cs.closings[closing.name] = closing

        for blind in (False, True):
            with self.subTest(blind=blind):
                self.store.profiles["Main Till"]["custom_blind_cash_count"] = int(blind)
                preview_closing = self.tc.get_till_close_preview("Main Till", "OPEN-MAIN-1")["existing_closing"]
                status_closing = self.tc.get_till_close_status("OPEN-MAIN-1")["existing_closing"]
                for payload in (preview_closing, status_closing):
                    self.assertTrue(payload["error_message"].startswith("[POS-CLOSE-CREDIT-LIMIT] "))
                    for secret in ("Mr Placeholder", "71,543", "50,000"):
                        self.assertNotIn(secret, payload["error_message"])
                # Stored audit error_message in DB remains intact
                self.assertIn("Mr Placeholder", closing.error_message)

        # Retry failure also translates and logs full raw detail
        self.frappe.log_error.reset_mock()
        self.store.profiles["Main Till"]["custom_blind_cash_count"] = 1
        with patch.object(
            ClosingFakeDoc,
            "retry",
            side_effect=ValueError("You cannot create or cancel any accounting entries in closed Accounting Period AP-NOV-2026"),
        ):
            with self.assertRaisesRegex(Refused, r"^\[POS-CLOSE-PERIOD-LOCKED\] ") as err:
                self.tc.retry_till_close("OPEN-MAIN-1")
        self.assertNotIn("AP-NOV-2026", str(err.exception))
        self.frappe.log_error.assert_called_once()
        self.assertIn("AP-NOV-2026", str(self.frappe.log_error.call_args))

    def test_blind_validation_codes_admit_all_non_sensitive_consolidation_codes(self):
        expected_codes = {
            "CLOSE-FOREIGN-RECEIVABLE",
            "CLOSE-CHANGE-ACCOUNT",
            "CLOSE-PERIOD-LOCKED",
            "CLOSE-MOP-ACCOUNT",
            "CLOSE-UNPAID-CONSOLIDATION",
            "CLOSE-INSUFFICIENT-STOCK",
            "CLOSE-CREDIT-LIMIT",
        }
        self.assertTrue(expected_codes.issubset(self.tc._BLIND_VALIDATION_CODES))
        for code in sorted(expected_codes):
            with self.subTest(code=code):
                masked = self.tc._blind_validation_failure(
                    Refused(f"[POS-{code}] Customer Mr Placeholder UGX 71,543 INV-SECRET-1")
                )
                self.assertTrue(masked.startswith(f"[POS-{code}] "))
                for secret in ("Mr Placeholder", "71,543", "INV-SECRET-1"):
                    self.assertNotIn(secret, masked)

    def test_blind_entry_read_permissions_payload_classifies_error_without_leaking_secrets(self):
        native = sys.modules["erpnext.accounts.doctype.pos_closing_entry.pos_closing_entry"]
        native.POSClosingEntry = FakeDoc
        merge_module = ModuleType("erpnext.accounts.doctype.pos_invoice_merge_log")
        merge_module.pos_invoice_merge_log = MagicMock()
        with patch.dict(sys.modules, {merge_module.__name__: merge_module}):
            spec = importlib.util.spec_from_file_location("desk_closing_pr3", CLOSING_ENTRY_PY)
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)

        doc = Row(
            doctype="POS Closing Entry",
            name="CLOSE-BLIND-1",
            status="Failed",
            pos_profile="Main Till",
            grand_total=71543,
            error_message="Credit limit has been crossed for customer Mr Placeholder (71,543)",
        )
        masked = mod._blind_entry_payload(doc)
        self.assertTrue(masked["error_message"].startswith("[POS-CLOSE-CREDIT-LIMIT] "))
        self.assertIn("manager", masked["error_message"].lower())
        self.assertNotIn("Mr Placeholder", json.dumps(masked))
        self.assertNotIn("71,543", json.dumps(masked))
        self.assertNotIn("71543", json.dumps(masked))


if __name__ == "__main__":
    unittest.main()
