"""Site-less tests for Reopen / Adjust Closed Check (B5a Slice 3, Matrix row 10) and schema patch.

Covers:
- Simphony Opt 67 (`adjust_closed_check`): wrong tender or tip adjustment only, items strictly
  immutable, total must match, reversal return + submitted replacement check (`custom_reopened_from`).
- Simphony Opt 68 / SAP CCO FP17 (`reopen_closed_check`): reversal return + open Draft replacement
  check (`docstatus=0`, `invoice_printed=0`, tenders cleared, table restored ONLY if free).
- Hard limits for both: same business day only, shift still open, not consolidated, not already
  returned, same outlet, not offline, not fiscalised unless `credit_and_rebill=1` explicitly
  confirmed and bound into manager approval claim (with EFRIS credit note reason code).
- Full before/after audit snapshot written to `POS Authorisation Log` and server `Comment` on
  original and replacement checks.
- Custom field schema declarations, JSON fixture validity, and idempotent seed-safe patch.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import sys
import unittest
from datetime import date, datetime, time, timedelta
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import MagicMock, patch

from ury.ury.tests.transaction_callbacks import install_transaction_callbacks

ROOT = Path(__file__).resolve().parents[2]


class Doc:
    def __init__(self, initial=None, **kwargs):
        data = {}
        if isinstance(initial, Doc):
            data.update(initial._d)
        elif isinstance(initial, dict):
            data.update(initial)
        data.update(kwargs)
        object.__setattr__(self, "_d", data)
        object.__setattr__(self, "flags", SimpleNamespace())

    def __getattr__(self, name):
        d = object.__getattribute__(self, "_d")
        if name in d:
            return d[name]
        raise AttributeError(name)

    def __setattr__(self, name, value):
        if name in ("_d", "flags"):
            object.__setattr__(self, name, value)
        else:
            object.__getattribute__(self, "_d")[name] = value

    def __getitem__(self, key):
        return self._d[key]

    def __setitem__(self, key, value):
        self._d[key] = value

    def __contains__(self, key):
        return key in self._d

    def get(self, key, default=None):
        return self._d.get(key, default)

    def setdefault(self, key, default=None):
        return self._d.setdefault(key, default)

    def append(self, field, row):
        self._d.setdefault(field, []).append(Doc(row) if isinstance(row, dict) else row)
        return self._d[field][-1]

    def as_dict(self):
        return dict(self._d)

    def is_new(self):
        return not bool(self._d.get("name")) or bool(self._d.get("_is_new"))


def _canonical_hash(claim):
    raw = json.dumps(claim or {}, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


class ContractOverrideStub(ModuleType):
    def __init__(self, harness):
        super().__init__("ury.ury_pos.override")
        self._h = harness
        self._tokens = {}

    def is_policy_active(self, company):
        return bool(company and any(r.get("company") == company for r in self._h.privilege_rules))

    def list_reasons(self, privilege=None):
        out = []
        for row in sorted(self._h.reasons, key=lambda r: (int(r.get("sort_order") or 0), r.get("code") or "")):
            if int(row.get("disabled") or 0):
                continue
            targets = [p.strip() for p in (row.get("applies_to") or "").replace(",", "\n").splitlines() if p.strip()]
            if privilege and targets and privilege not in targets:
                continue
            out.append({
                "code": row["code"],
                "description": row["description"],
                "requires_note": int(row.get("requires_note") or 0),
                "applies_to": targets,
            })
        return out

    def may_perform(self, user, pos_profile, privilege, percent=None, amount=None, privilege_group=0):
        profile = self._h.profiles.get(pos_profile)
        if not profile:
            return False
        roles = set(self._h.user_roles.get(user, []))
        for r in self._h.privilege_rules:
            if r.get("company") != profile.get("company") or r.get("privilege") != privilege:
                continue
            if r.get("pos_profile") and r.get("pos_profile") != pos_profile:
                continue
            if r.get("role") in roles and int(r.get("may_perform") or 0) == 1:
                return True
        return False

    def mint_token(self, requester, approver, pos_profile, privilege, reference_name, claim, *, expired=False):
        if requester == approver:
            self._h.frappe.throw("Self-approval is not allowed. [POS-AUTH-SELF]", self._h.frappe.PermissionError)
        tok = f"TOK-{len(self._tokens) + 1}"
        self._tokens[tok] = {
            "requester": requester,
            "approver": approver,
            "pos_profile": pos_profile,
            "privilege": privilege,
            "reference_name": reference_name,
            "claim_hash": _canonical_hash(claim),
            "consumed": False,
            "expired": bool(expired),
        }
        return tok

    def expire_token(self, token):
        if token in self._tokens:
            self._tokens[token]["expired"] = True

    def validate_token(self, token, privilege, pos_profile, reference_name, claim, *, approval_amount=None, reference_doctype="POS Invoice"):
        entry = self._tokens.get(token)
        if not entry or entry["consumed"] or entry.get("expired"):
            self._h.frappe.throw("Approval expired or already used. [POS-AUTH-EXPIRED]", self._h.frappe.ValidationError)
        if entry["requester"] != self._h.frappe.session.user:
            self._h.frappe.throw("Approval requester mismatch. [POS-AUTH-CHANGED]", self._h.frappe.ValidationError)
        if (
            entry["privilege"] != privilege
            or entry["pos_profile"] != pos_profile
            or entry["reference_name"] != reference_name
            or entry["claim_hash"] != _canonical_hash(claim)
        ):
            self._h.frappe.throw("Action changed after manager approval. [POS-AUTH-CHANGED]", self._h.frappe.ValidationError)
        return SimpleNamespace(approver=entry["approver"], requester=entry["requester"], claim=claim)

    def consume(self, token, privilege, pos_profile, reference_name, claim, *, approval_amount=None, reference_doctype="POS Invoice"):
        res = self.validate_token(
            token, privilege, pos_profile, reference_name, claim,
            approval_amount=approval_amount, reference_doctype=reference_doctype,
        )
        entry = self._tokens[token]
        entry["consumed"] = True
        self._h.auth_logs.append(Doc(
            doctype="POS Authorisation Log",
            requester=entry["requester"],
            approver=entry["approver"],
            privilege=privilege,
            pos_profile=pos_profile,
            reference_name=reference_name,
            claim_values=json.dumps(claim, sort_keys=True),
            outcome="Consumed",
        ))
        return res

    def require(self, privilege, pos_profile, reference_name, claim, *, token=None, percent=None, amount=None, privilege_group=0):
        if token:
            return self.consume(token, privilege, pos_profile, reference_name, claim)
        if self.may_perform(self._h.frappe.session.user, pos_profile, privilege, percent=percent, amount=amount, privilege_group=privilege_group):
            return None
        self._h.frappe.throw("Manager approval required. [POS-AUTH-REQUIRED]", self._h.frappe.PermissionError)

    def mark_verified_approval(self, doc, privilege, approval=None):
        setattr(doc.flags, f"pos_override_verified_{privilege}", SimpleNamespace(
            privilege=privilege,
            docname=str(getattr(doc, "name", "") or ""),
            approver=getattr(approval, "approver", None) if approval else None,
        ))

    def has_verified_approval(self, doc, privilege):
        proof = getattr(doc.flags, f"pos_override_verified_{privilege}", None)
        return bool(proof and proof.privilege == privilege)


class ReopenHarness:
    def __init__(self):
        self.user_roles = {
            "cashier@example.test": ["URY Cashier"],
            "manager@example.test": ["URY Manager", "URY Cashier"],
            "manager2@example.test": ["URY Manager", "URY Cashier"],
            "other_branch_mgr@example.test": ["URY Manager"],
            "Administrator": ["System Manager", "URY Admin"],
        }
        self.user_branch = {
            "cashier@example.test": "Branch A",
            "manager@example.test": "Branch A",
            "manager2@example.test": "Branch A",
            "other_branch_mgr@example.test": "Branch B",
            "Administrator": "Branch A",
        }
        self.profiles = {
            "Till A": Doc(
                name="Till A",
                company="Hotel Co",
                currency="UGX",
                branch="Branch A",
                customer="Walk-in",
                disabled=0,
                allow_partial_payment=0,
                applicable_for_users=[],
                role_allowed_for_billing=[],
                custom_order_type_customers=[],
                warehouse="Kitchen - HC",
                cost_center="Restaurant - HC",
                selling_price_list="Standard Selling",
                payments=[
                    Doc(mode_of_payment="Cash", default=1),
                    Doc(mode_of_payment="Card", default=0),
                    Doc(mode_of_payment="Mobile Money", default=0),
                ],
            ),
        }
        self.mops = {
            "Cash": Doc(name="Cash", type="Cash"),
            "Card": Doc(name="Card", type="Bank"),
            "Mobile Money": Doc(name="Mobile Money", type="Phone"),
            "Room Charge": Doc(name="Room Charge", type="General"),
        }
        self.companies = {
            "Hotel Co": Doc(
                name="Hotel Co",
                default_currency="UGX",
                custom_guest_ledger_clearing="Guest Ledger Clearing - HC",
            ),
        }
        self.mop_accounts = {
            ("Room Charge", "Hotel Co"): Doc(
                default_account="Guest Ledger Clearing - HC",
                custom_fx_vault_account=None,
            ),
        }
        self.rooms = {}
        self.reservations = {}
        self.room_verifiers = {}
        self.folio_doctype_exists = True
        self.folio_write_allowed = True
        self.folio_doc_write_denied = set()
        self.customers = {}
        self.customer_credit_limits = {}
        self.customer_gl_outstanding = {}
        self.customer_blocked = set()
        self.customer_overdue = {}
        self.customer_read_denied = set()
        self.accounts_settings = {"enable_overdue_billing_threshold": 0}
        self.naming_series_options = "ACC-PSINV-.YYYY.-\nTHI"
        self.locked_customers = []
        self.op_log = []
        self.on_insert_invoice = None
        self.tables = {
            "T1": Doc(name="T1", occupied=0),
            "T2": Doc(name="T2", occupied=1),
        }
        self.branches = {
            "Branch A": Doc(name="Branch A", custom_property=None),
            "Branch B": Doc(name="Branch B", custom_property=None),
        }
        self.properties = {}
        self.night_audits = []
        self.open_shifts = {"Till A": "POS-OPEN-1"}
        self.opening_entries = []
        self.privilege_rules = [
            Doc(company="Hotel Co", pos_profile="", privilege=p, role="URY Manager", may_perform=1, may_authorise=1, requires_reason=1)
            for p in ("reopen_check", "adjust_closed_check", "return")
        ]
        self.reasons = [
            Doc(code="REOPEN-TENDER", description="Wrong payment method", applies_to="reopen_check\nadjust_closed_check", requires_note=0, sort_order=70, disabled=0),
            Doc(code="REOPEN-SPLIT", description="Guest requested split or correction", applies_to="reopen_check\nadjust_closed_check", requires_note=0, sort_order=80, disabled=0),
            Doc(code="OTHER", description="Other", applies_to="", requires_note=1, sort_order=999, disabled=0),
        ]
        self.invoices = {}
        self.closing_entries = []
        self.merge_logs = []
        self.auth_logs = []
        self.comments = []
        self.custom_fields_present = {
            ("POS Invoice", "custom_reopened_from"),
            ("POS Invoice", "custom_return_approver"),
            ("POS Invoice", "cancel_reason"),
            ("POS Invoice", "efris_creditnote_reasoncode"),
            ("POS Invoice", "efris_creditnote_reason"),
            ("POS Invoice", "efris_irn"),
            ("POS Invoice", "efris_status"),
            ("POS Invoice", "custom_charged_tip"),
            ("POS Invoice", "custom_tip_server"),
            ("POS Invoice", "custom_business_date"),
            ("POS Invoice", "restaurant"),
            ("POS Opening Entry", "custom_business_date"),
            ("POS Opening Entry", "custom_business_date_rolled_from"),
            ("POS Profile", "custom_business_day_start"),
            ("Branch", "custom_property"),
            ("Property", "business_date"),
            ("Property", "company"),
            ("Night Audit Run", "finished_at"),
            ("Company", "custom_guest_ledger_clearing"),
            ("POS Invoice", "custom_room_charge_stay"),
            ("POS Invoice", "custom_override_approver"),
            ("POS Invoice", "custom_override_reason"),
            ("URY Table", "custom_kamra_room"),
        }
        self.frappe = self._build_frappe()
        self.override = ContractOverrideStub(self)

    def set_open_shifts(self, entries):
        self.opening_entries = []
        self.open_shifts.clear()
        for raw in entries:
            entry = Doc(raw) if isinstance(raw, dict) else raw
            entry.setdefault("user", "cashier@example.test")
            self.opening_entries.append(entry)
            if entry.get("status", "Open") == "Open" and int(entry.get("docstatus", 1)) == 1:
                self.open_shifts[entry["pos_profile"]] = entry["name"]

    def configure_hotel(self, business_date, *, prop_name="Hotel A", branch="Branch A", cutoff=None):
        self.branches[branch].custom_property = prop_name
        self.properties[prop_name] = Doc(name=prop_name, business_date=business_date, company="Hotel Co")
        self.profiles["Till A"].custom_business_day_start = cutoff

    def configure_cutoff(self, cutoff, *, profile="Till A", branch="Branch A"):
        self.branches[branch].custom_property = None
        self.properties.clear()
        self.night_audits.clear()
        self.profiles[profile].custom_business_day_start = cutoff

    def configure_unconfigured(self, *, profile="Till A", branch="Branch A"):
        self.branches[branch].custom_property = None
        self.properties.clear()
        self.night_audits.clear()
        self.profiles[profile].custom_business_day_start = None

    def add_closed_check(
        self,
        name="POS-INV-1",
        *,
        posting_date="2026-11-24",
        posting_time="10:00:00",
        custom_business_date=None,
        branch="Branch A",
        table="T1",
        waiter="cashier@example.test",
        cashier="cashier@example.test",
        owner="cashier@example.test",
        customer="Walk-in",
        customer_name=None,
        currency="UGX",
        conversion_rate=None,
        payments=None,
        tip_amount=0.0,
        efris_irn=None,
        efris_status="",
        consolidated_invoice=None,
        status="Paid",
        docstatus=1,
        grand_total=None,
        outstanding_amount=None,
        room_number=None,
        custom_room_charge_stay=None,
        naming_series=None,
        restaurant=None,
    ):
        if grand_total is not None:
            grand = float(grand_total)
            items = [
                Doc(name="ROW-1", item_code="STEAK", item_name="Steak", qty=1.0, rate=grand, amount=grand, uom="Nos", warehouse="Kitchen - HC", income_account="Sales - HC", cost_center="Restaurant - HC", ury_held=0),
            ]
        else:
            items = [
                Doc(name="ROW-1", item_code="STEAK", item_name="Steak", qty=1.0, rate=35000.0, amount=35000.0, uom="Nos", warehouse="Kitchen - HC", income_account="Sales - HC", cost_center="Restaurant - HC", ury_held=0),
                Doc(name="ROW-2", item_code="BEER", item_name="Beer", qty=1.0, rate=15000.0, amount=15000.0, uom="Nos", warehouse="Kitchen - HC", income_account="Sales - HC", cost_center="Restaurant - HC", ury_held=0),
            ]
            grand = 50000.0
        raw_payments = payments if payments is not None else [{"mode_of_payment": "Cash", "amount": grand + float(tip_amount)}]
        pay_docs = [Doc(p) for p in raw_payments]
        paid = sum(float(p.amount) for p in pay_docs)
        eff_outstanding = float(outstanding_amount) if outstanding_amount is not None else max(0.0, grand - paid)
        inv = Doc(
            doctype="POS Invoice",
            name=name,
            company="Hotel Co",
            currency=currency,
            pos_profile="Till A",
            branch=branch,
            customer=customer,
            customer_name=customer_name or customer,
            order_type="Dine In",
            selling_price_list="Standard Selling",
            posting_date=posting_date,
            posting_time=posting_time,
            waiter=waiter,
            cashier=cashier,
            owner=owner,
            docstatus=docstatus,
            status=status,
            is_return=0,
            return_against=None,
            invoice_printed=1,
            restaurant_table=table,
            consolidated_invoice=consolidated_invoice,
            custom_merged_pos_invoice=None,
            efris_irn=efris_irn,
            efris_status=efris_status,
            total=grand,
            net_total=grand,
            discount_amount=0.0,
            total_taxes_and_charges=0.0,
            grand_total=grand,
            rounded_total=grand,
            tip_amount=float(tip_amount),
            paid_amount=paid,
            change_amount=0.0,
            outstanding_amount=eff_outstanding,
            items=items,
            taxes=[],
            payments=pay_docs,
        )
        if conversion_rate is not None:
            inv.conversion_rate = float(conversion_rate)
        if custom_business_date is not None:
            inv.custom_business_date = custom_business_date
        if room_number is not None:
            inv.room_number = room_number
        if custom_room_charge_stay is not None:
            inv.custom_room_charge_stay = custom_room_charge_stay
        if naming_series is not None:
            inv.naming_series = naming_series
        if restaurant is not None:
            inv.restaurant = restaurant
        inv.add_comment = lambda ctype, text: self.comments.append({"invoice": inv.name, "type": ctype, "text": text})
        self.invoices[name] = inv
        return inv

    def _build_frappe(self):
        h = self
        fw = ModuleType("frappe")
        fw.ValidationError = type("ValidationError", (Exception,), {})
        fw.PermissionError = type("PermissionError", (Exception,), {})
        fw.DoesNotExistError = type("DoesNotExistError", (Exception,), {})
        fw._ = lambda msg: msg
        fw.whitelist = lambda *a, **kw: (lambda fn: fn)
        fw.session = SimpleNamespace(user="manager2@example.test")
        fw.flags = SimpleNamespace()

        def _throw(msg, exc=None, **kw):
            raise (exc or fw.ValidationError)(msg)

        fw.throw = _throw
        fw.get_roles = lambda user=None: list(h.user_roles.get(user or fw.session.user, []))

        def _has_permission(dt, perm="read", doc=None, user=None):
            if dt == "Folio" and perm == "write":
                if not h.folio_write_allowed:
                    return False
                if doc is not None and str(doc) in h.folio_doc_write_denied:
                    return False
            if dt == "Customer" and perm == "read":
                if "*" in h.customer_read_denied or (doc is not None and str(doc) in h.customer_read_denied):
                    return False
            return True

        fw.has_permission = _has_permission
        fw.get_installed_apps = lambda: []

        def _get_attr(method_path):
            if method_path in h.room_verifiers:
                return h.room_verifiers[method_path]
            raise ImportError(f"Unknown method: {method_path}")

        fw.get_attr = _get_attr

        def _get_meta(dt):
            m = MagicMock()
            m.has_field = lambda fn: (dt, fn) in h.custom_fields_present
            m.get_field = lambda fn: (
                SimpleNamespace(options=h.naming_series_options)
                if (dt == "POS Invoice" and fn == "naming_series" and h.naming_series_options is not None)
                else None
            )
            return m

        fw.get_meta = _get_meta

        def _table_exists(dt):
            return dt in (
                "POS Reason", "POS Privilege Rule", "POS Authorisation Log",
                "POS Invoice", "POS Opening Entry", "POS Closing Entry",
                "POS Closing Entry Detail", "POS Invoice Merge Log",
                "POS Invoice Reference", "URY Table", "E Invoice",
            )

        def _exists(dt, filt=None):
            if dt == "DocType":
                if filt == "Property":
                    return bool(h.properties)
                if filt == "Night Audit Run":
                    return True
                if filt == "Folio":
                    return bool(h.folio_doctype_exists)
                if filt == "Reservation":
                    return bool(h.reservations)
                return _table_exists(filt)
            if dt == "POS Invoice":
                return filt if isinstance(filt, str) and filt in h.invoices else None
            if dt == "POS Profile":
                return filt if isinstance(filt, str) and filt in h.profiles else None
            if dt == "POS Opening Entry":
                if isinstance(filt, dict):
                    if h.opening_entries:
                        for entry in h.opening_entries:
                            if all(entry.get(k) == v for k, v in filt.items()):
                                return entry.name
                        return None
                    prof = filt.get("pos_profile")
                    if prof in h.open_shifts and filt.get("status") == "Open" and filt.get("docstatus") == 1:
                        return h.open_shifts[prof]
                return None
            if dt == "URY Table":
                return filt if isinstance(filt, str) and filt in h.tables else None
            return None

        def _get_value(dt, filters=None, fieldname=None, as_dict=False, **kw):
            if dt == "POS Profile" and isinstance(filters, str):
                p = h.profiles.get(filters)
                return p.get(fieldname) if p and isinstance(fieldname, str) else p
            if dt == "Branch" and isinstance(filters, str):
                b = h.branches.get(filters)
                return b.get(fieldname) if b and isinstance(fieldname, str) else b
            if dt == "Property" and isinstance(filters, str):
                prop = h.properties.get(filters)
                return prop.get(fieldname) if prop and isinstance(fieldname, str) else prop
            if dt == "Night Audit Run" and isinstance(filters, dict):
                statuses = filters.get("status")
                allowed = statuses[1] if isinstance(statuses, (list, tuple)) and len(statuses) == 2 else [statuses]
                for row in h.night_audits:
                    if (
                        row.get("property") == filters.get("property")
                        and str(row.get("business_date")) == str(filters.get("business_date"))
                        and row.get("status") in allowed
                    ):
                        return row
                return None
            if dt == "Company" and isinstance(filters, str):
                c = h.companies.get(filters)
                if not c:
                    return None
                if isinstance(fieldname, list):
                    return {f: c.get(f) for f in fieldname} if as_dict else tuple(c.get(f) for f in fieldname)
                return c.get(fieldname) if isinstance(fieldname, str) else c
            if dt == "Mode of Payment" and isinstance(filters, str):
                m = h.mops.get(filters)
                if not m:
                    return None
                if isinstance(fieldname, list):
                    return {f: m.get(f) for f in fieldname} if as_dict else tuple(m.get(f) for f in fieldname)
                return m.get(fieldname) if isinstance(fieldname, str) else m
            if dt == "Mode of Payment Account" and isinstance(filters, dict):
                acct = h.mop_accounts.get((filters.get("parent"), filters.get("company")))
                if not acct:
                    return None
                if isinstance(fieldname, list):
                    return {f: acct.get(f) for f in fieldname} if as_dict else tuple(acct.get(f) for f in fieldname)
                return acct.get(fieldname) if isinstance(fieldname, str) else acct
            if dt == "Room" and isinstance(filters, str):
                r = h.rooms.get(filters)
                return r.get(fieldname) if r and isinstance(fieldname, str) else r
            if dt == "Reservation" and isinstance(filters, str):
                res = h.reservations.get(filters)
                return res.get(fieldname) if res and isinstance(fieldname, str) else res
            if dt == "URY Table" and isinstance(filters, str):
                t = h.tables.get(filters)
                return t.get(fieldname) if t and isinstance(fieldname, str) else None
            if dt == "Customer" and isinstance(filters, str):
                cust = h.customers.get(filters)
                if not cust:
                    return None
                if isinstance(fieldname, list):
                    return {f: cust.get(f) for f in fieldname} if as_dict else tuple(cust.get(f) for f in fieldname)
                return cust.get(fieldname) if isinstance(fieldname, str) else cust
            if dt == "Customer Credit Limit" and isinstance(filters, dict):
                key = (filters.get("parenttype"), filters.get("parent"), filters.get("company"))
                val = h.customer_credit_limits.get(key, 0.0)
                if filters.get("credit_limit") == [">", 0] and float(val or 0) <= 0:
                    return None
                return val
            if dt == "E Invoice":
                return None
            return None

        def _set_value(dt, name, field, value, **kw):
            if dt == "URY Table" and name in h.tables:
                h.tables[name][field] = value

        def _get_all(dt, filters=None, fields=None, pluck=None, order_by=None, **kw):
            if dt == "POS Invoice":
                out = []
                for inv in h.invoices.values():
                    if isinstance(filters, dict) and not all(inv.get(k) == v for k, v in filters.items()):
                        continue
                    out.append(inv.get(pluck) if pluck else inv)
                return out
            if dt == "POS Opening Entry":
                if h.opening_entries:
                    source = list(h.opening_entries)
                else:
                    source = [
                        Doc(
                            name=name,
                            pos_profile=prof,
                            user="cashier@example.test",
                            period_start_date="2026-11-24 07:00:00",
                            posting_date="2026-11-24",
                            custom_business_date="2026-11-24",
                            docstatus=1,
                            status="Open",
                        )
                        for prof, name in h.open_shifts.items()
                    ]
                out = [
                    entry for entry in source
                    if not isinstance(filters, dict) or all(entry.get(k) == v for k, v in filters.items())
                ]
                if order_by and "period_start_date" in order_by:
                    out.sort(key=lambda e: str(e.get("period_start_date") or ""), reverse="desc" in order_by.lower())
                return [entry.get(pluck) if pluck else entry for entry in out]
            if dt == "Property":
                out = [
                    prop for prop in h.properties.values()
                    if not isinstance(filters, dict) or all(prop.get(k) == v for k, v in filters.items())
                ]
                return [prop.get(pluck) if pluck else prop for prop in out]
            if dt == "POS Reason":
                return [r for r in h.reasons if int(r.get("disabled") or 0) == 0]
            return []

        def _sql(query, params=None, as_dict=False):
            q = " ".join(str(query).lower().split())
            orig_name = params[0] if isinstance(params, (list, tuple)) else params
            if "from `tabcustomer`" in q and "for update" in q:
                cust_name = orig_name
                h.locked_customers.append(cust_name)
                cust = h.customers.get(cust_name)
                if cust is not None:
                    return [(cust.name, int(cust.get("disabled") or 0))]
                return []
            if "from `tabpos invoice`" in q and "outstanding_amount" in q and "is_return = 1" in q:
                cust_name, comp_name, exclude_name = params
                total = 0.0
                for inv in h.invoices.values():
                    if (
                        inv.get("customer") == cust_name
                        and inv.get("company") == comp_name
                        and int(inv.get("docstatus") or 0) == 1
                        and not (inv.get("consolidated_invoice") or "")
                        and inv.get("status") != "Consolidated"
                        and inv.get("name") != exclude_name
                    ):
                        conv = float(inv.get("conversion_rate") or 1.0)
                        if int(inv.get("is_return") or 0) == 1:
                            gt = float(inv.get("rounded_total") or inv.get("grand_total") or 0.0)
                            pa = float(inv.get("paid_amount") or 0.0)
                            total += min(0.0, gt - pa) * conv
                        else:
                            total += float(inv.get("outstanding_amount") or 0.0) * conv
                return [(total,)]
            if "from `tabpos invoice`" in q and "return_against" in q:
                matches = [
                    inv for inv in h.invoices.values()
                    if inv.get("return_against") == orig_name
                    and int(inv.get("is_return") or 0) == 1
                    and int(inv.get("docstatus") or 0) == 1
                ]
                return [(m.name,) for m in matches]
            if "tabpos closing entry" in q:
                rows = [ce["name"] for ce in h.closing_entries if ce.get("docstatus") == 1 and orig_name in ce.get("invoices", [])]
                return [(r,) for r in rows]
            if "tabpos invoice merge log" in q:
                rows = [ml["name"] for ml in h.merge_logs if ml.get("docstatus") == 1 and orig_name in ml.get("invoices", [])]
                return [(r,) for r in rows]
            return []

        def _wrap_inv(d):
            d._is_new = True
            d.docstatus = 0
            d.setdefault("items", [])
            d.setdefault("taxes", [])
            d.setdefault("payments", [])

            def _insert(ignore_permissions=False):
                if callable(h.on_insert_invoice):
                    h.on_insert_invoice(d)
                kind = "rev" if int(d.get("is_return") or 0) == 1 else "rep"
                prefix = "POS-REV-" if kind == "rev" else "POS-REP-"
                d.name = d.get("name") or f"{prefix}{len(h.invoices) + 1}"
                d._is_new = False
                gross = sum(float(r.qty) * float(r.rate) for r in d.items)
                disc = float(d.get("discount_amount") or 0)
                excl = sum(float(t.get("tax_amount") or 0) for t in d.taxes if int(t.get("included_in_print_rate") or 0) == 0)
                d.total = gross
                d.net_total = gross - disc
                d.total_taxes_and_charges = excl
                d.grand_total = d.net_total + excl
                d.rounded_total = d.grand_total
                d.paid_amount = sum(float(p.amount) for p in d.payments)
                d.outstanding_amount = max(0.0, d.grand_total - d.paid_amount) if kind != "rev" else 0.0
                d.add_comment = lambda ctype, text: h.comments.append({"invoice": d.name, "type": ctype, "text": text})
                h.invoices[d.name] = d
                h.op_log.append(("insert", kind, d.name))
                return d

            def _submit():
                kind = "rev" if int(d.get("is_return") or 0) == 1 else "rep"
                d.docstatus = 1
                if kind == "rev":
                    d.status = "Return"
                elif d.paid_amount <= 0 and d.grand_total > 0:
                    d.status = "Unpaid"
                else:
                    d.status = "Paid"
                h.op_log.append(("submit", kind, d.name))
                return d

            d.insert = _insert
            d.submit = _submit
            return d

        def _get_doc(dt, name=None, for_update=False):
            if isinstance(dt, dict):
                d = Doc(dt)
                if d.get("doctype") == "POS Authorisation Log":
                    def _ins(ignore_permissions=False):
                        d.name = f"LOG-{len(h.auth_logs) + 1}"
                        h.auth_logs.append(d)
                        return d
                    d.insert = _ins
                    return d
                return _wrap_inv(d)
            if dt == "POS Invoice":
                return h.invoices[name]
            if dt == "POS Profile":
                return h.profiles[name]
            raise fw.DoesNotExistError(f"{dt}:{name}")

        fw.db = SimpleNamespace(
            exists=_exists,
            table_exists=_table_exists,
            get_value=_get_value,
            get_single_value=lambda dt, fn: h.accounts_settings.get(fn) if dt == "Accounts Settings" else None,
            set_value=_set_value,
            sql=_sql,
        )
        fw.get_cached_value = _get_value
        fw.get_doc = _get_doc
        fw.get_cached_doc = _get_doc
        fw.new_doc = lambda dt: _wrap_inv(Doc(doctype=dt))
        fw.get_all = _get_all
        fw.get_precision = lambda *a, **kw: 0
        fw.local = SimpleNamespace()
        install_transaction_callbacks(fw)
        return fw


def _load_module(mod_name: str, rel_path: str):
    spec = importlib.util.spec_from_file_location(mod_name, ROOT / rel_path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = mod
    spec.loader.exec_module(mod)
    return mod


class TestReopenAndAdjustClosedCheck(unittest.TestCase):
    def setUp(self):
        self.h = ReopenHarness()
        self.clock = SimpleNamespace(now=datetime(2026, 11, 24, 14, 0, 0))
        utils = ModuleType("frappe.utils")
        utils.cint = lambda v: int(v or 0)
        utils.flt = lambda v, p=None, rounding_method=None: round(float(v or 0), p) if p is not None else float(v or 0)
        utils.now_datetime = lambda: self.clock.now
        utils.nowdate = lambda: self.clock.now.strftime("%Y-%m-%d")
        utils.nowtime = lambda: self.clock.now.strftime("%H:%M:%S")

        def _get_datetime(val):
            if isinstance(val, datetime):
                return val
            if isinstance(val, date):
                return datetime(val.year, val.month, val.day)
            text = str(val).strip()
            if " " in text:
                d_part, t_part = text.split(" ", 1)
                h_part = t_part.split(":", 1)[0]
                if len(h_part) == 1:
                    t_part = f"0{t_part}"
                text = f"{d_part} {t_part}"
            return datetime.fromisoformat(text)

        def _get_time(val):
            if isinstance(val, time):
                return val
            if isinstance(val, timedelta):
                total = int(val.total_seconds()) % (24 * 3600)
                return time(total // 3600, (total % 3600) // 60, total % 60)
            parts = [int(p) for p in str(val).split(":")]
            while len(parts) < 3:
                parts.append(0)
            return time(parts[0], parts[1], parts[2])

        utils.get_datetime = _get_datetime
        utils.get_time = _get_time
        utils.today = lambda: self.clock.now.strftime("%Y-%m-%d")
        utils.getdate = lambda val=None: (
            val.date() if isinstance(val, datetime) else val if isinstance(val, date)
            else date.fromisoformat(str(val or self.clock.now.strftime("%Y-%m-%d"))[:10])
        )
        utils.add_days = lambda val, days: utils.getdate(val) + timedelta(days=int(days))
        self.h.frappe.utils = utils
        pos_api = ModuleType("ury.ury_pos.api")
        pos_api.getBranch = lambda: self.h.user_branch.get(self.h.frappe.session.user, "Branch A")

        frappe_db_mod = ModuleType("frappe.database.database")
        frappe_db_mod.Database = type("Database", (), {})
        erpnext_cust_mod = ModuleType("erpnext.selling.doctype.customer.customer")
        erpnext_cust_mod.is_customer_blocked = lambda cust: cust in self.h.customer_blocked
        erpnext_cust_mod.get_customer_outstanding = (
            lambda cust, comp, ignore_outstanding_sales_order=True: float(self.h.customer_gl_outstanding.get((cust, comp), 0.0))
        )
        erpnext_cust_mod.get_customer_overdue_amount = (
            lambda cust, comp: float(self.h.customer_overdue.get((cust, comp), (0.0, 0.0))[0])
        )
        erpnext_cust_mod.get_overdue_billing_threshold = (
            lambda cust, comp: float(self.h.customer_overdue.get((cust, comp), (0.0, 0.0))[1])
        )

        self.enterContext(patch.dict(sys.modules, {
            "frappe": self.h.frappe,
            "frappe.utils": utils,
            "frappe.database": ModuleType("frappe.database"),
            "frappe.database.database": frappe_db_mod,
            "erpnext": ModuleType("erpnext"),
            "erpnext.selling": ModuleType("erpnext.selling"),
            "erpnext.selling.doctype": ModuleType("erpnext.selling.doctype"),
            "erpnext.selling.doctype.customer": ModuleType("erpnext.selling.doctype.customer"),
            "erpnext.selling.doctype.customer.customer": erpnext_cust_mod,
            "ury.ury_pos.override": self.h.override,
            "ury.ury_pos.api": pos_api,
        }))
        for mod_name in (
            "ury.brand",
            "ury.ury_pos.business_date",
            "ury.ury_pos.credit",
            "ury.ury_pos.fx",
            "ury.ury_pos.room_charge",
            "ury.ury_pos.package_allowance",
            "ury.ury_pos.tender_policy",
            "ury.ury_pos.void_return_reopen",
        ):
            sys.modules.pop(mod_name, None)
        _load_module("ury.brand", "ury/brand.py")
        self.business_date = _load_module("ury.ury_pos.business_date", "ury/ury_pos/business_date.py")
        self.mod = _load_module("ury.ury_pos.void_return_reopen", "ury/ury_pos/void_return_reopen.py")

    def set_now(self, dt: datetime):
        self.clock.now = dt

    def test_adjust_closed_check_changes_tender_and_tip_only_with_before_after_audit(self):
        """Simphony Opt 67: wrong Cash tender adjusted to Card + 5,000 tip; items immutable; full audit trail."""
        self.h.frappe.session.user = "cashier@example.test"
        inv = self.h.add_closed_check("POS-ADJ-1")

        # Trying to mutate items through adjust_closed_check -> REFUSED
        with self.assertRaisesRegex(self.h.frappe.ValidationError, "POS-ADJUST-ITEMS-FORBIDDEN"):
            self.mod.adjust_closed_check(
                inv.name,
                [{"mode_of_payment": "Card", "amount": 50000.0}],
                reason="REOPEN-TENDER",
                items=[{"item_code": "STEAK", "qty": 1}],
            )

        # Wrong total -> REFUSED
        with self.assertRaisesRegex(self.h.frappe.ValidationError, "POS-ADJUST-TOTAL-MISMATCH"):
            self.mod.adjust_closed_check(
                inv.name,
                [{"mode_of_payment": "Card", "amount": 40000.0}],
                reason="REOPEN-TENDER",
            )

        # Cashier without PIN -> REFUSED
        with self.assertRaisesRegex(self.h.frappe.PermissionError, "POS-AUTH-REQUIRED"):
            self.mod.adjust_closed_check(
                inv.name,
                [{"mode_of_payment": "Card", "amount": 55000.0}],
                reason="REOPEN-TENDER",
                tip_amount=5000.0,
            )

        # With manager PIN token -> succeeds, keeps cashier session, creates reversal + submitted replacement!
        claim = {
            "original_invoice": inv.name,
            "payments": [{"amount": 55000.0, "mode_of_payment": "Card"}],
            "tip_amount": 5000.0,
            "credit_and_rebill": 0,
            "reason": "REOPEN-TENDER",
            "note": "",
        }
        tok = self.h.override.mint_token("cashier@example.test", "manager@example.test", "Till A", "adjust_closed_check", inv.name, claim)
        res = self.mod.adjust_closed_check(
            inv.name,
            [{"mode_of_payment": "Card", "amount": 55000.0}],
            reason="REOPEN-TENDER",
            tip_amount=5000.0,
            approval_token=tok,
        )
        self.assertEqual(self.h.frappe.session.user, "cashier@example.test")
        self.assertEqual(res["approver"], "manager@example.test")
        rev = self.h.invoices[res["reversal_return"]]
        rep = self.h.invoices[res["replacement_invoice"]]
        self.assertEqual(rev.is_return, 1)
        self.assertEqual(rev.return_against, inv.name)
        self.assertEqual(rev.docstatus, 1)
        self.assertEqual(rep.docstatus, 1)
        self.assertEqual(rep.custom_reopened_from, inv.name)
        self.assertEqual([(p.mode_of_payment, p.amount) for p in rep.payments], [("Card", 55000.0)])
        self.assertEqual(rep.custom_charged_tip, 5000.0)
        self.assertFalse(hasattr(rep, "tip_amount"))
        # Before/after snapshot in response, POS Authorisation Log, and Comments on both checks
        self.assertEqual(res["before"]["payments"], [{"mode_of_payment": "Cash", "amount": 50000.0}])
        self.assertEqual(res["after"]["payments"], [{"mode_of_payment": "Card", "amount": 55000.0}])
        self.assertEqual(res["after"]["tip_amount"], 5000.0)
        self.assertTrue(any(c["invoice"] == inv.name and "Card" in c["text"] for c in self.h.comments))
        self.assertTrue(any(c["invoice"] == rep.name and inv.name in c["text"] for c in self.h.comments))

    def test_reopen_closed_check_creates_open_draft_and_restores_free_table_only(self):
        """Simphony Opt 68 / SAP CCO FP17: reversal + open Draft check, table restored iff free."""
        self.h.frappe.session.user = "manager2@example.test"

        # Case 1: Table T1 is free -> restored and marked occupied!
        inv1 = self.h.add_closed_check("POS-REOP-1", table="T1")
        res1 = self.mod.reopen_closed_check(inv1.name, reason="REOPEN-SPLIT")
        reopened1 = self.h.invoices[res1["reopened_invoice"]]
        self.assertEqual(reopened1.docstatus, 0)
        self.assertEqual(reopened1.invoice_printed, 0)
        self.assertTrue(all(float(p.amount) == 0.0 for p in reopened1.payments))
        self.assertEqual(reopened1.custom_reopened_from, inv1.name)
        self.assertTrue(res1["table_restored"])
        self.assertEqual(reopened1.restaurant_table, "T1")
        self.assertEqual(self.h.tables["T1"].occupied, 1)

        # Case 2: Table T2 is already occupied -> reopened check stays unassigned (restaurant_table=None)!
        inv2 = self.h.add_closed_check("POS-REOP-2", table="T2")
        res2 = self.mod.reopen_closed_check(inv2.name, reason="REOPEN-SPLIT")
        reopened2 = self.h.invoices[res2["reopened_invoice"]]
        self.assertFalse(res2["table_restored"])
        self.assertIsNone(reopened2.restaurant_table)

    def test_reopen_and_adjust_enforce_same_day_open_shift_unconsolidated_unreturned_and_outlet_limits(self):
        """Deliberate U-MIDNIGHT-1 fixture update (§4.8): runs in a configured hotel shift context
        so prior-day refusal exercises the closed-business-date check while same-day limits stay pinned."""
        self.h.frappe.session.user = "manager2@example.test"
        self.h.configure_hotel("2026-11-24")

        # Previous business day (open shift still pinned to 2026-11-23 while hotel date is 2026-11-24) -> REFUSED
        self.h.set_open_shifts([
            Doc(
                name="POS-OPEN-OLD",
                pos_profile="Till A",
                period_start_date="2026-11-23 07:00:00",
                posting_date="2026-11-23",
                custom_business_date="2026-11-23",
                docstatus=1,
                status="Open",
            )
        ])
        prev = self.h.add_closed_check("POS-OLD-DAY", posting_date="2026-11-23", custom_business_date="2026-11-23")
        with self.assertRaisesRegex(self.h.frappe.ValidationError, "POS-REOPEN-PREVIOUS-DAY"):
            self.mod.reopen_closed_check(prev.name, reason="REOPEN-SPLIT")

        # Restore current-day open shift for the remaining limits
        self.h.set_open_shifts([
            Doc(
                name="POS-OPEN-1",
                pos_profile="Till A",
                period_start_date="2026-11-24 07:00:00",
                posting_date="2026-11-24",
                custom_business_date="2026-11-24",
                docstatus=1,
                status="Open",
            )
        ])

        # Consolidated -> REFUSED
        cons = self.h.add_closed_check("POS-CONS", status="Consolidated", consolidated_invoice="SINV-1")
        with self.assertRaisesRegex(self.h.frappe.ValidationError, "POS-REOPEN-CONSOLIDATED"):
            self.mod.adjust_closed_check(cons.name, [{"mode_of_payment": "Card", "amount": 50000.0}], reason="REOPEN-TENDER")

        # Shift closed (no open POS Opening Entry) -> REFUSED
        inv_sh = self.h.add_closed_check("POS-SHIFT-CLOSED")
        self.h.set_open_shifts([])
        with self.assertRaisesRegex(self.h.frappe.ValidationError, "POS-REOPEN-SHIFT-CLOSED"):
            self.mod.reopen_closed_check(inv_sh.name, reason="REOPEN-SPLIT")
        self.h.set_open_shifts([
            Doc(
                name="POS-OPEN-1",
                pos_profile="Till A",
                period_start_date="2026-11-24 07:00:00",
                posting_date="2026-11-24",
                custom_business_date="2026-11-24",
                docstatus=1,
                status="Open",
            )
        ])

        # Already returned -> REFUSED
        inv_ret = self.h.add_closed_check("POS-HAS-RET")
        self.h.invoices["POS-RET-EXIST"] = Doc(
            doctype="POS Invoice", name="POS-RET-EXIST", is_return=1, return_against=inv_ret.name, docstatus=1
        )
        with self.assertRaisesRegex(self.h.frappe.ValidationError, "POS-REOPEN-ALREADY-RETURNED"):
            self.mod.reopen_closed_check(inv_ret.name, reason="REOPEN-SPLIT")

        # Other outlet -> REFUSED
        inv_other = self.h.add_closed_check("POS-OTHER-BR", branch="Branch A")
        self.h.frappe.session.user = "other_branch_mgr@example.test"
        with self.assertRaisesRegex(self.h.frappe.PermissionError, "POS-OUTLET-MISMATCH"):
            self.mod.reopen_closed_check(inv_other.name, reason="REOPEN-SPLIT")

        # Offline refused
        self.h.frappe.session.user = "manager2@example.test"
        with self.assertRaisesRegex(self.h.frappe.ValidationError, "POS-OFFLINE-NOT-ALLOWED"):
            self.mod.reopen_closed_check(inv_other.name, reason="REOPEN-SPLIT", offline_captured=1)

    def test_fiscalised_check_refuses_reopen_unless_explicit_credit_and_rebill(self):
        self.h.frappe.session.user = "manager2@example.test"
        fisc = self.h.add_closed_check("POS-FISC-REOP", efris_irn="FDN-2026-888", efris_status="Fiscalised")

        # Without explicit credit_and_rebill=1 -> REFUSED with POS-REOPEN-FISCALISED!
        with self.assertRaisesRegex(self.h.frappe.ValidationError, "POS-REOPEN-FISCALISED"):
            self.mod.adjust_closed_check(
                fisc.name,
                [{"mode_of_payment": "Card", "amount": 50000.0}],
                reason="REOPEN-TENDER",
            )
        with self.assertRaisesRegex(self.h.frappe.ValidationError, "POS-REOPEN-FISCALISED"):
            self.mod.reopen_closed_check(fisc.name, reason="REOPEN-SPLIT")

        # With explicit credit_and_rebill=1 -> creates EFRIS credit note reversal + replacement check!
        res = self.mod.adjust_closed_check(
            fisc.name,
            [{"mode_of_payment": "Card", "amount": 50000.0}],
            reason="REOPEN-TENDER",
            credit_and_rebill=1,
        )
        self.assertTrue(res["credit_and_rebill"])
        rev = self.h.invoices[res["reversal_return"]]
        self.assertTrue(rev.efris_creditnote_reasoncode.startswith("102:"))

    def test_custom_fields_and_idempotent_patch_contract(self):
        """Verify B5a custom fields are declared in setup_customizations, fixture JSON, and seed-safe patch."""
        expected = {
            ("POS Profile", "custom_unreferenced_return_roles"),
            ("POS Invoice", "custom_reopened_from"),
            ("POS Invoice", "custom_return_approver"),
            ("POS Invoice", "custom_waste_stock_entry"),
            ("URY KOT", "custom_waste_stock_entry"),
            ("URY KOT", "custom_void_reason_code"),
        }
        # 1. Fixture JSON valid & contains every B5a custom field
        fixture_path = ROOT / "ury/fixtures/custom_field.json"
        fixture_rows = json.loads(fixture_path.read_text(encoding="utf-8"))
        fixture_keys = {(r["dt"], r["fieldname"]) for r in fixture_rows}
        self.assertTrue(expected.issubset(fixture_keys), f"Missing from custom_field.json: {expected - fixture_keys}")

        # 2. patches.txt includes the new patch
        patches_txt = (ROOT / "ury/patches.txt").read_text(encoding="utf-8")
        self.assertIn("ury.patches.v2_0.setup_pos_void_return_reopen", patches_txt)

        # 3. Patch module exists and only creates missing custom fields (never overwrites existing!)
        patch_path = ROOT / "ury/patches/v2_0/setup_pos_void_return_reopen.py"
        self.assertTrue(patch_path.exists(), "Patch setup_pos_void_return_reopen.py is missing")

        # 4. Finding 6d (White-Label): zero vendor/OSS names in B5a custom field descriptions
        forbidden = ("erpnext", "frappe", "kamra", "tridz", " huf ")
        for row in fixture_rows:
            if (row["dt"], row["fieldname"]) in expected:
                desc = (row.get("description") or "").lower()
                for word in forbidden:
                    self.assertNotIn(word, desc, f"White-label leak {word!r} in {row['name']} description: {row.get('description')}")
        setup_txt = (ROOT / "ury/setup_customizations.py").read_text(encoding="utf-8")
        self.assertNotIn("Native ERPNext Stock Entry", setup_txt)
        self.assertNotIn("Native ERPNext Material Issue", setup_txt)

    def test_r2_p1_adjust_closed_check_uses_custom_charged_tip_not_nonexistent_tip_amount(self):
        """Finding 4 (P1 #145 interop): adjust_closed_check reads/writes custom_charged_tip + Tips Payable Actual row."""
        self.h.custom_fields_present.discard(("POS Invoice", "tip_amount"))
        self.h.custom_fields_present.add(("POS Invoice", "custom_charged_tip"))
        self.h.custom_fields_present.add(("POS Invoice", "custom_tip_server"))
        self.h.profiles["Till A"].custom_tips_payable_account = "Tips Payable - HC"

        self.h.frappe.session.user = "manager2@example.test"
        # Case A: Original check has no tip (50,000); adjust to Card + 5,000 tip -> total 55,000
        inv1 = self.h.add_closed_check("POS-TIP-ADJ-1")
        inv1._d.pop("tip_amount", None)
        inv1.custom_charged_tip = 0.0
        res1 = self.mod.adjust_closed_check(
            inv1.name,
            [{"mode_of_payment": "Card", "amount": 55000.0}],
            reason="REOPEN-TENDER",
            tip_amount=5000.0,
        )
        rep1 = self.h.invoices[res1["replacement_invoice"]]
        self.assertFalse("tip_amount" in rep1._d, "Must NEVER write nonexistent POS Invoice.tip_amount")
        self.assertEqual(rep1.custom_charged_tip, 5000.0)
        self.assertEqual(rep1.custom_tip_server, inv1.waiter)
        tip_rows1 = [t for t in rep1.taxes if t.account_head == "Tips Payable - HC" and t.charge_type == "Actual"]
        self.assertEqual(len(tip_rows1), 1)
        self.assertEqual(float(tip_rows1[0].tax_amount), 5000.0)

        # Case B: Original check ALREADY had 5,000 custom_charged_tip (grand_total=55,000); adjust tip 5,000 -> 7,000 (total 57,000, NOT 62,000!)
        inv2 = self.h.add_closed_check(
            "POS-TIP-ADJ-2",
            payments=[{"mode_of_payment": "Card", "amount": 55000.0}],
        )
        inv2._d.pop("tip_amount", None)
        inv2.custom_charged_tip = 5000.0
        inv2.custom_tip_server = "cashier@example.test"
        inv2.taxes = [
            Doc(charge_type="On Net Total", account_head="VAT - HC", description="VAT 18%", rate=18.0, tax_amount=7627.12, included_in_print_rate=1),
            Doc(charge_type="Actual", account_head="Tips Payable - HC", description="Charged Tip", rate=0.0, tax_amount=5000.0, included_in_print_rate=0),
        ]
        inv2.grand_total = 55000.0
        inv2.rounded_total = 55000.0
        res2 = self.mod.adjust_closed_check(
            inv2.name,
            [{"mode_of_payment": "Card", "amount": 57000.0}],
            reason="REOPEN-TENDER",
            tip_amount=7000.0,
        )
        rev2 = self.h.invoices[res2["reversal_return"]]
        rep2 = self.h.invoices[res2["replacement_invoice"]]
        # Reversal preserves tax-inclusive VAT AND reverses original tip!
        self.assertEqual(rev2.custom_charged_tip, -5000.0)
        self.assertTrue(any(int(t.get("included_in_print_rate") or 0) == 1 for t in rev2.taxes))
        # Replacement has new tip 7,000 (single Tips Payable row, never duplicated!)
        self.assertEqual(rep2.custom_charged_tip, 7000.0)
        tip_rows2 = [t for t in rep2.taxes if t.account_head == "Tips Payable - HC"]
        self.assertEqual([float(t.tax_amount) for t in tip_rows2], [7000.0])
        self.assertEqual(res2["before"]["tip_amount"], 5000.0)
        self.assertEqual(res2["after"]["tip_amount"], 7000.0)

    def test_r3_p1_reopen_preserves_percentage_check_discount_and_line_level_discount_metadata(self):
        """R3 Finding 2 (P1 #148 interop): reopen preserves additional_discount_percentage, line discount fields, and #148 meta."""
        for fname in (
            "ury_discount_meta",
            "custom_discount_reason",
            "custom_discount_note",
            "custom_discount_approver",
            "custom_discount_approved_percent",
        ):
            self.h.custom_fields_present.add(("POS Invoice", fname))

        self.h.frappe.session.user = "manager2@example.test"

        # Case A: 10% percentage check discount (additional_discount_percentage=10.0, discount_amount=3500.0)
        meta_pct = json.dumps({
            "approver": "manager2@example.test",
            "approved_percent": 10.0,
            "reason": "Corporate rate",
            "reason_description": "Corporate rate",
            "line_reasons": {},
        }, sort_keys=True)
        inv_pct = self.h.add_closed_check("POS-REOP-PCT", payments=[{"mode_of_payment": "Cash", "amount": 31500.0}])
        inv_pct.items = [
            Doc(
                name="ROW-PCT-1", item_code="STEAK", item_name="Steak", qty=1.0,
                price_list_rate=35000.0, discount_percentage=0.0, discount_amount=0.0,
                rate=35000.0, amount=35000.0, uom="Nos",
                warehouse="Kitchen - HC", income_account="Sales - HC", cost_center="Restaurant - HC", ury_held=0,
            )
        ]
        inv_pct.apply_discount_on = "Grand Total"
        inv_pct.additional_discount_percentage = 10.0
        inv_pct.discount_amount = 3500.0
        inv_pct.grand_total = 31500.0
        inv_pct.rounded_total = 31500.0
        inv_pct.ury_discount_meta = meta_pct
        inv_pct.custom_discount_reason = "Corporate rate"
        inv_pct.custom_discount_approver = "manager2@example.test"
        inv_pct.custom_discount_approved_percent = 10.0

        res_pct = self.mod.reopen_closed_check(inv_pct.name, reason="REOPEN-SPLIT")
        draft_pct = self.h.invoices[res_pct["reopened_invoice"]]
        self.assertEqual(draft_pct.get("additional_discount_percentage"), 10.0)
        self.assertEqual(draft_pct.get("apply_discount_on"), "Grand Total")
        self.assertEqual(draft_pct.get("discount_amount"), 3500.0)
        self.assertEqual(draft_pct.get("ury_discount_meta"), meta_pct)
        self.assertEqual(draft_pct.get("custom_discount_reason"), "Corporate rate")
        self.assertEqual(draft_pct.get("custom_discount_approver"), "manager2@example.test")
        self.assertEqual(draft_pct.get("custom_discount_approved_percent"), 10.0)
        self.assertEqual(draft_pct.items[0].get("price_list_rate"), 35000.0)

        # Case B: 10% line-level discount ONLY (header discount_amount == 0.0, additional_discount_percentage == 0.0)
        meta_line = json.dumps({
            "approver": "manager2@example.test",
            "approved_percent": 10.0,
            "reason": "Corporate rate",
            "reason_description": "Corporate rate",
            "line_reasons": {"ROW-LINE-1": "Corporate rate"},
        }, sort_keys=True)
        inv_line = self.h.add_closed_check("POS-REOP-LINE", payments=[{"mode_of_payment": "Cash", "amount": 31500.0}])
        inv_line.items = [
            Doc(
                name="ROW-LINE-1", item_code="STEAK", item_name="Steak", qty=1.0,
                price_list_rate=35000.0, discount_percentage=10.0, discount_amount=3500.0,
                margin_type="Amount", margin_rate_or_amount=0.0,
                rate=31500.0, amount=31500.0, uom="Nos",
                warehouse="Kitchen - HC", income_account="Sales - HC", cost_center="Restaurant - HC", ury_held=0,
            )
        ]
        inv_line.apply_discount_on = "Grand Total"
        inv_line.additional_discount_percentage = 0.0
        inv_line.discount_amount = 0.0
        inv_line.grand_total = 31500.0
        inv_line.rounded_total = 31500.0
        inv_line.ury_discount_meta = meta_line
        inv_line.custom_discount_reason = "Corporate rate"
        inv_line.custom_discount_approver = "manager2@example.test"
        inv_line.custom_discount_approved_percent = 10.0

        res_line = self.mod.reopen_closed_check(inv_line.name, reason="REOPEN-SPLIT")
        draft_line = self.h.invoices[res_line["reopened_invoice"]]
        self.assertEqual(draft_line.items[0].get("price_list_rate"), 35000.0)
        self.assertEqual(draft_line.items[0].get("discount_percentage"), 10.0)
        self.assertEqual(draft_line.items[0].get("discount_amount"), 3500.0)
        self.assertEqual(draft_line.items[0].get("margin_type"), "Amount")
        self.assertEqual(draft_line.items[0].get("margin_rate_or_amount"), 0.0)
        self.assertEqual(draft_line.items[0].get("rate"), 31500.0)
        self.assertEqual(draft_line.get("ury_discount_meta"), meta_line)
        self.assertEqual(draft_line.get("custom_discount_reason"), "Corporate rate")
        self.assertEqual(draft_line.get("custom_discount_approver"), "manager2@example.test")
        self.assertEqual(draft_line.get("custom_discount_approved_percent"), 10.0)

    def test_r3_pos_invoice_custom_fields_bounded_length_for_mariadb_65535_row_budget(self):
        """MariaDB 11.8.9 row-size guard: #150/#151/#152 POS Invoice Link/Select/Data fields must bound varchar length."""
        fixture_rows = json.loads((ROOT / "ury/fixtures/custom_field.json").read_text(encoding="utf-8"))
        by_name = {r["name"]: r for r in fixture_rows}

        for fname, max_len in (
            ("POS Invoice-custom_reopened_from", 64),
            ("POS Invoice-custom_return_approver", 80),
            ("POS Invoice-custom_waste_stock_entry", 64),
            ("POS Invoice-custom_halo_approver", 80),
        ):
            self.assertIn(fname, by_name, f"Missing {fname} from custom_field.json")
            length = int(by_name[fname].get("length") or 0)
            self.assertTrue(
                64 <= length <= max_len,
                f"{fname} must bound varchar length in [64, {max_len}] to stay under MariaDB 65535B row limit (got {length})",
            )

        setup_src = (ROOT / "ury/setup_customizations.py").read_text(encoding="utf-8")
        priv_src = (ROOT / "ury/ury_pos/privileged_fields.py").read_text(encoding="utf-8")
        for fname in ("custom_reopened_from", "custom_return_approver", "custom_waste_stock_entry"):
            idx = setup_src.index(f'"{fname}"')
            block = setup_src[idx:idx + 350]
            self.assertIn('"length":', block, f"{fname} in setup_customizations.py must declare bounded length")
        for fname in ("custom_comp_type", "custom_efris_tax_category", "custom_tip_adjustment_je"):
            idx = priv_src.index(f'"{fname}"')
            block = priv_src[idx:idx + 350]
            self.assertIn('"length":', block, f"{fname} in privileged_fields.py must declare bounded length")

    # ------------------------------------------------------------------
    # U-MIDNIGHT-1: Business-day parity across midnight (Cases A–L, §4.5)
    # ------------------------------------------------------------------

    def test_cross_midnight_same_shift_allowed_A_B_C(self):
        """Cases A, B, and C (THI00138 replay): open 12-10 hotel shift at 12-11 00:06 allows reopen & adjust."""
        self.h.frappe.session.user = "manager2@example.test"
        self.h.configure_hotel("2026-12-10")
        self.h.set_open_shifts([
            Doc(
                name="POS-OPE-2026-00020",
                pos_profile="Till A",
                period_start_date="2026-12-10 07:00:00",
                posting_date="2026-12-10",
                custom_business_date="2026-12-10",
                docstatus=1,
                status="Open",
            )
        ])
        self.set_now(datetime(2026, 12, 11, 0, 6, 0))

        # Case A: pre-midnight check in open shift
        inv_a = self.h.add_closed_check(
            "POS-CASE-A",
            posting_date="2026-12-10",
            posting_time="08:12:00",
            custom_business_date="2026-12-10",
        )
        res_a = self.mod.reopen_closed_check(inv_a.name, reason="REOPEN-SPLIT")
        self.assertEqual(self.h.invoices[res_a["reopened_invoice"]].custom_reopened_from, inv_a.name)

        # Case B: post-midnight check in same open shift
        inv_b = self.h.add_closed_check(
            "POS-CASE-B",
            posting_date="2026-12-11",
            posting_time="00:03:00",
            custom_business_date="2026-12-10",
        )
        res_b = self.mod.adjust_closed_check(
            inv_b.name,
            [{"mode_of_payment": "Card", "amount": 50000.0}],
            reason="REOPEN-TENDER",
        )
        self.assertEqual(self.h.invoices[res_b["replacement_invoice"]].custom_reopened_from, inv_b.name)

        # Case C: exact THI00138 incident replay (UGX 38,000, 2026-12-10 08:12:08, POS-OPE-2026-00020)
        thi = self.h.add_closed_check(
            "THI00138",
            posting_date="2026-12-10",
            posting_time="08:12:08",
            custom_business_date="2026-12-10",
            grand_total=38000.0,
        )
        res_c = self.mod.adjust_closed_check(
            thi.name,
            [{"mode_of_payment": "Card", "amount": 38000.0}],
            reason="REOPEN-TENDER",
        )
        rev_c = self.h.invoices[res_c["reversal_return"]]
        rep_c = self.h.invoices[res_c["replacement_invoice"]]
        # Calendar posting_date stays the VAT tax point (2026-12-11), never rewritten (R1)
        self.assertEqual(rev_c.posting_date, "2026-12-11")
        self.assertEqual(rep_c.posting_date, "2026-12-11")
        self.assertEqual(rep_c.custom_reopened_from, "THI00138")

    def test_misstamped_check_refused_D(self):
        """Case D: check stamped 2026-12-09 in an open 2026-12-10 shift is refused with the business-date message."""
        self.h.frappe.session.user = "manager2@example.test"
        self.h.configure_hotel("2026-12-10")
        self.h.set_open_shifts([
            Doc(
                name="POS-OPE-2026-00020",
                pos_profile="Till A",
                period_start_date="2026-12-10 07:00:00",
                posting_date="2026-12-10",
                custom_business_date="2026-12-10",
                docstatus=1,
                status="Open",
            )
        ])
        self.set_now(datetime(2026, 12, 10, 10, 0, 0))
        inv = self.h.add_closed_check(
            "POS-CASE-D",
            posting_date="2026-12-10",
            posting_time="08:00:00",
            custom_business_date="2026-12-09",
        )
        with self.assertRaisesRegex(
            self.h.frappe.ValidationError,
            r"Check POS-CASE-D belongs to business date 2026-12-09\. The open shift POS-OPE-2026-00020 is on business date 2026-12-10\..*POS-REOPEN-PREVIOUS-DAY",
        ):
            self.mod.reopen_closed_check(inv.name, reason="REOPEN-SPLIT")

    def test_earlier_shift_refused_E(self):
        """Case E: check settled before the currently open shift started is refused even without a closing-entry link."""
        self.h.frappe.session.user = "manager2@example.test"
        self.h.configure_hotel("2026-12-10")
        self.h.set_open_shifts([
            Doc(
                name="POS-OPE-LATER",
                pos_profile="Till A",
                period_start_date="2026-12-10 15:00:00",
                posting_date="2026-12-10",
                custom_business_date="2026-12-10",
                docstatus=1,
                status="Open",
            )
        ])
        self.set_now(datetime(2026, 12, 10, 16, 0, 0))
        inv = self.h.add_closed_check(
            "POS-CASE-E",
            posting_date="2026-12-10",
            posting_time="09:00:00",
            custom_business_date="2026-12-10",
        )
        with self.assertRaisesRegex(
            self.h.frappe.ValidationError,
            r"earlier shift.*POS-OPE-LATER.*POS-REOPEN-SHIFT-CLOSED",
        ):
            self.mod.adjust_closed_check(
                inv.name,
                [{"mode_of_payment": "Card", "amount": 50000.0}],
                reason="REOPEN-TENDER",
            )
        # Legacy wrapper _assert_shift_still_open remains importable and enforces the same rule
        with self.assertRaisesRegex(self.h.frappe.ValidationError, r"earlier shift.*POS-REOPEN-SHIFT-CLOSED"):
            self.mod._assert_shift_still_open(inv)

    def test_rolled_shift_refused_F(self):
        """Case F: a shift rolled from 12-10 to 12-11 refuses a check stamped 12-10 with POS-REOPEN-PREVIOUS-DAY."""
        self.h.frappe.session.user = "manager2@example.test"
        self.h.configure_hotel("2026-12-11")
        self.h.set_open_shifts([
            Doc(
                name="POS-OPE-ROLLED",
                pos_profile="Till A",
                period_start_date="2026-12-10 07:00:00",
                posting_date="2026-12-10",
                custom_business_date="2026-12-11",
                custom_business_date_rolled_from="2026-12-10",
                docstatus=1,
                status="Open",
            )
        ])
        self.set_now(datetime(2026, 12, 11, 7, 0, 0))

        for name, pdate, ptime in (
            ("POS-CASE-F-PRE", "2026-12-10", "08:15:00"),
            ("POS-CASE-F-POST", "2026-12-11", "00:05:00"),
        ):
            with self.subTest(check=name):
                inv = self.h.add_closed_check(
                    name,
                    posting_date=pdate,
                    posting_time=ptime,
                    custom_business_date="2026-12-10",
                )
                with self.assertRaisesRegex(
                    self.h.frappe.ValidationError,
                    rf"Check {name} belongs to business date 2026-12-10\. The open shift POS-OPE-ROLLED is on business date 2026-12-11\..*POS-REOPEN-PREVIOUS-DAY",
                ):
                    self.mod.reopen_closed_check(inv.name, reason="REOPEN-SPLIT")

    def test_closed_business_date_refused_G(self):
        """Case G: night audit advanced hotel date to 12-11 while 12-10 shift is still open -> refused with closed-date message."""
        self.h.frappe.session.user = "manager2@example.test"
        self.h.configure_hotel("2026-12-11")
        self.h.night_audits = [
            Doc(
                name="NAR-2026-12-10",
                property="Hotel A",
                business_date="2026-12-10",
                status="Completed",
                creation=datetime(2026, 12, 11, 1, 0, 0),
                finished_at=datetime(2026, 12, 11, 1, 5, 0),
            )
        ]
        self.h.set_open_shifts([
            Doc(
                name="POS-OPE-2026-00020",
                pos_profile="Till A",
                period_start_date="2026-12-10 07:00:00",
                posting_date="2026-12-10",
                custom_business_date="2026-12-10",
                docstatus=1,
                status="Open",
            )
        ])
        self.set_now(datetime(2026, 12, 11, 2, 0, 0))

        for name, pdate, ptime in (
            ("POS-CASE-G-PRE", "2026-12-10", "08:12:00"),
            ("POS-CASE-G-POST", "2026-12-11", "00:30:00"),
        ):
            with self.subTest(check=name):
                inv = self.h.add_closed_check(
                    name,
                    posting_date=pdate,
                    posting_time=ptime,
                    custom_business_date="2026-12-10",
                )
                with self.assertRaisesRegex(
                    self.h.frappe.ValidationError,
                    r"Business date 2026-12-10 is closed\. Correct this check with a return on the current business date\..*POS-REOPEN-PREVIOUS-DAY",
                ):
                    self.mod.adjust_closed_check(
                        inv.name,
                        [{"mode_of_payment": "Card", "amount": 50000.0}],
                        reason="REOPEN-TENDER",
                    )

    def test_posting_window_refused_H(self):
        """Case H: open shift past its posting window (cutoff day-end or 24h cap) is refused with POS-REOPEN-SHIFT-CLOSED."""
        self.h.frappe.session.user = "manager2@example.test"

        with self.subTest("cutoff_site_past_window"):
            self.h.configure_cutoff("04:00:00")
            self.h.set_open_shifts([
                Doc(
                    name="POS-OPE-CUTOFF",
                    pos_profile="Till A",
                    period_start_date="2026-12-10 07:00:00",
                    posting_date="2026-12-10",
                    custom_business_date=None,
                    docstatus=1,
                    status="Open",
                )
            ])
            self.set_now(datetime(2026, 12, 11, 7, 1, 0))
            inv = self.h.add_closed_check("POS-CASE-H-CUT", posting_date="2026-12-10", posting_time="08:00:00")
            with self.assertRaisesRegex(
                self.h.frappe.ValidationError,
                r"Open shift POS-OPE-CUTOFF has passed its posting window.*POS-REOPEN-SHIFT-CLOSED",
            ):
                self.mod.reopen_closed_check(inv.name, reason="REOPEN-SPLIT")

        with self.subTest("hotel_site_past_24h_cap"):
            self.h.configure_hotel("2026-12-10")
            self.h.set_open_shifts([
                Doc(
                    name="POS-OPE-24H",
                    pos_profile="Till A",
                    period_start_date="2026-12-10 07:00:00",
                    posting_date="2026-12-10",
                    custom_business_date="2026-12-10",
                    docstatus=1,
                    status="Open",
                )
            ])
            self.set_now(datetime(2026, 12, 11, 7, 1, 0))
            inv24 = self.h.add_closed_check(
                "POS-CASE-H-24H",
                posting_date="2026-12-10",
                posting_time="08:00:00",
                custom_business_date="2026-12-10",
            )
            with self.assertRaises(self.h.frappe.ValidationError) as ctx:
                self.mod.adjust_closed_check(
                    inv24.name,
                    [{"mode_of_payment": "Card", "amount": 50000.0}],
                    reason="REOPEN-TENDER",
                )
            msg = str(ctx.exception)
            self.assertIn("Open shift POS-OPE-24H has passed its posting window (2026-12-11 07:00:00).", msg)
            self.assertIn("POS-REOPEN-SHIFT-CLOSED", msg)
            self.assertNotIn(".000001", msg)

    def test_dashboard_stale_session_message_translated_in_all_locales(self):
        """P3-2: new dashboard business-date alert string must be translated in en, ar, es, fr."""
        import csv
        from pathlib import Path

        source = "{0} POS session(s) left open from business date {1}"
        translations_dir = Path(__file__).resolve().parents[1] / "translations"
        for lang in ("en", "ar", "es", "fr"):
            with (translations_dir / f"{lang}.csv").open(encoding="utf-8", newline="") as fh:
                rows = {row[0]: row[1] for row in csv.reader(fh) if len(row) >= 2}
            self.assertIn(source, rows, f"missing translation in {lang}.csv")
            self.assertTrue(rows[source].strip(), f"empty translation in {lang}.csv")
            if lang != "en":
                self.assertNotEqual(rows[source].strip(), source, f"untranslated in {lang}.csv")

    def test_cutoff_legacy_check_without_business_date_allowed_I(self):
        """Case I: cutoff 04:00 without hotel allows checks lacking custom_business_date inside shift window."""
        self.h.frappe.session.user = "manager2@example.test"
        self.h.configure_cutoff("04:00:00")
        self.h.set_open_shifts([
            Doc(
                name="POS-OPE-NIGHT",
                pos_profile="Till A",
                period_start_date="2026-12-10 18:00:00",
                posting_date="2026-12-10",
                custom_business_date=None,
                docstatus=1,
                status="Open",
            )
        ])
        self.set_now(datetime(2026, 12, 11, 1, 30, 0))

        inv_post = self.h.add_closed_check("POS-CASE-I-POST", posting_date="2026-12-11", posting_time="01:00:00")
        res_post = self.mod.reopen_closed_check(inv_post.name, reason="REOPEN-SPLIT")
        self.assertEqual(self.h.invoices[res_post["reopened_invoice"]].custom_reopened_from, inv_post.name)

        inv_pre = self.h.add_closed_check("POS-CASE-I-PRE", posting_date="2026-12-10", posting_time="23:30:00")
        res_pre = self.mod.adjust_closed_check(
            inv_pre.name,
            [{"mode_of_payment": "Card", "amount": 50000.0}],
            reason="REOPEN-TENDER",
        )
        self.assertEqual(self.h.invoices[res_pre["replacement_invoice"]].custom_reopened_from, inv_pre.name)

    def test_unconfigured_site_keeps_calendar_rule_J(self):
        """Case J (no-regression guard, passes at RED by design): unconfigured site keeps legacy calendar rule."""
        self.h.frappe.session.user = "manager2@example.test"
        self.h.configure_unconfigured()
        self.h.set_open_shifts([
            Doc(
                name="POS-OPE-UNCFG",
                pos_profile="Till A",
                period_start_date="2026-12-10 18:00:00",
                posting_date="2026-12-10",
                custom_business_date=None,
                docstatus=1,
                status="Open",
            )
        ])
        self.set_now(datetime(2026, 12, 11, 0, 10, 0))
        inv = self.h.add_closed_check("POS-CASE-J", posting_date="2026-12-10", posting_time="23:50:00")
        with self.assertRaisesRegex(
            self.h.frappe.ValidationError,
            r"Only checks from the current business day can be reopened or adjusted\..*POS-REOPEN-PREVIOUS-DAY",
        ):
            self.mod.reopen_closed_check(inv.name, reason="REOPEN-SPLIT")

    def test_consolidated_refused_before_business_day_K(self):
        """Case K: consolidated checks refuse with POS-REOPEN-CONSOLIDATED before shift/business-day checks."""
        self.h.frappe.session.user = "manager2@example.test"
        self.h.configure_hotel("2026-12-11")
        self.h.set_open_shifts([])
        self.set_now(datetime(2026, 12, 11, 2, 0, 0))

        cons_status = self.h.add_closed_check(
            "POS-CASE-K-1",
            posting_date="2026-12-10",
            status="Consolidated",
            consolidated_invoice="SINV-100",
        )
        with self.assertRaisesRegex(self.h.frappe.ValidationError, "POS-REOPEN-CONSOLIDATED"):
            self.mod.reopen_closed_check(cons_status.name, reason="REOPEN-SPLIT")

        cons_merge = self.h.add_closed_check("POS-CASE-K-2", posting_date="2026-12-10", status="Paid")
        self.h.merge_logs.append({"name": "PIML-1", "docstatus": 1, "invoices": [cons_merge.name]})
        with self.assertRaisesRegex(self.h.frappe.ValidationError, "POS-REOPEN-CONSOLIDATED"):
            self.mod.adjust_closed_check(
                cons_merge.name,
                [{"mode_of_payment": "Card", "amount": 50000.0}],
                reason="REOPEN-TENDER",
            )

    def test_multi_cashier_selects_later_owning_shift_L(self):
        """Case L: when two shifts are open (multi-cashier), the check binds to the greatest period_start_date <= posted."""
        self.h.frappe.session.user = "manager2@example.test"
        self.h.configure_hotel("2026-12-10")
        self.h.set_open_shifts([
            Doc(
                name="POS-OPE-EARLY",
                pos_profile="Till A",
                period_start_date="2026-12-10 07:00:00",
                posting_date="2026-12-10",
                custom_business_date="2026-12-09",
                docstatus=1,
                status="Open",
            ),
            Doc(
                name="POS-OPE-LATE",
                pos_profile="Till A",
                period_start_date="2026-12-10 15:00:00",
                posting_date="2026-12-10",
                custom_business_date="2026-12-10",
                docstatus=1,
                status="Open",
            ),
        ])
        self.set_now(datetime(2026, 12, 11, 0, 6, 0))
        inv = self.h.add_closed_check(
            "POS-CASE-L",
            posting_date="2026-12-10",
            posting_time="16:30:00",
            custom_business_date="2026-12-10",
        )
        res = self.mod.adjust_closed_check(
            inv.name,
            [{"mode_of_payment": "Card", "amount": 50000.0}],
            reason="REOPEN-TENDER",
        )
        self.assertEqual(self.h.invoices[res["replacement_invoice"]].custom_reopened_from, inv.name)
        binding = self.mod._assert_check_in_open_business_day(inv)
        self.assertEqual(binding["opening"].name, "POS-OPE-LATE")
        self.assertEqual(binding["day"], "2026-12-10")

    # ------------------------------------------------------------------
    # U-TENDER-RC-1: Inline Room Charge & Reference Adjust, Pre-Reversal
    # Validation, reopen_only Routing, Room-Service Table & Stay Fixes
    # ------------------------------------------------------------------

    def _enable_room_charge(self, method_path="pms_bridge.verify_room_charge", verifier=None):
        prof = self.h.profiles["Till A"]
        if not any(p.mode_of_payment == "Room Charge" for p in prof.payments):
            prof.payments.append(Doc(mode_of_payment="Room Charge", default=0))
        prof.custom_room_lookup_method = method_path
        if verifier is not None:
            self.h.room_verifiers[method_path] = verifier

    def _inserted_returns(self):
        return [d for d in self.h.invoices.values() if int(d.get("is_return") or 0) == 1]

    def test_adjust_room_charge_unavailable_refuses_before_any_insert(self):
        """R3: room charge lookup failure / checked-out guest refuses with zero inserted returns and zero submits."""
        self.h.frappe.session.user = "manager2@example.test"

        # Case A: Cash -> Room Charge when room verifier fails (unavailable / checked out)
        self._enable_room_charge(
            verifier=lambda **kw: {
                "ok": False,
                "posting_allowed": False,
                "override_required": False,
                "reason_code": "POS-RC-UNAVAILABLE",
                "reason": "Room 107 is not checked in.",
            }
        )
        cash_inv = self.h.add_closed_check("POS-RC-UNAVAIL-1")
        with self.assertRaisesRegex(self.h.frappe.ValidationError, "POS-RC-UNAVAILABLE"):
            self.mod.adjust_closed_check(
                cash_inv.name,
                [{"mode_of_payment": "Room Charge", "amount": 50000.0}],
                reason="REOPEN-TENDER",
                room_number="107",
            )
        self.assertEqual(self._inserted_returns(), [])
        self.assertEqual(self.h.op_log, [])

        # Case B: Room Charge -> Room Charge when guest has checked out -> exact §5.4 message, zero writes
        self._enable_room_charge(
            verifier=lambda **kw: {
                "ok": False,
                "posting_allowed": False,
                "override_required": False,
                "status": "Checked Out",
                "reason_code": "KMR-RC-007",
                "reason": "Guest has checked out.",
            }
        )
        rc_inv = self.h.add_closed_check(
            "POS-RC-CHECKEDOUT-1",
            payments=[{"mode_of_payment": "Room Charge", "amount": 50000.0}],
            room_number="107",
            custom_room_charge_stay="RES-107",
        )
        with self.assertRaisesRegex(
            self.h.frappe.ValidationError,
            r"The guest has checked out\. Return the check to the folio and settle it on another tender\..*POS-RC-UNAVAILABLE",
        ):
            self.mod.adjust_closed_check(
                rc_inv.name,
                [{"mode_of_payment": "Room Charge", "amount": 52000.0}],
                reason="REOPEN-TENDER",
                tip_amount=2000.0,
            )
        self.assertEqual(self._inserted_returns(), [])
        self.assertEqual(self.h.op_log, [])

    def test_room_charge_token_binds_to_original_check(self):
        """T7: over-limit room_charge_over_limit token must bind to orig.name; wrong docname refused before write."""
        self.h.frappe.session.user = "cashier@example.test"
        self._enable_room_charge(
            verifier=lambda **kw: {
                "ok": True,
                "posting_allowed": False,
                "override_required": True,
                "reservation": "RES-107",
                "room_number": "107",
                "currency": "UGX",
                "charge_amount": 50000.0,
                "reason_code": "KMR-RC-005",
                "reason": "Charge exceeds room credit limit.",
            }
        )
        inv = self.h.add_closed_check("POS-RC-TOK-1")

        adjust_claim = {
            "original_invoice": inv.name,
            "payments": [{"amount": 50000.0, "mode_of_payment": "Room Charge"}],
            "tip_amount": 0.0,
            "credit_and_rebill": 0,
            "reason": "REOPEN-TENDER",
            "note": "",
            "room_number": "107",
            "room_charge_stay": "RES-107",
        }
        rc_claim = {
            "reservation": "RES-107",
            "room": "107",
            "amount": 50000.0,
            "currency": "UGX",
            "reason": "VIP guest",
        }

        # 1) Without room_charge_approval -> POS-AUTH-REQUIRED before any write
        adj_tok_1 = self.h.override.mint_token(
            "cashier@example.test", "manager@example.test", "Till A", "adjust_closed_check", inv.name, adjust_claim
        )
        with self.assertRaisesRegex(self.h.frappe.PermissionError, "POS-AUTH-REQUIRED"):
            self.mod.adjust_closed_check(
                inv.name,
                [{"mode_of_payment": "Room Charge", "amount": 50000.0}],
                reason="REOPEN-TENDER",
                approval_token=adj_tok_1,
                room_number="107",
                room_charge_stay="RES-107",
            )
        self.assertEqual(self._inserted_returns(), [])
        self.assertEqual(self.h.op_log, [])

        # 2) Token bound to another invoice -> POS-AUTH-CHANGED before any write
        adj_tok_2 = self.h.override.mint_token(
            "cashier@example.test", "manager@example.test", "Till A", "adjust_closed_check", inv.name, adjust_claim
        )
        wrong_rc_tok = self.h.override.mint_token(
            "cashier@example.test", "manager@example.test", "Till A", "room_charge_over_limit", "POS-OTHER-999", rc_claim
        )
        with self.assertRaisesRegex(self.h.frappe.ValidationError, "POS-AUTH-CHANGED"):
            self.mod.adjust_closed_check(
                inv.name,
                [{"mode_of_payment": "Room Charge", "amount": 50000.0}],
                reason="REOPEN-TENDER",
                approval_token=adj_tok_2,
                room_number="107",
                room_charge_stay="RES-107",
                room_charge_approval=wrong_rc_tok,
                room_charge_reason="VIP guest",
            )
        self.assertEqual(self._inserted_returns(), [])
        self.assertEqual(self.h.op_log, [])

        # 3) Token bound to orig.name -> succeeds and records stay + override metadata + flags
        adj_tok_3 = self.h.override.mint_token(
            "cashier@example.test", "manager@example.test", "Till A", "adjust_closed_check", inv.name, adjust_claim
        )
        good_rc_tok = self.h.override.mint_token(
            "cashier@example.test", "manager@example.test", "Till A", "room_charge_over_limit", inv.name, rc_claim
        )
        res = self.mod.adjust_closed_check(
            inv.name,
            [{"mode_of_payment": "Room Charge", "amount": 50000.0}],
            reason="REOPEN-TENDER",
            approval_token=adj_tok_3,
            room_number="107",
            room_charge_stay="RES-107",
            room_charge_approval=good_rc_tok,
            room_charge_reason="VIP guest",
        )
        rep = self.h.invoices[res["replacement_invoice"]]
        self.assertEqual(rep.room_number, "107")
        self.assertEqual(rep.custom_room_charge_stay, "RES-107")
        self.assertEqual(rep.custom_override_approver, "manager@example.test")
        self.assertEqual(rep.custom_override_reason, "VIP guest")
        self.assertTrue(getattr(rep.flags, "pos_verified_room_charge", False))
        self.assertTrue(getattr(rep.flags, "pos_verified_room_charge_override", False))
        self.assertEqual(res["after"]["room_target"], {"room_number": "107", "stay": "RES-107"})

    def test_room_to_room_tip_preserves_stay(self):
        """T8: Room Charge -> Room Charge tip adjust preserves orig.custom_room_charge_stay on shared rooms."""
        self.h.frappe.session.user = "manager2@example.test"
        seen_kwargs = []

        def _verify(**kw):
            seen_kwargs.append(dict(kw))
            return {
                "ok": True,
                "posting_allowed": True,
                "reservation": kw.get("reservation") or "RES-108-B",
                "room_number": "108",
                "currency": "UGX",
            }

        self._enable_room_charge(verifier=_verify)
        inv = self.h.add_closed_check(
            "POS-RC-TIP-1",
            payments=[{"mode_of_payment": "Room Charge", "amount": 50000.0}],
            room_number="108",
            custom_room_charge_stay="RES-108-B",
        )
        res = self.mod.adjust_closed_check(
            inv.name,
            [{"mode_of_payment": "Room Charge", "amount": 52000.0}],
            reason="REOPEN-TENDER",
            tip_amount=2000.0,
        )
        rep = self.h.invoices[res["replacement_invoice"]]
        self.assertEqual(rep.room_number, "108")
        self.assertEqual(rep.custom_room_charge_stay, "RES-108-B")
        self.assertEqual(rep.custom_charged_tip, 2000.0)
        self.assertEqual(seen_kwargs[0].get("reservation"), "RES-108-B")
        self.assertEqual(res["after"]["room_target"], {"room_number": "108", "stay": "RES-108-B"})

    def test_room_service_table_dropped_off_room_charge(self):
        """T9: room-service table is dropped when moving off Room Charge or to a different room; dining tables stay."""
        self.h.frappe.session.user = "manager2@example.test"
        self.h.rooms["RM-107"] = Doc(name="RM-107", room_number="107")
        self.h.tables["RS-107"] = Doc(name="RS-107", occupied=0, custom_kamra_room="RM-107")
        self.h.tables["T1"].custom_kamra_room = None
        self._enable_room_charge(
            verifier=lambda **kw: {
                "ok": True,
                "posting_allowed": True,
                "reservation": kw.get("reservation") or "RES-109",
                "room_number": kw.get("room") or "109",
                "currency": "UGX",
            }
        )

        # Case A: Room-service check moved from Room Charge to Cash -> table dropped, original_table kept in audit
        inv_cash = self.h.add_closed_check(
            "POS-RS-CASH-1",
            table="RS-107",
            payments=[{"mode_of_payment": "Room Charge", "amount": 50000.0}],
            room_number="107",
            custom_room_charge_stay="RES-107",
        )
        res_cash = self.mod.adjust_closed_check(
            inv_cash.name,
            [{"mode_of_payment": "Cash", "amount": 50000.0}],
            reason="REOPEN-TENDER",
        )
        rep_cash = self.h.invoices[res_cash["replacement_invoice"]]
        self.assertIsNone(rep_cash.restaurant_table)
        self.assertEqual(res_cash["before"]["original_table"], "RS-107")
        self.assertEqual(res_cash["after"]["original_table"], "RS-107")

        # Case B: Room-service check moved to Room Charge for a DIFFERENT room (109) -> table dropped
        inv_other_rm = self.h.add_closed_check(
            "POS-RS-OTHER-1",
            table="RS-107",
            payments=[{"mode_of_payment": "Room Charge", "amount": 50000.0}],
            room_number="107",
            custom_room_charge_stay="RES-107",
        )
        res_other = self.mod.adjust_closed_check(
            inv_other_rm.name,
            [{"mode_of_payment": "Room Charge", "amount": 50000.0}],
            reason="REOPEN-TENDER",
            room_number="109",
            room_charge_stay="RES-109",
        )
        self.assertIsNone(self.h.invoices[res_other["replacement_invoice"]].restaurant_table)

        # Case C: Ordinary dining table T1 moved from Room Charge to Cash -> table preserved
        inv_dining = self.h.add_closed_check(
            "POS-DINE-CASH-1",
            table="T1",
            payments=[{"mode_of_payment": "Room Charge", "amount": 50000.0}],
            room_number="107",
            custom_room_charge_stay="RES-107",
        )
        res_dining = self.mod.adjust_closed_check(
            inv_dining.name,
            [{"mode_of_payment": "Cash", "amount": 50000.0}],
            reason="REOPEN-TENDER",
        )
        self.assertEqual(self.h.invoices[res_dining["replacement_invoice"]].restaurant_table, "T1")

    def test_room_service_table_kept_same_room(self):
        """T9: room-service table stays attached when replacement remains Room Charge for the same room."""
        self.h.frappe.session.user = "manager2@example.test"
        self.h.rooms["RM-107"] = Doc(name="RM-107", room_number="107")
        self.h.tables["RS-107"] = Doc(name="RS-107", occupied=0, custom_kamra_room="RM-107")
        self._enable_room_charge(
            verifier=lambda **kw: {
                "ok": True,
                "posting_allowed": True,
                "reservation": "RES-107",
                "room_number": "107",
                "currency": "UGX",
            }
        )
        inv = self.h.add_closed_check(
            "POS-RS-KEEP-1",
            table="RS-107",
            payments=[{"mode_of_payment": "Room Charge", "amount": 50000.0}],
            room_number="107",
            custom_room_charge_stay="RES-107",
        )
        res = self.mod.adjust_closed_check(
            inv.name,
            [{"mode_of_payment": "Room Charge", "amount": 52000.0}],
            reason="REOPEN-TENDER",
            tip_amount=2000.0,
            room_number="107",
            room_charge_stay="RES-107",
        )
        rep = self.h.invoices[res["replacement_invoice"]]
        self.assertEqual(rep.restaurant_table, "RS-107")
        self.assertEqual(rep.custom_room_charge_stay, "RES-107")

    def test_reopen_only_modes_refused_before_write(self):
        """R2: Package Allowance, Phone/STK, FX tender, and split (>1 row) refuse with POS-ADJUST-USE-REOPEN before write."""
        self.h.frappe.session.user = "manager2@example.test"
        self.h.mops["Package Allowance"] = Doc(name="Package Allowance", type="General")
        self.h.mops["USD Cash"] = Doc(name="USD Cash", type="Cash", custom_tender_currency="USD")
        self.h.profiles["Till A"].payments.extend([
            Doc(mode_of_payment="Package Allowance", default=0),
            Doc(mode_of_payment="USD Cash", default=0),
        ])
        cases = [
            ("package_allowance", [{"mode_of_payment": "Package Allowance", "amount": 50000.0}]),
            ("phone_stk", [{"mode_of_payment": "Mobile Money", "amount": 50000.0}]),
            ("fx_tender", [{"mode_of_payment": "USD Cash", "amount": 50000.0}]),
            ("split_tender", [{"mode_of_payment": "Cash", "amount": 25000.0}, {"mode_of_payment": "Card", "amount": 25000.0}]),
        ]
        for label, payments in cases:
            with self.subTest(case=label):
                inv = self.h.add_closed_check(f"POS-RO-ONLY-{label}")
                self.h.op_log.clear()
                with self.assertRaisesRegex(self.h.frappe.ValidationError, "POS-ADJUST-USE-REOPEN"):
                    self.mod.adjust_closed_check(inv.name, payments, reason="REOPEN-TENDER")
                self.assertEqual(self._inserted_returns(), [])
                self.assertEqual(self.h.op_log, [])

    def test_reference_required_checked_before_reversal(self):
        """R2/R3: reference-required modes validate reference_no/pattern/reference_date before any reversal."""
        self.h.frappe.session.user = "manager2@example.test"
        self.h.mops["Card"] = Doc(
            name="Card",
            type="Bank",
            custom_reference_mode="Required",
            custom_reference_label="Card Auth Code",
            custom_reference_pattern=r"^[A-Z0-9]{4,12}$",
            custom_reference_date_required=1,
        )
        inv = self.h.add_closed_check("POS-REF-1")

        # 1) Missing reference number -> PAY-REF-REQUIRED before any write
        with self.assertRaisesRegex(self.h.frappe.ValidationError, "PAY-REF-REQUIRED"):
            self.mod.adjust_closed_check(
                inv.name,
                [{"mode_of_payment": "Card", "amount": 50000.0}],
                reason="REOPEN-TENDER",
            )
        self.assertEqual(self._inserted_returns(), [])
        self.assertEqual(self.h.op_log, [])

        # 2) Pattern mismatch -> PAY-REF-INVALID before any write
        with self.assertRaisesRegex(self.h.frappe.ValidationError, "PAY-REF-INVALID"):
            self.mod.adjust_closed_check(
                inv.name,
                [{"mode_of_payment": "Card", "amount": 50000.0}],
                reason="REOPEN-TENDER",
                reference_no="bad!",
                reference_date="2026-11-24",
            )
        self.assertEqual(self._inserted_returns(), [])
        self.assertEqual(self.h.op_log, [])

        # 3) Missing reference_date when required -> PAY-REF-REQUIRED before any write
        with self.assertRaisesRegex(self.h.frappe.ValidationError, "PAY-REF-REQUIRED"):
            self.mod.adjust_closed_check(
                inv.name,
                [{"mode_of_payment": "Card", "amount": 50000.0}],
                reason="REOPEN-TENDER",
                reference_no="AUTH1234",
            )
        self.assertEqual(self._inserted_returns(), [])
        self.assertEqual(self.h.op_log, [])

        # 4) Valid reference_no + reference_date -> succeeds and persists on replacement payment row
        res = self.mod.adjust_closed_check(
            inv.name,
            [{"mode_of_payment": "Card", "amount": 50000.0}],
            reason="REOPEN-TENDER",
            reference_no="AUTH1234",
            reference_date="2026-11-24",
        )
        rep = self.h.invoices[res["replacement_invoice"]]
        self.assertEqual(rep.payments[0].reference_no, "AUTH1234")
        self.assertEqual(rep.payments[0].reference_date, "2026-11-24")

    def test_folio_access_refused_before_reversal(self):
        """R3/R5: missing Folio write permission (doctype-level or doc-level) refuses with POS-ADJUST-FOLIO-ACCESS before reversal."""
        self.h.frappe.session.user = "manager2@example.test"
        self._enable_room_charge(
            verifier=lambda **kw: {
                "ok": True,
                "posting_allowed": True,
                "reservation": "RES-107",
                "room_number": "107",
                "folio": "FOLIO-107",
                "currency": "UGX",
            }
        )
        inv = self.h.add_closed_check("POS-FOLIO-PERM-1")

        # 1) DocType-level Folio write denied
        self.h.folio_write_allowed = False
        with self.assertRaisesRegex(self.h.frappe.PermissionError, "POS-ADJUST-FOLIO-ACCESS"):
            self.mod.adjust_closed_check(
                inv.name,
                [{"mode_of_payment": "Room Charge", "amount": 50000.0}],
                reason="REOPEN-TENDER",
                room_number="107",
                room_charge_stay="RES-107",
            )
        self.assertEqual(self._inserted_returns(), [])
        self.assertEqual(self.h.op_log, [])

        # 2) DocType-level allowed, but specific Folio doc write denied
        self.h.folio_write_allowed = True
        self.h.folio_doc_write_denied.add("FOLIO-107")
        with self.assertRaisesRegex(self.h.frappe.PermissionError, "POS-ADJUST-FOLIO-ACCESS"):
            self.mod.adjust_closed_check(
                inv.name,
                [{"mode_of_payment": "Room Charge", "amount": 50000.0}],
                reason="REOPEN-TENDER",
                room_number="107",
                room_charge_stay="RES-107",
            )
        self.assertEqual(self._inserted_returns(), [])
        self.assertEqual(self.h.op_log, [])

    def test_r1_p2_1_no_token_burn_on_folio_permission_or_room_preflight_refusal(self):
        """R1 P2-1: neither adjust_closed_check nor room_charge_over_limit token is consumed when preflight/folio permission refuses."""
        self.h.frappe.session.user = "cashier@example.test"
        state = {"available": False}

        def _verifier(**kw):
            if not state["available"]:
                return {
                    "ok": False,
                    "posting_allowed": False,
                    "override_required": False,
                    "reason_code": "POS-RC-UNAVAILABLE",
                    "reason": "Room 107 is not checked in.",
                }
            return {
                "ok": True,
                "posting_allowed": False,
                "override_required": True,
                "reservation": "RES-107",
                "room_number": "107",
                "folio": "FOLIO-107",
                "currency": "UGX",
                "charge_amount": 50000.0,
                "reason_code": "KMR-RC-005",
                "reason": "Charge exceeds room credit limit.",
            }

        self._enable_room_charge(verifier=_verifier)
        inv = self.h.add_closed_check("POS-NOBURN-1")
        adjust_claim = {
            "original_invoice": inv.name,
            "payments": [{"amount": 50000.0, "mode_of_payment": "Room Charge"}],
            "tip_amount": 0.0,
            "credit_and_rebill": 0,
            "reason": "REOPEN-TENDER",
            "note": "",
            "room_number": "107",
            "room_charge_stay": "RES-107",
        }
        rc_claim = {
            "reservation": "RES-107",
            "room": "107",
            "amount": 50000.0,
            "currency": "UGX",
            "reason": "VIP guest",
        }
        adj_tok = self.h.override.mint_token(
            "cashier@example.test", "manager@example.test", "Till A", "adjust_closed_check", inv.name, adjust_claim
        )
        rc_tok = self.h.override.mint_token(
            "cashier@example.test", "manager@example.test", "Till A", "room_charge_over_limit", inv.name, rc_claim
        )

        # A) Room preflight unavailable must NOT burn adj_tok or rc_tok
        with self.assertRaisesRegex(self.h.frappe.ValidationError, "POS-RC-UNAVAILABLE"):
            self.mod.adjust_closed_check(
                inv.name,
                [{"mode_of_payment": "Room Charge", "amount": 50000.0}],
                reason="REOPEN-TENDER",
                approval_token=adj_tok,
                room_number="107",
                room_charge_stay="RES-107",
                room_charge_approval=rc_tok,
                room_charge_reason="VIP guest",
            )

        # B) Doc-level Folio write refusal must NOT burn adj_tok or rc_tok
        state["available"] = True
        self.h.folio_write_allowed = True
        self.h.folio_doc_write_denied.add("FOLIO-107")
        with self.assertRaisesRegex(self.h.frappe.PermissionError, "POS-ADJUST-FOLIO-ACCESS"):
            self.mod.adjust_closed_check(
                inv.name,
                [{"mode_of_payment": "Room Charge", "amount": 50000.0}],
                reason="REOPEN-TENDER",
                approval_token=adj_tok,
                room_number="107",
                room_charge_stay="RES-107",
                room_charge_approval=rc_tok,
                room_charge_reason="VIP guest",
            )

        # C) Once Folio write permission is granted, the exact same unconsumed tokens succeed
        self.h.folio_doc_write_denied.discard("FOLIO-107")
        res = self.mod.adjust_closed_check(
            inv.name,
            [{"mode_of_payment": "Room Charge", "amount": 50000.0}],
            reason="REOPEN-TENDER",
            approval_token=adj_tok,
            room_number="107",
            room_charge_stay="RES-107",
            room_charge_approval=rc_tok,
            room_charge_reason="VIP guest",
        )
        self.assertEqual(res["action"], "adjust_closed_check")
        self.assertEqual(res["after"]["room_target"], {"room_number": "107", "stay": "RES-107"})

    def test_r1_p2_2_room_charge_without_guest_ledger_clearing_fails_closed(self):
        """R1 P2-2: mode classified as room_charge without Company.custom_guest_ledger_clearing fails closed (POS-RC-UNCONFIGURED)."""
        self.h.frappe.session.user = "manager2@example.test"
        self.h.mops["Room Charge"] = Doc(name="Room Charge", type="General", custom_is_room_charge=1, accounts=[])
        self.h.profiles["Till A"].payments.append(Doc(mode_of_payment="Room Charge", default=0))
        for company_doc in self.h.companies.values():
            company_doc.custom_guest_ledger_clearing = None
        inv = self.h.add_closed_check("POS-RC-UNCFG-1")
        with self.assertRaisesRegex(self.h.frappe.ValidationError, "POS-RC-UNCONFIGURED"):
            self.mod.adjust_closed_check(
                inv.name,
                [{"mode_of_payment": "Room Charge", "amount": 50000.0}],
                reason="REOPEN-TENDER",
                room_number="107",
            )
        self.assertEqual(self._inserted_returns(), [])
        self.assertEqual(self.h.op_log, [])

    def test_replacement_draft_inserted_before_reversal_submit(self):
        """R3: rep.insert runs BEFORE rev.submit, which runs BEFORE rep.submit; draft insert failure leaves zero returns."""
        self.h.frappe.session.user = "manager2@example.test"
        inv = self.h.add_closed_check("POS-ORDER-1")
        self.h.op_log.clear()

        res = self.mod.adjust_closed_check(
            inv.name,
            [{"mode_of_payment": "Card", "amount": 50000.0}],
            reason="REOPEN-TENDER",
        )
        rep_name = res["replacement_invoice"]
        rev_name = res["reversal_return"]
        idx_rep_insert = self.h.op_log.index(("insert", "rep", rep_name))
        idx_rev_submit = self.h.op_log.index(("submit", "rev", rev_name))
        idx_rep_submit = self.h.op_log.index(("submit", "rep", rep_name))
        self.assertLess(idx_rep_insert, idx_rev_submit)
        self.assertLess(idx_rev_submit, idx_rep_submit)

        # If rep.insert fails (Before Validate fence such as HSP-RC-STAY / HSP-RQ-001), zero reversal is created
        inv2 = self.h.add_closed_check("POS-ORDER-FAIL-2")
        self.h.op_log.clear()

        def _fence_fail(d):
            if int(d.get("is_return") or 0) == 0:
                self.h.frappe.throw("HSP-RC-STAY: Shared room stay missing.", self.h.frappe.ValidationError)

        self.h.on_insert_invoice = _fence_fail
        with self.assertRaisesRegex(self.h.frappe.ValidationError, "HSP-RC-STAY"):
            self.mod.adjust_closed_check(
                inv2.name,
                [{"mode_of_payment": "Card", "amount": 50000.0}],
                reason="REOPEN-TENDER",
            )
        self.assertEqual(self.h.op_log, [])
        self.assertFalse(any(d.get("return_against") == inv2.name for d in self.h.invoices.values()))

    def test_get_returnable_check_classifies_adjust_modes(self):
        """§5.3: get_returnable_check returns adjust_modes, room_charge (with stay/guest), and room_lookup_method."""
        self.h.frappe.session.user = "manager2@example.test"
        self.h.mops["Card"] = Doc(
            name="Card",
            type="Bank",
            custom_reference_mode="Required",
            custom_reference_label="Auth Code",
            custom_reference_date_required=1,
        )
        self.h.mops["USD Cash"] = Doc(name="USD Cash", type="Cash", custom_tender_currency="USD")
        self.h.mops["Package Allowance"] = Doc(name="Package Allowance", type="General")
        self.h.profiles["Till A"].payments = [
            Doc(mode_of_payment="Cash", default=1),
            Doc(mode_of_payment="Card", default=0),
            Doc(mode_of_payment="Room Charge", default=0),
            Doc(mode_of_payment="Mobile Money", default=0),
            Doc(mode_of_payment="USD Cash", default=0),
            Doc(mode_of_payment="Package Allowance", default=0),
        ]
        self.h.profiles["Till A"].custom_room_lookup_method = "hospitality_kamra.room_charge_lookup"
        self.h.reservations["RES-107"] = Doc(name="RES-107", guest_name="Alice Guest")

        rc_inv = self.h.add_closed_check(
            "POS-RET-CLASS-1",
            payments=[{"mode_of_payment": "Room Charge", "amount": 50000.0}],
            room_number="107",
            custom_room_charge_stay="RES-107",
        )
        info = self.mod.get_returnable_check(rc_inv.name)
        self.assertEqual(info["room_lookup_method"], "hospitality_kamra.room_charge_lookup")
        self.assertEqual(info["room_charge"], {"room_number": "107", "stay": "RES-107", "guest_name": "Alice Guest"})
        by_mode = {row["mode"]: row for row in info["adjust_modes"]}
        self.assertEqual(by_mode["Cash"]["kind"], "cash")
        self.assertIsNone(by_mode["Cash"]["reason"])
        self.assertEqual(by_mode["Card"]["kind"], "reference")
        self.assertIsNone(by_mode["Card"]["reason"])
        self.assertEqual(by_mode["Room Charge"]["kind"], "room_charge")
        self.assertIsNone(by_mode["Room Charge"]["reason"])
        self.assertEqual(by_mode["Mobile Money"]["kind"], "reopen_only")
        self.assertEqual(by_mode["Mobile Money"]["reason"], "phone_payment")
        self.assertEqual(by_mode["USD Cash"]["kind"], "reopen_only")
        self.assertEqual(by_mode["USD Cash"]["reason"], "fx_tender")
        self.assertEqual(by_mode["USD Cash"]["currency"], "USD")
        self.assertEqual(by_mode["Package Allowance"]["kind"], "reopen_only")
        self.assertEqual(by_mode["Package Allowance"]["reason"], "package_allowance")

        # Cash check returns room_charge: None
        cash_inv = self.h.add_closed_check("POS-RET-CASH-2")
        cash_info = self.mod.get_returnable_check(cash_inv.name)
        self.assertIsNone(cash_info["room_charge"])

    def test_u_tender_rc_1_backend_translations_present_in_all_locales(self):
        """§10.2: all 6 new U-TENDER-RC-1 backend strings exist and are translated in en, ar, es, fr."""
        import csv

        sources = [
            "{0} can't be used in Adjust tender / tip. Use Reopen check to settle with {0}.",
            "Split payments can't be used in Adjust tender / tip. Use Reopen check.",
            "You can't post to guest folios. Ask a cashier with Room Charge access to make this change.",
            "The guest has checked out. Return the check to the folio and settle it on another tender.",
            "Tips on Room Charge checks are changed in Adjust tender / tip, so the guest folio and the ledger stay in step.",
            "This check is already consolidated. Finance corrects tips after consolidation in ERP.",
        ]
        translations_dir = Path(__file__).resolve().parents[1] / "translations"
        for lang in ("en", "ar", "es", "fr"):
            with (translations_dir / f"{lang}.csv").open(encoding="utf-8", newline="") as fh:
                rows = {row[0]: row[1] for row in csv.reader(fh) if len(row) >= 2}
            for src in sources:
                self.assertIn(src, rows, f"missing translation in {lang}.csv: {src}")
                self.assertTrue(rows[src].strip(), f"empty translation in {lang}.csv: {src}")
                if lang != "en":
                    self.assertNotEqual(rows[src].strip(), src, f"untranslated in {lang}.csv: {src}")

    # ------------------------------------------------------------------
    # Tankhill Inn Incident Permanent Fixes:
    # 1. Preserve naming_series & restaurant on rev / rep / reopened
    # 2. Direct Cash <-> On Account in adjust_closed_check + get_returnable_check
    # 3. Post-midnight business_date edge case & custom_business_date stamping
    # ------------------------------------------------------------------

    def _configure_credit_customer(
        self,
        name="Acme Corp",
        *,
        limit=100000.0,
        gl_balance=0.0,
        disabled=0,
        is_frozen=0,
        blocked=False,
        overdue=None,
    ):
        self.h.profiles["Till A"].allow_partial_payment = 1
        self.h.profiles["Till A"].customer = "Walk-in"
        self.h.customers[name] = Doc(
            name=name,
            customer_name=name,
            disabled=disabled,
            is_frozen=is_frozen,
            customer_group="Corporate",
        )
        if limit is not None:
            self.h.customer_credit_limits[("Customer", name, "Hotel Co")] = float(limit)
        self.h.customer_gl_outstanding[(name, "Hotel Co")] = float(gl_balance)
        if blocked:
            self.h.customer_blocked.add(name)
        else:
            self.h.customer_blocked.discard(name)
        if overdue is not None:
            self.h.custom_fields_present.add(("Accounts Settings", "enable_overdue_billing_threshold"))
            self.h.accounts_settings["enable_overdue_billing_threshold"] = 1
            self.h.customer_overdue[(name, "Hotel Co")] = overdue
        else:
            self.h.accounts_settings["enable_overdue_billing_threshold"] = 0
            self.h.customer_overdue.pop((name, "Hotel Co"), None)

    def test_preserve_naming_series_and_restaurant_on_reversal_replacement_and_reopen(self):
        """Defect 1: Tankhill Inn naming_series ('THI') and restaurant ('Tankhill Inn') stay preserved on rev/rep/reopened."""
        self.h.frappe.session.user = "manager2@example.test"
        self.h.naming_series_options = "ACC-PSINV-.YYYY.-\nTHI"

        inv_reopen = self.h.add_closed_check(
            "THI00265",
            naming_series="THI",
            restaurant="Tankhill Inn",
            table="T1",
            waiter="cashier@example.test",
        )
        res_reopen = self.mod.reopen_closed_check(inv_reopen.name, reason="REOPEN-SPLIT")
        rev_reopen = self.h.invoices[res_reopen["reversal_return"]]
        reopened = self.h.invoices[res_reopen["reopened_invoice"]]

        self.assertEqual(rev_reopen.get("naming_series"), "THI")
        self.assertEqual(rev_reopen.get("restaurant"), "Tankhill Inn")
        self.assertEqual(reopened.get("naming_series"), "THI")
        self.assertEqual(reopened.get("restaurant"), "Tankhill Inn")
        self.assertEqual(reopened.branch, "Branch A")
        self.assertEqual(reopened.pos_profile, "Till A")
        self.assertEqual(reopened.restaurant_table, "T1")
        self.assertEqual(reopened.waiter, "cashier@example.test")

        # Reset T1 so adjust check tests preservation cleanly
        self.h.tables["T1"].occupied = 0
        inv_adjust = self.h.add_closed_check(
            "THI00266",
            naming_series="THI",
            restaurant="Tankhill Inn",
            table="T1",
            waiter="cashier@example.test",
        )
        res_adjust = self.mod.adjust_closed_check(
            inv_adjust.name,
            [{"mode_of_payment": "Card", "amount": 50000.0}],
            reason="REOPEN-TENDER",
        )
        rev_adj = self.h.invoices[res_adjust["reversal_return"]]
        rep_adj = self.h.invoices[res_adjust["replacement_invoice"]]

        self.assertEqual(rev_adj.get("naming_series"), "THI")
        self.assertEqual(rev_adj.get("restaurant"), "Tankhill Inn")
        self.assertEqual(rep_adj.get("naming_series"), "THI")
        self.assertEqual(rep_adj.get("restaurant"), "Tankhill Inn")
        self.assertEqual(rep_adj.branch, "Branch A")
        self.assertEqual(rep_adj.pos_profile, "Till A")
        self.assertEqual(rep_adj.restaurant_table, "T1")
        self.assertEqual(rep_adj.waiter, "cashier@example.test")

    def test_invalid_naming_series_not_copied_and_missing_restaurant_field_safe(self):
        """Defect 1 safety: retired/invalid naming_series is not copied; missing restaurant field on POS Invoice is skipped."""
        self.h.frappe.session.user = "manager2@example.test"
        self.h.naming_series_options = "ACC-PSINV-.YYYY.-\nTHI"
        self.h.custom_fields_present.discard(("POS Invoice", "restaurant"))

        inv = self.h.add_closed_check(
            "LEGACY-001",
            naming_series="RETIRED-OLD-",
            restaurant="Tankhill Inn",
        )
        res = self.mod.adjust_closed_check(
            inv.name,
            [{"mode_of_payment": "Card", "amount": 50000.0}],
            reason="REOPEN-TENDER",
        )
        rev = self.h.invoices[res["reversal_return"]]
        rep = self.h.invoices[res["replacement_invoice"]]
        self.assertIsNone(rev.get("naming_series"))
        self.assertIsNone(rep.get("naming_series"))
        self.assertIsNone(rev.get("restaurant"))
        self.assertIsNone(rep.get("restaurant"))

    def test_adjust_cash_to_on_account_enforces_all_credit_gates_before_reversal(self):
        """Defect 2: every On Account credit gate refuses BEFORE any reversal or write (zero orphan returns)."""
        self.h.frappe.session.user = "manager2@example.test"

        # (a) allow_partial_payment disabled on till -> PermissionError, zero writes
        self.h.profiles["Till A"].allow_partial_payment = 0
        self._configure_credit_customer("Acme Corp", limit=100000.0)
        self.h.profiles["Till A"].allow_partial_payment = 0
        inv_a = self.h.add_closed_check("POS-OA-GATE-A", customer="Acme Corp")
        self.h.op_log.clear()
        with self.assertRaises(self.h.frappe.PermissionError):
            self.mod.adjust_closed_check(inv_a.name, [], reason="REOPEN-TENDER", on_account=1)
        self.assertEqual(self._inserted_returns(), [])
        self.assertEqual(self.h.op_log, [])

        # (b) Walk-in / default customer -> CREDIT-001, zero writes
        self.h.profiles["Till A"].allow_partial_payment = 1
        inv_b = self.h.add_closed_check("POS-OA-GATE-B", customer="Walk-in")
        with self.assertRaisesRegex(self.h.frappe.ValidationError, "CREDIT-001"):
            self.mod.adjust_closed_check(inv_b.name, [], reason="REOPEN-TENDER", on_account=1)
        self.assertEqual(self._inserted_returns(), [])
        self.assertEqual(self.h.op_log, [])

        # (c) Missing Customer read permission -> PermissionError, zero writes
        inv_c = self.h.add_closed_check("POS-OA-GATE-C", customer="Acme Corp")
        self.h.customer_read_denied.add("Acme Corp")
        with self.assertRaises(self.h.frappe.PermissionError):
            self.mod.adjust_closed_check(inv_c.name, [], reason="REOPEN-TENDER", on_account=1)
        self.h.customer_read_denied.clear()
        self.assertEqual(self._inserted_returns(), [])
        self.assertEqual(self.h.op_log, [])

        # (d) Inactive customer (disabled=1) -> CREDIT-002 AND acquires Customer FOR UPDATE lock, zero writes
        self._configure_credit_customer("Disabled Corp", limit=100000.0, disabled=1)
        inv_d = self.h.add_closed_check("POS-OA-GATE-D", customer="Disabled Corp")
        self.h.locked_customers.clear()
        with self.assertRaisesRegex(self.h.frappe.ValidationError, "CREDIT-002"):
            self.mod.adjust_closed_check(inv_d.name, [], reason="REOPEN-TENDER", on_account=1)
        self.assertIn("Disabled Corp", self.h.locked_customers)
        self.assertEqual(self._inserted_returns(), [])
        self.assertEqual(self.h.op_log, [])

        # (e) Credit hold (frozen / blocked) -> CREDIT-005, zero writes
        self._configure_credit_customer("Hold Corp", limit=100000.0, is_frozen=1)
        inv_e = self.h.add_closed_check("POS-OA-GATE-E", customer="Hold Corp")
        with self.assertRaisesRegex(self.h.frappe.ValidationError, "CREDIT-005"):
            self.mod.adjust_closed_check(inv_e.name, [], reason="REOPEN-TENDER", on_account=1)
        self.assertEqual(self._inserted_returns(), [])
        self.assertEqual(self.h.op_log, [])

        # (f) Overdue limit exceeded -> CREDIT-006, zero writes
        self._configure_credit_customer("Overdue Corp", limit=100000.0, overdue=(50000.0, 10000.0))
        inv_f = self.h.add_closed_check("POS-OA-GATE-F", customer="Overdue Corp")
        with self.assertRaisesRegex(self.h.frappe.ValidationError, "CREDIT-006"):
            self.mod.adjust_closed_check(inv_f.name, [], reason="REOPEN-TENDER", on_account=1)
        self.assertEqual(self._inserted_returns(), [])
        self.assertEqual(self.h.op_log, [])

        # (g) Zero credit limit -> CREDIT-003, zero writes
        self._configure_credit_customer("Zero Limit Corp", limit=0.0)
        inv_g = self.h.add_closed_check("POS-OA-GATE-G", customer="Zero Limit Corp")
        with self.assertRaisesRegex(self.h.frappe.ValidationError, "CREDIT-003"):
            self.mod.adjust_closed_check(inv_g.name, [], reason="REOPEN-TENDER", on_account=1)
        self.assertEqual(self._inserted_returns(), [])
        self.assertEqual(self.h.op_log, [])

        # (h) Mixing on_account=1 with positive tender fails closed with POS-ADJUST-USE-REOPEN, zero writes
        self._configure_credit_customer("Acme Corp", limit=100000.0)
        inv_h = self.h.add_closed_check("POS-OA-GATE-H", customer="Acme Corp")
        with self.assertRaisesRegex(self.h.frappe.ValidationError, "POS-ADJUST-USE-REOPEN"):
            self.mod.adjust_closed_check(
                inv_h.name,
                [{"mode_of_payment": "Cash", "amount": 10000.0}],
                reason="REOPEN-TENDER",
                on_account=1,
            )
        self.assertEqual(self._inserted_returns(), [])
        self.assertEqual(self.h.op_log, [])

        # (i) Empty payments WITHOUT on_account=1 still fails closed with POS-ADJUST-TOTAL-MISMATCH
        with self.assertRaisesRegex(self.h.frappe.ValidationError, "POS-ADJUST-TOTAL-MISMATCH"):
            self.mod.adjust_closed_check(inv_h.name, [], reason="REOPEN-TENDER", on_account=0)
        self.assertEqual(self._inserted_returns(), [])
        self.assertEqual(self.h.op_log, [])

    def test_adjust_cash_to_on_account_within_limit_and_claim_replay_protection(self):
        """Defect 2: Cash -> On Account succeeds within credit limit, sets Unpaid + verified flags, and binds claim."""
        self.h.frappe.session.user = "cashier@example.test"
        self._configure_credit_customer("Acme Corp", limit=100000.0, gl_balance=20000.0)
        inv = self.h.add_closed_check("POS-OA-OK-1", customer="Acme Corp", naming_series="THI", restaurant="Tankhill Inn")

        # Token signed for Cash CANNOT be replayed for On Account!
        cash_claim = {
            "original_invoice": inv.name,
            "payments": [{"amount": 50000.0, "mode_of_payment": "Cash"}],
            "tip_amount": 0.0,
            "credit_and_rebill": 0,
            "reason": "REOPEN-TENDER",
            "note": "",
        }
        cash_tok = self.h.override.mint_token(
            "cashier@example.test", "manager@example.test", "Till A", "adjust_closed_check", inv.name, cash_claim
        )
        with self.assertRaisesRegex(self.h.frappe.ValidationError, "POS-AUTH-CHANGED"):
            self.mod.adjust_closed_check(inv.name, [], reason="REOPEN-TENDER", on_account=1, approval_token=cash_tok)
        self.assertEqual(self._inserted_returns(), [])
        self.assertEqual(self.h.op_log, [])

        # Token signed for On Account succeeds and CANNOT be replayed for Cash
        oa_claim = {
            "original_invoice": inv.name,
            "payments": [],
            "tip_amount": 0.0,
            "credit_and_rebill": 0,
            "reason": "REOPEN-TENDER",
            "note": "",
            "on_account": 1,
            "customer": "Acme Corp",
        }
        oa_tok = self.h.override.mint_token(
            "cashier@example.test", "manager@example.test", "Till A", "adjust_closed_check", inv.name, oa_claim
        )
        with self.assertRaisesRegex(self.h.frappe.ValidationError, "POS-AUTH-CHANGED"):
            self.mod.adjust_closed_check(
                inv.name,
                [{"mode_of_payment": "Cash", "amount": 50000.0}],
                reason="REOPEN-TENDER",
                approval_token=oa_tok,
            )

        res = self.mod.adjust_closed_check(inv.name, [], reason="REOPEN-TENDER", on_account=1, approval_token=oa_tok)
        rev = self.h.invoices[res["reversal_return"]]
        rep = self.h.invoices[res["replacement_invoice"]]

        self.assertEqual([(p.mode_of_payment, float(p.amount)) for p in rev.payments], [("Cash", -50000.0)])
        self.assertEqual(rep.paid_amount, 0.0)
        self.assertEqual(rep.outstanding_amount, 50000.0)
        self.assertEqual(rep.status, "Unpaid")
        # Keeps 1 zero-amount native payment row pre-submit so ERPNext validate_mode_of_payment() passes
        self.assertEqual(len(rep.payments), 1)
        self.assertEqual(float(rep.payments[0].amount), 0.0)
        self.assertTrue(getattr(rep.flags, "pos_verified_on_account_checked", False))
        self.assertEqual(rep.get("naming_series"), "THI")
        self.assertEqual(rep.get("restaurant"), "Tankhill Inn")
        self.assertEqual(res["after"]["payments"], [])
        self.assertTrue(res["after"]["on_account"])
        self.assertEqual(res["after"]["status"], "Unpaid")
        self.assertIn("Acme Corp", self.h.locked_customers)

    def test_adjust_cash_to_on_account_over_limit_requires_pin_without_burning_adjust_token(self):
        """Defect 2: over-limit Cash -> On Account requires consumed on_account_over_limit PIN bound to orig.name."""
        self.h.frappe.session.user = "cashier@example.test"
        self._configure_credit_customer("Acme Corp", limit=60000.0, gl_balance=30000.0)
        inv = self.h.add_closed_check("POS-OA-OVER-1", customer="Acme Corp")

        oa_claim = {
            "original_invoice": inv.name,
            "payments": [],
            "tip_amount": 0.0,
            "credit_and_rebill": 0,
            "reason": "REOPEN-TENDER",
            "note": "",
            "on_account": 1,
            "customer": "Acme Corp",
        }
        adj_tok = self.h.override.mint_token(
            "cashier@example.test", "manager@example.test", "Till A", "adjust_closed_check", inv.name, oa_claim
        )

        # 1) Missing on_account_approval -> CREDIT-004 + POS-AUTH-REQUIRED BEFORE burning adj_tok or writing
        with self.assertRaisesRegex(self.h.frappe.ValidationError, r"CREDIT-004.*POS-AUTH-REQUIRED"):
            self.mod.adjust_closed_check(inv.name, [], reason="REOPEN-TENDER", on_account=1, approval_token=adj_tok)
        self.assertEqual(self._inserted_returns(), [])
        self.assertEqual(self.h.op_log, [])

        # 2) Valid on_account_over_limit token bound to orig.name succeeds using the SAME unburned adj_tok!
        credit_claim = {
            "customer": "Acme Corp",
            "company": "Hotel Co",
            "proposed": 50000.0,
            "projected": 80000.0,
            "limit": 60000.0,
            "currency": "UGX",
            "reason": "VIP corporate banquet",
        }
        credit_tok = self.h.override.mint_token(
            "cashier@example.test", "manager@example.test", "Till A", "on_account_over_limit", inv.name, credit_claim
        )
        res = self.mod.adjust_closed_check(
            inv.name,
            [],
            reason="REOPEN-TENDER",
            on_account=1,
            approval_token=adj_tok,
            on_account_approval=credit_tok,
            on_account_reason="VIP corporate banquet",
        )
        rep = self.h.invoices[res["replacement_invoice"]]
        self.assertEqual(rep.status, "Unpaid")
        self.assertEqual(rep.custom_override_approver, "manager@example.test")
        self.assertEqual(rep.custom_override_reason, "VIP corporate banquet")
        self.assertTrue(getattr(rep.flags, "pos_verified_on_account_checked", False))
        self.assertEqual(
            getattr(rep.flags, "pos_verified_on_account_override", None),
            ("Acme Corp", 50000.0, 60000.0, 80000.0),
        )

    def test_r2_p2_1_invalid_on_account_approval_does_not_burn_adjust_token(self):
        """R2 P2-1: expired/consumed/wrong-claim/wrong-ref/wrong-requester on_account_approval fails BEFORE burning adjust_closed_check."""
        self.h.frappe.session.user = "cashier@example.test"
        self._configure_credit_customer("Acme Corp", limit=60000.0, gl_balance=30000.0)
        inv = self.h.add_closed_check("POS-OA-NOBURN-R2", customer="Acme Corp")

        oa_claim = {
            "original_invoice": inv.name,
            "payments": [],
            "tip_amount": 0.0,
            "credit_and_rebill": 0,
            "reason": "REOPEN-TENDER",
            "note": "",
            "on_account": 1,
            "customer": "Acme Corp",
        }
        adj_tok = self.h.override.mint_token(
            "cashier@example.test", "manager@example.test", "Till A", "adjust_closed_check", inv.name, oa_claim
        )
        valid_credit_claim = {
            "customer": "Acme Corp",
            "company": "Hotel Co",
            "proposed": 50000.0,
            "projected": 80000.0,
            "limit": 60000.0,
            "currency": "UGX",
            "reason": "VIP corporate banquet",
        }

        expired_tok = self.h.override.mint_token(
            "cashier@example.test", "manager@example.test", "Till A", "on_account_over_limit",
            inv.name, valid_credit_claim, expired=True,
        )
        consumed_tok = self.h.override.mint_token(
            "cashier@example.test", "manager@example.test", "Till A", "on_account_over_limit",
            inv.name, valid_credit_claim,
        )
        self.h.override._tokens[consumed_tok]["consumed"] = True
        wrong_claim_tok = self.h.override.mint_token(
            "cashier@example.test", "manager@example.test", "Till A", "on_account_over_limit",
            inv.name, {**valid_credit_claim, "projected": 79999.0},
        )
        wrong_ref_tok = self.h.override.mint_token(
            "cashier@example.test", "manager@example.test", "Till A", "on_account_over_limit",
            "POS-OTHER-CHECK", valid_credit_claim,
        )
        wrong_req_tok = self.h.override.mint_token(
            "manager2@example.test", "manager@example.test", "Till A", "on_account_over_limit",
            inv.name, valid_credit_claim,
        )

        bad_cases = [
            ("expired", expired_tok, "POS-AUTH-EXPIRED"),
            ("consumed", consumed_tok, "POS-AUTH-EXPIRED"),
            ("wrong_claim", wrong_claim_tok, "POS-AUTH-CHANGED"),
            ("wrong_reference", wrong_ref_tok, "POS-AUTH-CHANGED"),
            ("wrong_requester", wrong_req_tok, "POS-AUTH-CHANGED"),
        ]
        for label, bad_tok, expected_code in bad_cases:
            with self.subTest(case=label):
                with self.assertRaisesRegex(self.h.frappe.ValidationError, expected_code):
                    self.mod.adjust_closed_check(
                        inv.name,
                        [],
                        reason="REOPEN-TENDER",
                        on_account=1,
                        approval_token=adj_tok,
                        on_account_approval=bad_tok,
                        on_account_reason="VIP corporate banquet",
                    )
                self.assertFalse(
                    self.h.override._tokens[adj_tok]["consumed"],
                    f"adjust_closed_check token must NOT be burned when on_account_approval fails ({label})",
                )
                self.assertEqual(self._inserted_returns(), [])
                self.assertEqual(self.h.op_log, [])

        # Retry with the EXACT SAME unburned adj_tok + a valid credit token succeeds!
        good_credit_tok = self.h.override.mint_token(
            "cashier@example.test", "manager@example.test", "Till A", "on_account_over_limit",
            inv.name, valid_credit_claim,
        )
        res = self.mod.adjust_closed_check(
            inv.name,
            [],
            reason="REOPEN-TENDER",
            on_account=1,
            approval_token=adj_tok,
            on_account_approval=good_credit_tok,
            on_account_reason="VIP corporate banquet",
        )
        self.assertEqual(self.h.invoices[res["replacement_invoice"]].status, "Unpaid")
        self.assertTrue(self.h.override._tokens[adj_tok]["consumed"])
        self.assertTrue(self.h.override._tokens[good_credit_tok]["consumed"])

    def test_adjust_from_on_account_to_cash_reopen_and_on_account_no_double_count(self):
        """Defect 2: Unpaid On Account -> Cash & Reopen handle empty payments cleanly; On Account -> On Account avoids double-counting."""
        self.h.frappe.session.user = "manager2@example.test"
        self._configure_credit_customer("Acme Corp", limit=50000.0, gl_balance=0.0)

        # Case 1: Unpaid On Account -> Cash
        unpaid_inv = self.h.add_closed_check(
            "POS-OA-TO-CASH",
            customer="Acme Corp",
            payments=[],
            status="Unpaid",
            outstanding_amount=50000.0,
        )
        res_cash = self.mod.adjust_closed_check(
            unpaid_inv.name,
            [{"mode_of_payment": "Cash", "amount": 50000.0}],
            reason="REOPEN-TENDER",
        )
        rev_cash = self.h.invoices[res_cash["reversal_return"]]
        rep_cash = self.h.invoices[res_cash["replacement_invoice"]]
        # Reversal keeps 1 zero-amount payment row for validate_mode_of_payment() with ZERO negative cash payout
        self.assertEqual(len(rev_cash.payments), 1)
        self.assertEqual(float(rev_cash.payments[0].amount), 0.0)
        self.assertEqual(rev_cash.paid_amount, 0.0)
        self.assertEqual([(p.mode_of_payment, float(p.amount)) for p in rep_cash.payments], [("Cash", 50000.0)])
        self.assertEqual(rep_cash.status, "Paid")
        self.assertEqual(res_cash["before"]["payments"], [])
        self.assertEqual(res_cash["before"]["status"], "Unpaid")

        # Case 2: Reopen an Unpaid On Account check -> reversal has 1 zero-amount row, zero negative cash
        unpaid_reopen = self.h.add_closed_check(
            "POS-OA-REOPEN",
            customer="Acme Corp",
            payments=[],
            status="Unpaid",
            outstanding_amount=50000.0,
        )
        res_reopen = self.mod.reopen_closed_check(unpaid_reopen.name, reason="REOPEN-SPLIT")
        rev_reopen = self.h.invoices[res_reopen["reversal_return"]]
        self.assertEqual(len(rev_reopen.payments), 1)
        self.assertEqual(float(rev_reopen.payments[0].amount), 0.0)
        self.assertEqual(rev_reopen.paid_amount, 0.0)

        # Case 3: Unpaid On Account (50k) with limit exactly 50k -> On Account adjust must NOT double-count (50k + 50k = 100k)!
        unpaid_same = self.h.add_closed_check(
            "POS-OA-SAME-LIMIT",
            customer="Acme Corp",
            payments=[],
            status="Unpaid",
            outstanding_amount=50000.0,
        )
        res_same = self.mod.adjust_closed_check(unpaid_same.name, [], reason="REOPEN-TENDER", on_account=1)
        self.assertEqual(self.h.invoices[res_same["replacement_invoice"]].status, "Unpaid")

        # Case 4: Unpaid On Account (50k) with limit 50k + tip 2000 -> projected 52k > 50k -> refuses CREDIT-004!
        unpaid_tip = self.h.add_closed_check(
            "POS-OA-TIP-OVER",
            customer="Acme Corp",
            payments=[],
            status="Unpaid",
            outstanding_amount=50000.0,
        )
        # Clear prior replacement's outstanding so only unpaid_tip (50k) exists in AR
        self.h.invoices[res_same["replacement_invoice"]].outstanding_amount = 0.0
        with self.assertRaisesRegex(self.h.frappe.ValidationError, r"CREDIT-004.*POS-AUTH-REQUIRED"):
            self.mod.adjust_closed_check(unpaid_tip.name, [], reason="REOPEN-TENDER", tip_amount=2000.0, on_account=1)

    def test_get_returnable_check_exposes_on_account_metadata(self):
        """Defect 2: get_returnable_check exposes is_on_account and on_account credit metadata."""
        self.h.frappe.session.user = "manager2@example.test"

        # 1) allow_partial_payment=0 -> on_account is None
        self.h.profiles["Till A"].allow_partial_payment = 0
        inv_disabled = self.h.add_closed_check("POS-RET-OA-OFF")
        info_off = self.mod.get_returnable_check(inv_disabled.name)
        self.assertIsNone(info_off["on_account"])
        self.assertFalse(info_off["is_on_account"])

        # 2) allow_partial_payment=1 + named eligible customer
        self._configure_credit_customer("Acme Corp", limit=100000.0, gl_balance=25000.0)
        inv_named = self.h.add_closed_check("POS-RET-OA-NAMED", customer="Acme Corp")
        info_named = self.mod.get_returnable_check(inv_named.name)
        self.assertFalse(info_named["is_on_account"])
        self.assertTrue(info_named["on_account"]["enabled"])
        self.assertTrue(info_named["on_account"]["selectable"])
        self.assertTrue(info_named["on_account"]["eligible"])
        self.assertEqual(info_named["on_account"]["limit"], 100000.0)
        self.assertEqual(info_named["on_account"]["balance"], 25000.0)
        self.assertEqual(info_named["on_account"]["available"], 75000.0)
        self.assertEqual(info_named["on_account"]["currency"], "UGX")

        # 3) allow_partial_payment=1 + walk-in customer -> selectable=False, is_default_customer=True
        inv_walkin = self.h.add_closed_check("POS-RET-OA-WALKIN", customer="Walk-in")
        info_walkin = self.mod.get_returnable_check(inv_walkin.name)
        self.assertTrue(info_walkin["on_account"]["enabled"])
        self.assertFalse(info_walkin["on_account"]["selectable"])
        self.assertTrue(info_walkin["on_account"]["is_default_customer"])
        self.assertEqual(info_walkin["on_account"]["reason_code"], "CREDIT-001")

        # 4) allow_partial_payment=1 + credit-hold named customer -> selectable=True, eligible=False, CREDIT-005
        self._configure_credit_customer("Hold Corp", limit=100000.0, is_frozen=1)
        inv_hold = self.h.add_closed_check("POS-RET-OA-HOLD", customer="Hold Corp")
        info_hold = self.mod.get_returnable_check(inv_hold.name)
        self.assertTrue(info_hold["on_account"]["selectable"])
        self.assertFalse(info_hold["on_account"]["eligible"])
        self.assertTrue(info_hold["on_account"]["credit_hold"])
        self.assertEqual(info_hold["on_account"]["reason_code"], "CREDIT-005")

        # 5) Already Unpaid check -> is_on_account=True and balance excludes orig (no double-count)
        self._configure_credit_customer("Acme Corp", limit=100000.0, gl_balance=25000.0)
        inv_unpaid = self.h.add_closed_check(
            "POS-RET-OA-UNPAID",
            customer="Acme Corp",
            payments=[],
            status="Unpaid",
            outstanding_amount=50000.0,
        )
        info_unpaid = self.mod.get_returnable_check(inv_unpaid.name)
        self.assertTrue(info_unpaid["is_on_account"])
        self.assertEqual(info_unpaid["on_account"]["balance"], 25000.0)
        self.assertEqual(info_unpaid["on_account"]["available"], 75000.0)

    def test_post_midnight_tankhill_business_date_and_stamps_custom_business_date(self):
        """Defect 3: post-midnight checks (with & without custom_business_date) pass and stamp custom_business_date on rev/rep/reopened."""
        self.h.frappe.session.user = "manager2@example.test"
        self.h.configure_cutoff("04:00:00")
        self.h.set_open_shifts([
            Doc(
                name="POS-OPE-TANKHILL-1",
                pos_profile="Till A",
                period_start_date="2026-12-18 09:21:00",
                posting_date="2026-12-18",
                custom_business_date="2026-12-18",
                docstatus=1,
                status="Open",
            )
        ])

        # Scenario 1: Check settled 2026-12-18 23:28, reopened & adjusted at 2026-12-19 00:04 (stamped & unstamped)
        self.set_now(datetime(2026, 12, 19, 0, 4, 0))
        for suffix, stamped_bd in (("STAMPED", "2026-12-18"), ("UNSTAMPED", None)):
            with self.subTest(case=f"pre_midnight_{suffix}"):
                inv_r = self.h.add_closed_check(
                    f"THI-PRE-REOP-{suffix}",
                    posting_date="2026-12-18",
                    posting_time="23:28:00",
                    custom_business_date=stamped_bd,
                )
                res_r = self.mod.reopen_closed_check(inv_r.name, reason="REOPEN-SPLIT")
                rev_r = self.h.invoices[res_r["reversal_return"]]
                reop_r = self.h.invoices[res_r["reopened_invoice"]]
                self.assertEqual(rev_r.posting_date, "2026-12-19")
                self.assertEqual(reop_r.posting_date, "2026-12-19")
                self.assertEqual(rev_r.get("custom_business_date"), "2026-12-18")
                self.assertEqual(reop_r.get("custom_business_date"), "2026-12-18")

                inv_a = self.h.add_closed_check(
                    f"THI-PRE-ADJ-{suffix}",
                    posting_date="2026-12-18",
                    posting_time="23:28:00",
                    custom_business_date=stamped_bd,
                )
                res_a = self.mod.adjust_closed_check(
                    inv_a.name,
                    [{"mode_of_payment": "Card", "amount": 50000.0}],
                    reason="REOPEN-TENDER",
                )
                rev_a = self.h.invoices[res_a["reversal_return"]]
                rep_a = self.h.invoices[res_a["replacement_invoice"]]
                self.assertEqual(rev_a.get("custom_business_date"), "2026-12-18")
                self.assertEqual(rep_a.get("custom_business_date"), "2026-12-18")

        # Scenario 2: Check settled post-midnight 2026-12-19 00:10, adjusted at 2026-12-19 00:20 (stamped & unstamped)
        self.set_now(datetime(2026, 12, 19, 0, 20, 0))
        for suffix, stamped_bd in (("STAMPED", "2026-12-18"), ("UNSTAMPED", None)):
            with self.subTest(case=f"post_midnight_{suffix}"):
                inv_p = self.h.add_closed_check(
                    f"THI-POST-ADJ-{suffix}",
                    posting_date="2026-12-19",
                    posting_time="00:10:00",
                    custom_business_date=stamped_bd,
                )
                # check_business_date with cutoff derives 2026-12-18 (NOT raw calendar 2026-12-19!)
                self.assertEqual(
                    self.business_date.check_business_date(inv_p, cutoff=time(4, 0, 0)),
                    "2026-12-18",
                )
                res_p = self.mod.adjust_closed_check(
                    inv_p.name,
                    [{"mode_of_payment": "Card", "amount": 50000.0}],
                    reason="REOPEN-TENDER",
                )
                rev_p = self.h.invoices[res_p["reversal_return"]]
                rep_p = self.h.invoices[res_p["replacement_invoice"]]
                self.assertEqual(rev_p.posting_date, "2026-12-19")
                self.assertEqual(rep_p.posting_date, "2026-12-19")
                self.assertEqual(rev_p.get("custom_business_date"), "2026-12-18")
                self.assertEqual(rep_p.get("custom_business_date"), "2026-12-18")

        # Scenario 3: Unstamped check posted BEFORE 04:00 cutoff on 2026-12-18 (business_day = 2026-12-17)
        # under a rolled shift pinned to 2026-12-18 must be refused with POS-REOPEN-PREVIOUS-DAY!
        self.h.set_open_shifts([
            Doc(
                name="POS-OPE-ROLLED-CUTOFF",
                pos_profile="Till A",
                period_start_date="2026-12-18 02:00:00",
                posting_date="2026-12-18",
                custom_business_date="2026-12-18",
                docstatus=1,
                status="Open",
            )
        ])
        self.set_now(datetime(2026, 12, 18, 10, 0, 0))
        inv_prev = self.h.add_closed_check(
            "THI-PRE-CUTOFF-PREV-DAY",
            posting_date="2026-12-18",
            posting_time="03:30:00",
            custom_business_date=None,
        )
        self.assertEqual(
            self.business_date.check_business_date(inv_prev, cutoff=time(4, 0, 0)),
            "2026-12-17",
        )
        with self.assertRaisesRegex(self.h.frappe.ValidationError, "POS-REOPEN-PREVIOUS-DAY"):
            self.mod.adjust_closed_check(
                inv_prev.name,
                [{"mode_of_payment": "Card", "amount": 50000.0}],
                reason="REOPEN-TENDER",
            )

    def test_on_account_adjust_backend_translations_present_in_all_locales(self):
        """New On Account adjust backend strings exist and are translated in en, ar, es, fr."""
        import csv

        sources = [
            "Partial payments with On Account can't be used in Adjust tender / tip. Use Reopen check.",
        ]
        translations_dir = Path(__file__).resolve().parents[1] / "translations"
        for lang in ("en", "ar", "es", "fr"):
            with (translations_dir / f"{lang}.csv").open(encoding="utf-8", newline="") as fh:
                rows = {row[0]: row[1] for row in csv.reader(fh) if len(row) >= 2}
            for src in sources:
                self.assertIn(src, rows, f"missing translation in {lang}.csv: {src}")
                self.assertTrue(rows[src].strip(), f"empty translation in {lang}.csv: {src}")
                if lang != "en":
                    self.assertNotEqual(rows[src].strip(), src, f"untranslated in {lang}.csv: {src}")

    # ------------------------------------------------------------------
    # Tankhill Inn Incident (THI00254 -> THI00265):
    # Split checks carry multiple identical-signature scoped tax rows under
    # custom_split_balance. Reversal returns and replacement checks do NOT
    # carry custom_split_balance / ury_split_tax_scopes, so cloning those
    # rows verbatim multiplies VAT (e.g. 4 x 18% = 72%).
    # ------------------------------------------------------------------

    def test_reopen_split_check_with_duplicate_scoped_vat_rows_collapses_reversal_and_reopened_taxes(self):
        """Reopening a split check with 4 scoped VAT 18% inclusive rows collapses both rev & reopened to 1 VAT row."""
        self.h.frappe.session.user = "manager2@example.test"
        items = [
            {"name": "R1", "item_code": "EX0001", "item_name": "Water", "qty": 1, "rate": 6000.0, "item_tax_rate": '{"VAT - THI": 18.0}'},
            {"name": "R2", "item_code": "MN0032", "item_name": "Main", "qty": 1, "rate": 47000.0, "item_tax_rate": '{"VAT - THI": 18.0}'},
            {"name": "R3", "item_code": "THI-FOOD-017", "item_name": "Platter", "qty": 1, "rate": 49000.0, "item_tax_rate": '{"VAT - THI": 18.0}'},
            {"name": "R4", "item_code": "SH0002", "item_name": "Fries", "qty": 1, "rate": 10000.0, "item_tax_rate": '{"VAT - THI": 18.0}'},
            {"name": "R5", "item_code": "TT0001", "item_name": "Tea 1", "qty": 1, "rate": 13000.0, "item_tax_rate": '{"VAT - THI": 18.0}'},
            {"name": "R6", "item_code": "TT0002", "item_name": "Tea 2", "qty": 1, "rate": 10000.0, "item_tax_rate": '{"VAT - THI": 18.0}'},
            {"name": "R7", "item_code": "SD0001", "item_name": "Soda", "qty": 1, "rate": 5000.0, "item_tax_rate": '{"VAT - THI": 18.0}'},
        ]
        inv = self.h.add_closed_check(
            "THI00254",
            grand_total=140000.0,
            payments=[{"mode_of_payment": "Cash", "amount": 140000.0}],
            naming_series="THI",
            restaurant="Tankhill Inn",
        )
        inv.items = [
            Doc(
                name=r["name"], item_code=r["item_code"], item_name=r["item_name"],
                qty=float(r["qty"]), rate=float(r["rate"]), amount=float(r["rate"]),
                uom="Nos", warehouse="Kitchen - HC", income_account="Sales - HC",
                cost_center="Restaurant - HC", ury_held=0, item_tax_rate=r["item_tax_rate"],
            )
            for r in items
        ]
        inv.taxes = [
            Doc(idx=1, charge_type="On Net Total", account_head="VAT - THI", description="VAT 18%", rate=18.0, tax_amount=8085.0, included_in_print_rate=1, cost_center="Main - THI"),
            Doc(idx=2, charge_type="On Net Total", account_head="VAT - THI", description="VAT 18%", rate=18.0, tax_amount=7475.0, included_in_print_rate=1, cost_center="Main - THI"),
            Doc(idx=3, charge_type="On Net Total", account_head="VAT - THI", description="VAT 18%", rate=18.0, tax_amount=1525.0, included_in_print_rate=1, cost_center="Main - THI"),
            Doc(idx=4, charge_type="On Net Total", account_head="VAT - THI", description="VAT 18%", rate=18.0, tax_amount=4271.0, included_in_print_rate=1, cost_center="Main - THI"),
        ]
        inv.net_total = 118644.0
        inv.total_taxes_and_charges = 21356.0
        inv.grand_total = inv.rounded_total = 140000.0
        inv.custom_split_balance = json.dumps({
            "items": {r["name"]: {"qty": 1, "amount": r["rate"]} for r in items},
            "taxes": [{"account_head": "VAT - THI", "charge_type": "On Net Total", "rate": 18.0, "included_in_print_rate": 1} for _ in range(4)],
            "details": [
                {"item": "R1", "tax": 0, "amount": 915.0},
                {"item": "R2", "tax": 0, "amount": 7170.0},
                {"item": "R3", "tax": 1, "amount": 7475.0},
                {"item": "R4", "tax": 2, "amount": 1525.0},
                {"item": "R5", "tax": 3, "amount": 1983.0},
                {"item": "R6", "tax": 3, "amount": 1525.0},
                {"item": "R7", "tax": 3, "amount": 763.0},
            ],
        })

        res = self.mod.reopen_closed_check(inv.name, reason="REOPEN-TENDER")
        rev = self.h.invoices[res["reversal_return"]]
        reopened = self.h.invoices[res["reopened_invoice"]]

        self.assertEqual(len(rev.taxes), 1)
        self.assertEqual(rev.taxes[0].account_head, "VAT - THI")
        self.assertEqual(rev.taxes[0].charge_type, "On Net Total")
        self.assertEqual(float(rev.taxes[0].rate), 18.0)
        self.assertEqual(int(rev.taxes[0].included_in_print_rate), 1)
        self.assertEqual(float(rev.taxes[0].tax_amount), -21356.0)
        # Effective inclusive VAT rate on the unsplit reversal must remain 18%, never 72%
        self.assertEqual(sum(float(t.rate) for t in rev.taxes if int(t.included_in_print_rate) == 1), 18.0)

        self.assertEqual(len(reopened.taxes), 1)
        self.assertEqual(reopened.taxes[0].account_head, "VAT - THI")
        self.assertEqual(float(reopened.taxes[0].rate), 18.0)
        self.assertEqual(int(reopened.taxes[0].included_in_print_rate), 1)
        self.assertEqual(float(reopened.taxes[0].tax_amount), 21356.0)

    def test_adjust_split_check_collapses_duplicate_vat_and_chained_service_charge_while_preserving_distinct_taxes(self):
        """Adjusting a split check collapses duplicate VAT + Actual Service Charge + remaps row_id, while keeping distinct taxes & tips intact."""
        self.h.custom_fields_present.discard(("POS Invoice", "tip_amount"))
        self.h.custom_fields_present.add(("POS Invoice", "custom_charged_tip"))
        self.h.custom_fields_present.add(("POS Invoice", "custom_tip_server"))
        self.h.profiles["Till A"].custom_tips_payable_account = "Tips Payable - HC"
        self.h.frappe.session.user = "manager2@example.test"

        # (a) 4x duplicate VAT + Charged Tip -> 1 VAT + 1 Tip on both rev and rep
        inv = self.h.add_closed_check(
            "THI-SPLIT-TIP",
            grand_total=140000.0,
            payments=[{"mode_of_payment": "Cash", "amount": 145000.0}],
            tip_amount=5000.0,
        )
        inv._d.pop("tip_amount", None)
        inv.custom_charged_tip = 5000.0
        inv.taxes = [
            Doc(idx=1, charge_type="On Net Total", account_head="VAT - THI", description="VAT 18%", rate=18.0, tax_amount=8085.0, included_in_print_rate=1),
            Doc(idx=2, charge_type="On Net Total", account_head="VAT - THI", description="VAT 18%", rate=18.0, tax_amount=7475.0, included_in_print_rate=1),
            Doc(idx=3, charge_type="On Net Total", account_head="VAT - THI", description="VAT 18%", rate=18.0, tax_amount=5796.0, included_in_print_rate=1),
            Doc(idx=4, charge_type="Actual", account_head="Tips Payable - HC", description="Charged Tip", rate=0.0, tax_amount=5000.0, included_in_print_rate=0),
        ]
        inv.grand_total = inv.rounded_total = 145000.0
        inv.custom_split_balance = '{"items":{},"taxes":[],"details":[]}'

        res = self.mod.adjust_closed_check(
            inv.name,
            [{"mode_of_payment": "Card", "amount": 147000.0}],
            reason="REOPEN-TENDER",
            tip_amount=7000.0,
        )
        rev = self.h.invoices[res["reversal_return"]]
        rep = self.h.invoices[res["replacement_invoice"]]
        self.assertEqual(len(rev.taxes), 2)
        self.assertEqual([(t.account_head, float(t.tax_amount)) for t in rev.taxes], [("VAT - THI", -21356.0), ("Tips Payable - HC", -5000.0)])
        self.assertEqual(len(rep.taxes), 2)
        self.assertEqual([(t.account_head, float(t.tax_amount)) for t in rep.taxes], [("VAT - THI", 21356.0), ("Tips Payable - HC", 7000.0)])

        # (b) Split check with duplicate Actual Service Charge + dependent On Previous Row Amount VAT -> remaps row_id cleanly!
        inv_sc = self.h.add_closed_check(
            "THI-SPLIT-SC-CHAIN",
            grand_total=50000.0,
            payments=[{"mode_of_payment": "Cash", "amount": 55900.0}],
        )
        inv_sc.taxes = [
            Doc(idx=1, charge_type="Actual", account_head="Service Charge - THI", description="Service Charge", rate=0.0, tax_amount=3000.0, included_in_print_rate=0, custom_pos_charge_kind="Service Charge"),
            Doc(idx=2, charge_type="On Previous Row Amount", row_id="1", account_head="VAT - THI", description="VAT on SC", rate=18.0, tax_amount=540.0, included_in_print_rate=0, custom_pos_charge_kind="Service Charge Tax"),
            Doc(idx=3, charge_type="Actual", account_head="Service Charge - THI", description="Service Charge", rate=0.0, tax_amount=2000.0, included_in_print_rate=0, custom_pos_charge_kind="Service Charge"),
            Doc(idx=4, charge_type="On Previous Row Amount", row_id="3", account_head="VAT - THI", description="VAT on SC", rate=18.0, tax_amount=360.0, included_in_print_rate=0, custom_pos_charge_kind="Service Charge Tax"),
        ]
        inv_sc.grand_total = inv_sc.rounded_total = 55900.0
        inv_sc.custom_split_balance = '{"items":{},"taxes":[],"details":[]}'

        res_sc = self.mod.adjust_closed_check(
            inv_sc.name,
            [{"mode_of_payment": "Card", "amount": 55900.0}],
            reason="REOPEN-TENDER",
        )
        rev_sc = self.h.invoices[res_sc["reversal_return"]]
        rep_sc = self.h.invoices[res_sc["replacement_invoice"]]
        self.assertEqual(len(rev_sc.taxes), 2)
        self.assertEqual(rev_sc.taxes[0].charge_type, "Actual")
        self.assertEqual(float(rev_sc.taxes[0].tax_amount), -5000.0)
        self.assertEqual(rev_sc.taxes[1].charge_type, "On Previous Row Amount")
        self.assertEqual(str(rev_sc.taxes[1].row_id), "1")
        self.assertEqual(float(rev_sc.taxes[1].tax_amount), -900.0)
        self.assertEqual(len(rep_sc.taxes), 2)
        self.assertEqual(float(rep_sc.taxes[0].tax_amount), 5000.0)
        self.assertEqual(str(rep_sc.taxes[1].row_id), "1")
        self.assertEqual(float(rep_sc.taxes[1].tax_amount), 900.0)

        # (c) Legitimate non-split multi-tax check (distinct accounts + two distinct Actual fees on same account) stays intact!
        inv_multi = self.h.add_closed_check(
            "THI-MULTI-DISTINCT",
            grand_total=50000.0,
            payments=[{"mode_of_payment": "Cash", "amount": 66000.0}],
        )
        inv_multi.taxes = [
            Doc(idx=1, charge_type="On Net Total", account_head="VAT - THI", description="VAT 18%", rate=18.0, tax_amount=7627.0, included_in_print_rate=1),
            Doc(idx=2, charge_type="On Net Total", account_head="Catering Levy - THI", description="Catering Levy 2%", rate=2.0, tax_amount=1000.0, included_in_print_rate=0),
            Doc(idx=3, charge_type="Actual", account_head="Fees - THI", description="Corkage Fee", rate=0.0, tax_amount=10000.0, included_in_print_rate=0),
            Doc(idx=4, charge_type="Actual", account_head="Fees - THI", description="Delivery Fee", rate=0.0, tax_amount=5000.0, included_in_print_rate=0),
        ]
        inv_multi.grand_total = inv_multi.rounded_total = 66000.0

        res_multi = self.mod.adjust_closed_check(
            inv_multi.name,
            [{"mode_of_payment": "Card", "amount": 66000.0}],
            reason="REOPEN-TENDER",
        )
        rev_multi = self.h.invoices[res_multi["reversal_return"]]
        rep_multi = self.h.invoices[res_multi["replacement_invoice"]]
        self.assertEqual(len(rev_multi.taxes), 4)
        self.assertEqual(
            [(t.account_head, t.description, float(t.tax_amount)) for t in rev_multi.taxes],
            [
                ("VAT - THI", "VAT 18%", -7627.0),
                ("Catering Levy - THI", "Catering Levy 2%", -1000.0),
                ("Fees - THI", "Corkage Fee", -10000.0),
                ("Fees - THI", "Delivery Fee", -5000.0),
            ],
        )
        self.assertEqual(len(rep_multi.taxes), 4)

        # (d) Split check merging two rate rows on the same account where every item carries item_tax_rate -> collapses to 1 row
        inv_mixed = self.h.add_closed_check(
            "THI-SPLIT-MIXED-RATE",
            grand_total=69000.0,
            payments=[{"mode_of_payment": "Cash", "amount": 69000.0}],
        )
        inv_mixed.items = [
            Doc(name="R1", item_code="FOOD", item_name="Food", qty=1.0, rate=59000.0, amount=59000.0, uom="Nos", warehouse="Kitchen - HC", income_account="Sales - HC", cost_center="Restaurant - HC", ury_held=0, item_tax_rate='{"VAT - THI": 18.0}'),
            Doc(name="R2", item_code="BOOK", item_name="Book", qty=1.0, rate=10000.0, amount=10000.0, uom="Nos", warehouse="Kitchen - HC", income_account="Sales - HC", cost_center="Restaurant - HC", ury_held=0, item_tax_rate='{"VAT - THI": 0.0}'),
        ]
        inv_mixed.taxes = [
            Doc(idx=1, charge_type="On Net Total", account_head="VAT - THI", description="VAT 18%", rate=18.0, tax_amount=9000.0, included_in_print_rate=1),
            Doc(idx=2, charge_type="On Net Total", account_head="VAT - THI", description="VAT 0%", rate=0.0, tax_amount=0.0, included_in_print_rate=1),
        ]
        inv_mixed.grand_total = inv_mixed.rounded_total = 69000.0
        inv_mixed.custom_split_balance = '{"items":{},"taxes":[],"details":[]}'

        res_mixed = self.mod.adjust_closed_check(
            inv_mixed.name,
            [{"mode_of_payment": "Card", "amount": 69000.0}],
            reason="REOPEN-TENDER",
        )
        rev_mixed = self.h.invoices[res_mixed["reversal_return"]]
        rep_mixed = self.h.invoices[res_mixed["replacement_invoice"]]
        self.assertEqual(len(rev_mixed.taxes), 1)
        self.assertEqual(float(rev_mixed.taxes[0].tax_amount), -9000.0)
        self.assertEqual(len(rep_mixed.taxes), 1)
        self.assertEqual(float(rep_mixed.taxes[0].tax_amount), 9000.0)

        # (e) R2 P3: Non-split check with TWO identical-description Actual rows preserves BOTH (never collapses non-split Actual)
        inv_same_actual = self.h.add_closed_check(
            "THI-NONSPLIT-SAME-ACTUAL",
            grand_total=50000.0,
            payments=[{"mode_of_payment": "Cash", "amount": 58000.0}],
        )
        inv_same_actual.taxes = [
            Doc(idx=1, charge_type="Actual", account_head="Fees - THI", description="Flat Fee", rate=0.0, tax_amount=5000.0, included_in_print_rate=0),
            Doc(idx=2, charge_type="Actual", account_head="Fees - THI", description="Flat Fee", rate=0.0, tax_amount=3000.0, included_in_print_rate=0),
        ]
        inv_same_actual.grand_total = inv_same_actual.rounded_total = 58000.0
        res_same_actual = self.mod.adjust_closed_check(
            inv_same_actual.name,
            [{"mode_of_payment": "Card", "amount": 58000.0}],
            reason="REOPEN-TENDER",
        )
        rev_sa = self.h.invoices[res_same_actual["reversal_return"]]
        rep_sa = self.h.invoices[res_same_actual["replacement_invoice"]]
        self.assertEqual([(t.description, float(t.tax_amount)) for t in rev_sa.taxes], [("Flat Fee", -5000.0), ("Flat Fee", -3000.0)])
        self.assertEqual([(t.description, float(t.tax_amount)) for t in rep_sa.taxes], [("Flat Fee", 5000.0), ("Flat Fee", 3000.0)])


if __name__ == "__main__":
    unittest.main()
