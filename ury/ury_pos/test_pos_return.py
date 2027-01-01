"""Site-less tests for POS Return / Refund at the till (B5a Slice 2, Matrix row 9, tracker G34).

Covers:
- Full and partial line return against original check (never above sold qty)
- Exact proportional discount & tax in whole UGX shillings (cumulative remainder closure!)
- Native POS return (`is_return=1`, `return_against`, `restaurant_table=None`, `invoice_printed=0`)
- EFRIS credit note reason code mapping on fiscalised checks
- Refund tender rules: same tender by default (net of change_amount), different tender refused
  unless explicitly allowed and bound in manager PIN claim
- Four-eyes: never return own check alone, never self-approve, approver cannot be check actor
- Unreferenced return: default-denied even for `URY Manager` with `return`; allowed ONLY with
  its own configured `POS Profile.custom_unreferenced_return_roles` + distinct manager PIN + reason
- Adversarial cases:
  - Double return (second return exceeding remaining qty refused)
  - Return after shift close / consolidated check posts a return bill dated today in today's open shift
  - Return without an open shift refused ("Open a shift first. The refund is paid out of today's till.")
  - Concurrent return & consolidation (`for_update=True` re-check against in-flight Merge Log / Queued closing)
  - Return of a room charge (Cash/Card refused; Room Charge folio credit allowed preserving `room_number`)
  - Partially paid check (refund tender capped at remaining paid amount; excess reduces outstanding)
  - Split check (return isolated to Split A; Split B untouched)
  - Merged check (Add Check single-invoice merge returns cleanly; legacy `custom_merged_pos_invoice` refused)
  - Other outlet's check refused (`POS-OUTLET-MISMATCH`)
  - Another server's check (cashier needs manager PIN; distinct manager may act alone)
  - Offline replay refused (`POS-OFFLINE-NOT-ALLOWED`)
  - Discounted UGX check (3 x 10,000 - 5,000 flat discount = 25,000 returned 1-by-1 -> 8,333 + 8,334 + 8,333 = 25,000!)
  - Direct REST/Desk mutation bypass on `POS Invoice` return blocked by `validate_invoice` hook
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import sys
import unittest
from datetime import datetime
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[2]


class Doc:
    """Lightweight document double supporting both attribute and key access without shadowing `.items`."""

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

    def mint_token(self, requester, approver, pos_profile, privilege, reference_name, claim):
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
            "claim": claim,
            "consumed": False,
        }
        return tok

    def consume(self, token, privilege, pos_profile, reference_name, claim, *, approval_amount=None, reference_doctype="POS Invoice"):
        entry = self._tokens.get(token)
        if not entry or entry["consumed"]:
            self._h.frappe.throw("Approval expired or already used. [POS-AUTH-EXPIRED]", self._h.frappe.ValidationError)
        if entry["requester"] != self._h.frappe.session.user:
            self._h.frappe.throw("Approval requester mismatch. [POS-AUTH-CHANGED]", self._h.frappe.ValidationError)
        if entry["approver"] == self._h.frappe.session.user:
            self._h.frappe.throw("Self-approval is not allowed. [POS-AUTH-SELF]", self._h.frappe.PermissionError)
        if (
            entry["privilege"] != privilege
            or entry["pos_profile"] != pos_profile
            or entry["reference_name"] != reference_name
            or entry["claim_hash"] != _canonical_hash(claim)
        ):
            self._h.frappe.throw("Action changed after manager approval. [POS-AUTH-CHANGED]", self._h.frappe.ValidationError)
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
        return SimpleNamespace(approver=entry["approver"], requester=entry["requester"])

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


class ReturnHarness:
    def __init__(self):
        self.user_roles = {
            "cashier@example.test": ["URY Cashier"],
            "waiter1@example.test": ["URY Waiter"],
            "waiter2@example.test": ["URY Waiter"],
            "manager@example.test": ["URY Manager", "URY Cashier"],
            "manager2@example.test": ["URY Manager", "URY Cashier"],
            "gm@example.test": ["URY Admin", "URY Manager"],
            "other_branch_mgr@example.test": ["URY Manager"],
            "Administrator": ["System Manager", "URY Admin"],
        }
        self.user_branch = {
            "cashier@example.test": "Branch A",
            "waiter1@example.test": "Branch A",
            "waiter2@example.test": "Branch A",
            "manager@example.test": "Branch A",
            "manager2@example.test": "Branch A",
            "gm@example.test": "Branch A",
            "other_branch_mgr@example.test": "Branch B",
            "Administrator": "Branch A",
        }
        self.profiles = {
            "Till A": Doc(
                name="Till A",
                company="Hotel Co",
                currency="UGX",
                branch="Branch A",
                warehouse="Kitchen - HC",
                cost_center="Restaurant - HC",
                selling_price_list="Standard Selling",
                custom_unreferenced_return_roles="",
                payments=[
                    Doc(mode_of_payment="Cash", default=1),
                    Doc(mode_of_payment="Card", default=0),
                    Doc(mode_of_payment="Mobile Money", default=0),
                    Doc(mode_of_payment="Room Charge", default=0),
                ],
            ),
            "Till USD": Doc(
                name="Till USD",
                company="Hotel Co",
                currency="USD",
                branch="Branch A",
                warehouse="Kitchen - HC",
                cost_center="Restaurant - HC",
                selling_price_list="USD Selling",
                custom_unreferenced_return_roles="",
                payments=[
                    Doc(mode_of_payment="Cash", default=1),
                    Doc(mode_of_payment="Card", default=0),
                ],
            ),
        }
        self.mops = {
            "Cash": Doc(name="Cash", type="Cash"),
            "Card": Doc(name="Card", type="Bank"),
            "Mobile Money": Doc(name="Mobile Money", type="Phone"),
            "Room Charge": Doc(name="Room Charge", type="General"),
        }
        self.items_master = {
            "BURGER": Doc(item_code="BURGER", item_name="Burger", is_stock_item=1, stock_uom="Nos"),
            "BEER": Doc(item_code="BEER", item_name="Beer", is_stock_item=1, stock_uom="Nos"),
            "STEAK": Doc(item_code="STEAK", item_name="Steak", is_stock_item=1, stock_uom="Nos"),
        }
        self.item_prices = {
            ("BURGER", "Standard Selling"): 10000.0,
            ("BEER", "Standard Selling"): 15000.0,
            ("STEAK", "Standard Selling"): 35000.0,
        }
        self.privilege_rules = [
            Doc(company="Hotel Co", pos_profile="", privilege="return", role="URY Manager", may_perform=1, may_authorise=1, requires_reason=1),
            Doc(company="Hotel Co", pos_profile="", privilege="return", role="URY Admin", may_perform=1, may_authorise=1, requires_reason=1),
        ]
        self.reasons = [
            Doc(code="RET-QUALITY", description="Item quality complaint", applies_to="return", requires_note=0, sort_order=50, disabled=0),
            Doc(code="RET-OVERCHARGE", description="Billing error / overcharge", applies_to="return", requires_note=0, sort_order=60, disabled=0),
            Doc(code="OTHER", description="Other", applies_to="", requires_note=1, sort_order=999, disabled=0),
        ]
        self.invoices = {}
        self.open_shifts = None  # None = default open shift today for every profile in self.profiles; list = explicit shifts
        self.closing_entries = []  # [{"name": "PCE-1", "docstatus": 1, "invoices": ["POS-INV-1"]}]
        self.merge_logs = []  # [{"name": "PIML-1", "docstatus": 1, "invoices": ["POS-INV-1"]}]
        self.e_invoices = {}  # invoice_name -> {"irn": ...}
        self.auth_logs = []
        self.for_update_locks = []
        self.on_lock_original = None  # hook for simulating concurrent consolidation race!
        self.naming_series_options = "ACC-PSINV-.YYYY.-\nEXH"
        self.custom_fields_present = {
            ("POS Profile", "custom_unreferenced_return_roles"),
            ("POS Opening Entry", "custom_business_date"),
            ("POS Invoice", "custom_business_date"),
            ("POS Invoice", "custom_return_approver"),
            ("POS Invoice", "cancel_reason"),
            ("POS Invoice", "efris_creditnote_reasoncode"),
            ("POS Invoice", "efris_creditnote_reason"),
            ("POS Invoice", "room_number"),
            ("POS Invoice", "efris_irn"),
            ("POS Invoice", "efris_status"),
            ("POS Invoice", "restaurant"),
        }
        self.frappe = self._build_frappe()
        self.override = ContractOverrideStub(self)

    def add_closed_check(
        self,
        name="POS-INV-1",
        *,
        currency="UGX",
        pos_profile="Till A",
        branch="Branch A",
        waiter="waiter1@example.test",
        cashier="cashier@example.test",
        owner="waiter1@example.test",
        items=None,
        discount_amount=0.0,
        additional_discount_percentage=0.0,
        apply_discount_on="Grand Total",
        taxes=None,
        payments=None,
        change_amount=0.0,
        outstanding_amount=0.0,
        status="Paid",
        docstatus=1,
        consolidated_invoice=None,
        custom_merged_pos_invoice=None,
        room_number=None,
        efris_irn=None,
        efris_status="",
        posting_date="2026-11-24",
        naming_series=None,
        restaurant=None,
    ):
        raw_items = items or [
            {"name": "ROW-1", "item_code": "BURGER", "item_name": "Burger", "qty": 3, "rate": 10000.0, "amount": 30000.0, "uom": "Nos", "warehouse": "Kitchen - HC", "income_account": "Sales - HC", "cost_center": "Restaurant - HC"},
        ]
        item_docs = []
        for idx, it in enumerate(raw_items, start=1):
            d = Doc(
                name=it.get("name", f"ROW-{idx}"),
                item_code=it["item_code"],
                item_name=it.get("item_name", it["item_code"]),
                qty=float(it["qty"]),
                rate=float(it["rate"]),
                amount=float(it.get("amount", float(it["qty"]) * float(it["rate"]))),
                uom=it.get("uom", "Nos"),
                warehouse=it.get("warehouse", "Kitchen - HC"),
                income_account=it.get("income_account", "Sales - HC"),
                cost_center=it.get("cost_center", "Restaurant - HC"),
                ury_held=0,
            )
            item_docs.append(d)

        gross = sum(r.qty * r.rate for r in item_docs)
        tax_docs = [Doc(t) for t in (taxes or [])]
        excl_tax = sum(float(t.get("tax_amount") or 0) for t in tax_docs if int(t.get("included_in_print_rate") or 0) == 0)
        net_total = gross - float(discount_amount)
        grand_total = net_total + excl_tax

        raw_payments = payments if payments is not None else [{"mode_of_payment": "Cash", "amount": grand_total}]
        pay_docs = [Doc(p) for p in raw_payments]
        paid_amount = sum(float(p.amount) for p in pay_docs)

        inv = Doc(
            doctype="POS Invoice",
            name=name,
            company="Hotel Co",
            currency=currency,
            pos_profile=pos_profile,
            branch=branch,
            customer="Walk-in",
            customer_name="Walk-in",
            selling_price_list="Standard Selling",
            posting_date=posting_date,
            posting_time="10:00:00",
            waiter=waiter,
            cashier=cashier,
            owner=owner,
            docstatus=docstatus,
            status=status,
            is_return=0,
            return_against=None,
            invoice_printed=1,
            restaurant_table="T1",
            room_number=room_number,
            consolidated_invoice=consolidated_invoice,
            custom_merged_pos_invoice=custom_merged_pos_invoice,
            efris_irn=efris_irn,
            efris_status=efris_status,
            total=gross,
            net_total=net_total,
            discount_amount=float(discount_amount),
            additional_discount_percentage=float(additional_discount_percentage),
            apply_discount_on=apply_discount_on,
            total_taxes_and_charges=excl_tax,
            grand_total=grand_total,
            rounded_total=grand_total,
            paid_amount=paid_amount,
            change_amount=float(change_amount),
            outstanding_amount=float(outstanding_amount),
            items=item_docs,
            taxes=tax_docs,
            payments=pay_docs,
        )
        if naming_series is not None:
            inv.naming_series = naming_series
        if restaurant is not None:
            inv.restaurant = restaurant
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
        fw.local = SimpleNamespace(message_log=[])
        fw.log_error = MagicMock()

        def _throw(msg, exc=None, **kw):
            fw.local.message_log.append({"message": msg})
            raise (exc or fw.ValidationError)(msg)

        fw.throw = _throw
        fw.get_roles = lambda user=None: list(h.user_roles.get(user or fw.session.user, []))
        fw.has_permission = lambda dt, ptype="read", doc=None, user=None: True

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
                "POS Invoice", "POS Opening Entry", "POS Closing Entry", "POS Closing Entry Detail",
                "POS Invoice Merge Log", "POS Invoice Reference", "E Invoice",
            )

        def _exists(dt, filt=None):
            if dt == "DocType":
                return _table_exists(filt)
            if dt == "POS Invoice":
                return filt if isinstance(filt, str) and filt in h.invoices else None
            if dt == "POS Profile":
                return filt if isinstance(filt, str) and filt in h.profiles else None
            if dt == "Mode of Payment":
                return filt if isinstance(filt, str) and filt in h.mops else None
            if dt == "Item":
                return filt if isinstance(filt, str) and filt in h.items_master else None
            return None

        def _get_value(dt, filters=None, fieldname=None, as_dict=False, **kw):
            if dt == "POS Profile" and isinstance(filters, str):
                p = h.profiles.get(filters)
                if not p:
                    return None
                return p.get(fieldname) if isinstance(fieldname, str) else p
            if dt == "Mode of Payment" and isinstance(filters, str):
                m = h.mops.get(filters)
                return m.get(fieldname) if m and isinstance(fieldname, str) else None
            if dt == "Item" and isinstance(filters, str):
                it = h.items_master.get(filters)
                if not it:
                    return None
                if isinstance(fieldname, str):
                    return it.get(fieldname)
                return Doc({f: it.get(f) for f in fieldname}) if as_dict else tuple(it.get(f) for f in fieldname)
            if dt == "Item Price" and isinstance(filters, dict):
                return h.item_prices.get((filters.get("item_code"), filters.get("price_list")))
            if dt == "E Invoice" and isinstance(filters, dict):
                return h.e_invoices.get(filters.get("invoice"))
            if dt == "POS Invoice" and isinstance(filters, str):
                inv = h.invoices.get(filters)
                if not inv:
                    return None
                return inv.get(fieldname) if isinstance(fieldname, str) else Doc({f: inv.get(f) for f in fieldname})
            return None

        def _get_all(dt, filters=None, fields=None, pluck=None, **kw):
            if dt == "POS Invoice":
                out = []
                for inv in h.invoices.values():
                    if isinstance(filters, dict):
                        ok = True
                        for k, v in filters.items():
                            if isinstance(v, list) and v[0] == "in":
                                if inv.get(k) not in v[1]:
                                    ok = False
                                    break
                            elif inv.get(k) != v:
                                ok = False
                                break
                        if not ok:
                            continue
                    if pluck:
                        out.append(inv.get(pluck))
                    else:
                        out.append(inv)
                return out
            if dt == "POS Opening Entry":
                if h.open_shifts is None:
                    source = [
                        Doc(
                            name=f"POS-OPEN-{prof}",
                            pos_profile=prof,
                            user="cashier@example.test",
                            period_start_date="2026-11-24 08:00:00",
                            posting_date="2026-11-24",
                            custom_business_date="2026-11-24",
                            docstatus=1,
                            status="Open",
                        )
                        for prof in h.profiles
                    ]
                else:
                    source = list(h.open_shifts)
                out = []
                for entry in source:
                    if isinstance(filters, dict) and not all(entry.get(k) == v for k, v in filters.items()):
                        continue
                    out.append(entry.get(pluck) if pluck else entry)
                return out
            if dt == "POS Reason":
                return [r for r in h.reasons if int(r.get("disabled") or 0) == 0]
            return []

        def _sql(query, params=None, as_dict=False):
            q = " ".join(str(query).lower().split())
            if "from `tabpos invoice`" in q and "return_against" in q:
                orig_name = params[0] if isinstance(params, (list, tuple)) else params
                matches = [
                    inv for inv in h.invoices.values()
                    if inv.get("return_against") == orig_name
                    and int(inv.get("is_return") or 0) == 1
                    and int(inv.get("docstatus") or 0) == 1
                ]
                if "for update" in q:
                    h.for_update_locks.append(("prior_returns", orig_name))
                return [{"name": m.name} for m in matches] if as_dict else [(m.name,) for m in matches]
            if "tabpos closing entry" in q:
                orig_name = params[0] if isinstance(params, (list, tuple)) else params
                want_queued = "status = 'queued'" in q
                rows = [
                    ce["name"] for ce in h.closing_entries
                    if ce.get("docstatus") == 1
                    and (not want_queued or ce.get("status") == "Queued")
                    and orig_name in ce.get("invoices", [])
                ]
                return [{"parent": r} for r in rows] if as_dict else [(r,) for r in rows]
            if "tabpos invoice merge log" in q:
                orig_name = params[0] if isinstance(params, (list, tuple)) else params
                allow_draft = "in (0, 1)" in q
                rows = [
                    ml["name"] for ml in h.merge_logs
                    if (ml.get("docstatus") in (0, 1) if allow_draft else ml.get("docstatus") == 1)
                    and orig_name in ml.get("invoices", [])
                ]
                return [{"parent": r} for r in rows] if as_dict else [(r,) for r in rows]
            return []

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
                return _wrap_new_pos_invoice(d)
            if dt == "POS Invoice":
                if for_update:
                    h.for_update_locks.append(("POS Invoice", name))
                    if callable(h.on_lock_original):
                        h.on_lock_original(name)
                if name not in h.invoices:
                    raise fw.DoesNotExistError(name)
                return h.invoices[name]
            if dt == "POS Profile":
                if name not in h.profiles:
                    raise fw.DoesNotExistError(name)
                return h.profiles[name]
            raise fw.DoesNotExistError(f"{dt}:{name}")

        def _wrap_new_pos_invoice(d):
            d.validate_pos_opening_entry = MagicMock()
            d._is_new = True
            d.docstatus = 0
            d.setdefault("items", [])
            d.setdefault("taxes", [])
            d.setdefault("payments", [])

            def _insert(ignore_permissions=False):
                d.name = d.get("name") or f"POS-RET-{len(h.invoices) + 1}"
                d._is_new = False
                # Recompute totals matching ERPNext native behavior for returns
                gross = sum(float(r.qty) * float(r.rate) for r in d.items)
                disc = float(d.get("discount_amount") or 0)
                excl_tax = sum(float(t.get("tax_amount") or 0) for t in d.taxes if int(t.get("included_in_print_rate") or 0) == 0)
                d.total = gross
                d.net_total = gross - disc
                d.total_taxes_and_charges = excl_tax
                d.grand_total = d.net_total + excl_tax
                d.rounded_total = d.grand_total
                d.paid_amount = sum(float(p.amount) for p in d.payments)
                d.outstanding_amount = d.grand_total - d.paid_amount
                h.invoices[d.name] = d
                return d

            def _submit():
                d.docstatus = 1
                d.status = "Return"
                return d

            d.insert = _insert
            d.submit = _submit
            return d

        def _new_doc(dt):
            if dt == "POS Invoice":
                return _wrap_new_pos_invoice(Doc(doctype="POS Invoice"))
            raise NotImplementedError(dt)

        fw.db = SimpleNamespace(
            exists=_exists,
            table_exists=_table_exists,
            get_value=_get_value,
            set_value=lambda *a, **kw: None,
            sql=_sql,
        )
        fw.get_doc = _get_doc
        fw.get_cached_doc = _get_doc
        fw.new_doc = _new_doc
        fw.get_all = _get_all
        fw.publish_realtime = MagicMock()
        return fw


def _load_module(mod_name: str, rel_path: str):
    spec = importlib.util.spec_from_file_location(mod_name, ROOT / rel_path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = mod
    spec.loader.exec_module(mod)
    return mod


class TestPOSReturnAndRefund(unittest.TestCase):
    def setUp(self):
        self.h = ReturnHarness()
        utils = ModuleType("frappe.utils")
        utils.cint = lambda v: int(v or 0)
        utils.flt = lambda v, p=None: round(float(v or 0), p) if p is not None else float(v or 0)
        utils.now_datetime = lambda: datetime(2026, 11, 24, 11, 30, 0)
        utils.nowdate = lambda: "2026-11-24"
        utils.nowtime = lambda: "11:30:00"
        utils.now = lambda: "2026-11-24 11:30:00"
        utils.get_time = lambda v=None: v
        utils.get_first_day = lambda v=None: v
        utils.get_last_day = lambda v=None: v
        utils.get_datetime = lambda v=None: (
            v if isinstance(v, datetime) else datetime.strptime(str(v or "2026-11-24 11:30:00")[:19], "%Y-%m-%d %H:%M:%S")
        )
        utils.getdate = lambda v=None: datetime.strptime(str(v or "2026-11-24")[:10], "%Y-%m-%d").date()

        pos_api = ModuleType("ury.ury_pos.api")
        pos_api.getBranch = lambda: self.h.user_branch.get(self.h.frappe.session.user, "Branch A")
        ury_order_stub = ModuleType("ury.ury.doctype.ury_order.ury_order")
        ury_order_stub.release_merge_cluster_tables = MagicMock()
        sdp_stub = ModuleType("ury.ury.doctype.staff_discount_policy.staff_discount_policy")
        sdp_stub.get_applicable_policy = MagicMock(return_value=None)

        self.enterContext(patch.dict(sys.modules, {
            "frappe": self.h.frappe,
            "frappe.utils": utils,
            "ury.ury_pos.override": self.h.override,
            "ury.ury_pos.api": pos_api,
            "ury.ury.doctype.ury_order.ury_order": ury_order_stub,
            "ury.ury.doctype.staff_discount_policy.staff_discount_policy": sdp_stub,
        }))
        self.mod = _load_module("ury.ury_pos.void_return_reopen", "ury/ury_pos/void_return_reopen.py")
        self.inv_hook = _load_module("ury.ury.hooks.ury_pos_invoice", "ury/ury/hooks/ury_pos_invoice.py")

    # --- 1. Core whole & partial returns + UGX proportional math (Adversarial #10) ---

    def test_adversarial_ugx_discounted_check_partial_returns_whole_shillings_exact_closure(self):
        """3 x 10,000 UGX with 5,000 flat discount (net 25,000) returned 1 by 1 -> 8,333 + 8,334 + 8,333 = 25,000."""
        self.h.frappe.session.user = "manager2@example.test"
        inv = self.h.add_closed_check(
            "POS-UGX-DISC",
            currency="UGX",
            items=[{"name": "ROW-1", "item_code": "BURGER", "item_name": "Burger", "qty": 3, "rate": 10000.0}],
            discount_amount=5000.0,
            payments=[{"mode_of_payment": "Cash", "amount": 25000.0}],
        )

        # Return 1 of 3
        r1 = self.mod.create_pos_return(inv.name, [{"item_row_name": "ROW-1", "qty": 1}], reason="RET-QUALITY")
        # Return 2 of 3
        r2 = self.mod.create_pos_return(inv.name, [{"item_row_name": "ROW-1", "qty": 1}], reason="RET-QUALITY")
        # Return 3 of 3
        r3 = self.mod.create_pos_return(inv.name, [{"item_row_name": "ROW-1", "qty": 1}], reason="RET-QUALITY")

        totals = [r1["refund_total"], r2["refund_total"], r3["refund_total"]]
        # Every refund MUST be an exact whole UGX shilling (no fractions!)
        for amt in totals:
            self.assertEqual(amt, int(amt), f"UGX refund must be whole shillings, got {amt}")
        self.assertEqual(totals, [8333.0, 8334.0, 8333.0])
        self.assertEqual(sum(totals), 25000.0)
        # Native ERPNext POS Return invariants on every created return check
        ret_doc = self.h.invoices[r1["return_invoice"]]
        self.assertEqual(ret_doc.is_return, 1)
        self.assertEqual(ret_doc.return_against, inv.name)
        self.assertEqual(ret_doc.docstatus, 1)
        self.assertIsNone(ret_doc.restaurant_table)
        self.assertEqual(ret_doc.invoice_printed, 0)
        self.assertEqual(ret_doc.items[0].qty, -1.0)
        self.assertEqual(ret_doc.payments[0].amount, -8333.0)

    def test_partial_split_return_preserves_inclusive_line_vat(self):
        self.h.frappe.session.user = "manager2@example.test"
        inv = self.h.add_closed_check(
            "SPLIT-VAT", currency="UGX",
            items=[{"name":key, "item_code":"Soup", "item_name":"Soup", "qty":1, "rate":49000}
                   for key in ("first", "second")],
            taxes=[{"charge_type":"On Net Total", "account_head":"VAT", "rate":18,
                    "included_in_print_rate":1, "tax_amount":14949}],
            payments=[{"mode_of_payment":"Cash","amount":98000}],
        )
        inv.custom_split_balance = json.dumps({
            "items": {key: {"qty":1, "amount":49000} for key in ("first","second")},
            "taxes":[{"account_head":"VAT", "charge_type":"On Net Total", "included_in_print_rate":1}],
            "details":[{"item":key, "tax":0, "amount":amount} for key, amount in (("first",7475),("second",7474))]
        })
        inv.grand_total = inv.rounded_total = 98000
        inv.net_total = 83051
        result = self.mod.create_pos_return(inv.name, [{"item_row_name":"first","qty":1}], reason="RET-QUALITY")
        tax, = self.h.invoices[result["return_invoice"]].taxes
        self.assertEqual((result["refund_total"], tax.included_in_print_rate, tax.tax_amount), (49000,1,-7475))

    def test_split_gross_uses_allocated_line_amount(self):
        self.h.frappe.session.user = "manager2@example.test"
        for gross, rate in ((49000, 56474), (16333, 16334)):
            with self.subTest(gross=gross):
                inv = self.h.add_closed_check(
                    f"POS-SHARE-{gross}", currency="UGX",
                    items=[{"name":"ROW", "item_code":"FOOD", "item_name":"Food", "qty":2, "rate":rate}],
                    payments=[{"mode_of_payment":"Cash","amount":2*gross}],
                )
                inv.custom_split_balance = '{"items":{}}'
                inv.items[0].amount = gross*2
                inv.grand_total = inv.rounded_total = 2*gross
                preview = self.mod.preview_pos_return(inv.name, [{"item_row_name":"ROW","qty":1}])
                self.assertEqual(preview["refund_total"], gross)

    def test_proportional_exclusive_tax_return_and_preview_is_read_only(self):
        """USD check: 2 x $25 = $50, $10 discount -> $40 net + 18% VAT ($7.20) = $47.20. Returning 1 -> $23.60."""
        self.h.frappe.session.user = "manager2@example.test"
        inv = self.h.add_closed_check(
            "POS-USD-TAX",
            currency="USD",
            pos_profile="Till USD",
            items=[{"name": "ROW-1", "item_code": "STEAK", "item_name": "Steak", "qty": 2, "rate": 25.0}],
            discount_amount=10.0,
            taxes=[{"charge_type": "On Net Total", "account_head": "VAT - HC", "description": "VAT 18%", "rate": 18.0, "tax_amount": 7.20, "included_in_print_rate": 0}],
            payments=[{"mode_of_payment": "Card", "amount": 47.20}],
        )
        preview = self.mod.preview_pos_return(inv.name, [{"item_row_name": "ROW-1", "qty": 1}])
        self.assertEqual(preview["subtotal"], 25.0)
        self.assertEqual(preview["discount_amount"], 5.0)
        self.assertEqual(preview["tax_amount"], 3.6)
        self.assertEqual(preview["refund_total"], 23.6)
        self.assertEqual(preview["default_refund_payments"], [{"mode_of_payment": "Card", "amount": 23.6}])
        # Preview must NOT create any invoice or log
        self.assertEqual(len(self.h.invoices), 1)
        self.assertEqual(self.h.auth_logs, [])

    # --- 2. Adversarial #5: Double return blocked ---

    def test_adversarial_double_return_and_duplicate_line_payload_refused(self):
        self.h.frappe.session.user = "manager2@example.test"
        inv = self.h.add_closed_check(
            "POS-DBL",
            items=[{"name": "ROW-1", "item_code": "BURGER", "qty": 2, "rate": 10000.0}],
            payments=[{"mode_of_payment": "Cash", "amount": 20000.0}],
        )
        # Splitting same line across two payload entries summing to 3 > 2 -> refused
        with self.assertRaisesRegex(self.h.frappe.ValidationError, "POS-RETURN-OVER-QTY"):
            self.mod.create_pos_return(
                inv.name,
                [{"item_row_name": "ROW-1", "qty": 2}, {"item_row_name": "ROW-1", "qty": 1}],
                reason="RET-QUALITY",
            )
        # First full return succeeds
        self.mod.create_pos_return(inv.name, [{"item_row_name": "ROW-1", "qty": 2}], reason="RET-QUALITY")
        # Second return (double return!) MUST be refused
        with self.assertRaisesRegex(self.h.frappe.ValidationError, "POS-RETURN-OVER-QTY"):
            self.mod.create_pos_return(inv.name, [{"item_row_name": "ROW-1", "qty": 1}], reason="RET-QUALITY")

    # --- 3. EFRIS credit note mapping ---

    def test_fiscalised_check_return_sets_efris_credit_note_reason_code(self):
        self.h.frappe.session.user = "manager2@example.test"
        inv = self.h.add_closed_check("POS-EFRIS", efris_irn="FDN-2026-0001", efris_status="Fiscalised")
        res = self.mod.create_pos_return(inv.name, [{"item_row_name": "ROW-1", "qty": 1}], reason="RET-OVERCHARGE")
        self.assertTrue(res["is_fiscalised"])
        self.assertTrue(res["efris_creditnote_reasoncode"].startswith("103:"))
        ret_doc = self.h.invoices[res["return_invoice"]]
        self.assertTrue(ret_doc.efris_creditnote_reasoncode.startswith("103:"))
        self.assertIn("Billing error", ret_doc.efris_creditnote_reason)

    # --- 4. Tender rules, Room Charge (Adversarial #7), Partially Paid (Adversarial #3) ---

    def test_refund_tender_same_by_default_and_net_of_change_amount(self):
        """Guest paid 50,000 Cash on 30,000 check with 20,000 change -> refund is 30,000 Cash; Card refused unless allowed."""
        self.h.frappe.session.user = "manager2@example.test"
        inv = self.h.add_closed_check(
            "POS-CASH-CHG",
            payments=[{"mode_of_payment": "Cash", "amount": 50000.0}],
            change_amount=20000.0,
        )
        # Different tender without allow_different_tender=1 -> refused
        with self.assertRaisesRegex(self.h.frappe.ValidationError, "POS-RETURN-DIFFERENT-TENDER"):
            self.mod.create_pos_return(
                inv.name,
                [{"item_row_name": "ROW-1", "qty": 3}],
                reason="RET-QUALITY",
                refund_payments=[{"mode_of_payment": "Card", "amount": 30000.0}],
            )
        # Default tender -> Cash 30,000 (net of 20,000 change!)
        res = self.mod.create_pos_return(inv.name, [{"item_row_name": "ROW-1", "qty": 3}], reason="RET-QUALITY")
        self.assertEqual(res["refund_payments"], [{"mode_of_payment": "Cash", "amount": 30000.0}])

    def test_adversarial_room_charge_return_blocks_cash_and_credits_folio_only(self):
        self.h.frappe.session.user = "manager2@example.test"
        inv = self.h.add_closed_check(
            "POS-ROOM-1",
            room_number="304",
            payments=[{"mode_of_payment": "Room Charge", "amount": 30000.0}],
        )
        # Even with allow_different_tender=1, returning a room charge to Cash is REFUSED!
        with self.assertRaisesRegex(self.h.frappe.ValidationError, "POS-RETURN-ROOM-CHARGE"):
            self.mod.create_pos_return(
                inv.name,
                [{"item_row_name": "ROW-1", "qty": 1}],
                reason="RET-QUALITY",
                refund_payments=[{"mode_of_payment": "Cash", "amount": 10000.0}],
                allow_different_tender=1,
            )
        # Returning to Room Charge folio succeeds and preserves room_number!
        res = self.mod.create_pos_return(inv.name, [{"item_row_name": "ROW-1", "qty": 1}], reason="RET-QUALITY")
        self.assertEqual(res["refund_payments"], [{"mode_of_payment": "Room Charge", "amount": 10000.0}])
        ret_doc = self.h.invoices[res["return_invoice"]]
        self.assertEqual(ret_doc.room_number, "304")

    def test_adversarial_partially_paid_check_caps_refund_at_paid_amount(self):
        """30,000 check with 10,000 Cash paid + 20,000 outstanding. Full return refunds max 10,000 Cash, 20,000 credits outstanding."""
        self.h.frappe.session.user = "manager2@example.test"
        inv = self.h.add_closed_check(
            "POS-PART-PAID",
            payments=[{"mode_of_payment": "Cash", "amount": 10000.0}],
            outstanding_amount=20000.0,
            status="Partly Paid",
        )
        # Attempting to hand back 30,000 Cash when only 10,000 was ever paid -> REFUSED!
        with self.assertRaisesRegex(self.h.frappe.ValidationError, "POS-RETURN-OVER-PAID"):
            self.mod.create_pos_return(
                inv.name,
                [{"item_row_name": "ROW-1", "qty": 3}],
                reason="RET-QUALITY",
                refund_payments=[{"mode_of_payment": "Cash", "amount": 30000.0}],
            )
        # Default return caps Cash refund at 10,000 and credits remaining 20,000 against outstanding!
        res = self.mod.create_pos_return(inv.name, [{"item_row_name": "ROW-1", "qty": 3}], reason="RET-QUALITY")
        self.assertEqual(res["refund_total"], 30000.0)
        self.assertEqual(res["refund_payments"], [{"mode_of_payment": "Cash", "amount": 10000.0}])
        self.assertEqual(res["unpaid_credit_reduction"], 20000.0)

    # --- 5. Four-eyes, Own Check, Another Server's Check (Adversarial #9), Other Outlet (#8) ---

    def test_four_eyes_never_return_own_check_alone_and_approver_cannot_be_check_actor(self):
        # manager@example.test was the cashier on this check -> CANNOT return it alone!
        self.h.frappe.session.user = "manager@example.test"
        inv = self.h.add_closed_check("POS-OWN-1", cashier="manager@example.test", waiter="waiter1@example.test", owner="waiter1@example.test")
        with self.assertRaisesRegex(self.h.frappe.PermissionError, "POS-AUTH-REQUIRED"):
            self.mod.create_pos_return(inv.name, [{"item_row_name": "ROW-1", "qty": 1}], reason="RET-QUALITY")

        # Distinct manager2@example.test approves via PIN -> succeeds and keeps manager@example.test session!
        claim = {
            "original_invoice": inv.name,
            "items": [{"item_code": "BURGER", "item_row_name": "ROW-1", "qty": 1.0}],
            "refund_total": 10000.0,
            "currency": "UGX",
            "refund_payments": [{"amount": 10000.0, "mode_of_payment": "Cash"}],
            "allow_different_tender": 0,
            "reason": "RET-QUALITY",
            "note": "",
        }
        tok = self.h.override.mint_token("manager@example.test", "manager2@example.test", "Till A", "return", inv.name, claim)
        res = self.mod.create_pos_return(inv.name, [{"item_row_name": "ROW-1", "qty": 1}], reason="RET-QUALITY", approval_token=tok)
        self.assertEqual(res["approver"], "manager2@example.test")
        self.assertEqual(self.h.frappe.session.user, "manager@example.test")

        # Cashier returning check where manager@example.test was the original waiter:
        # manager@example.test CANNOT approve a return on their own check!
        self.h.frappe.session.user = "cashier@example.test"
        inv2 = self.h.add_closed_check("POS-OWN-2", cashier="waiter2@example.test", waiter="manager@example.test", owner="manager@example.test")
        claim2 = {**claim, "original_invoice": inv2.name}
        tok_own_mgr = self.h.override.mint_token("cashier@example.test", "manager@example.test", "Till A", "return", inv2.name, claim2)
        with self.assertRaisesRegex(self.h.frappe.PermissionError, "POS-RETURN-OWN-CHECK"):
            self.mod.create_pos_return(inv2.name, [{"item_row_name": "ROW-1", "qty": 1}], reason="RET-QUALITY", approval_token=tok_own_mgr)

    def test_adversarial_other_outlet_and_another_servers_check(self):
        inv = self.h.add_closed_check("POS-BR-A", branch="Branch A", waiter="waiter1@example.test", cashier="waiter2@example.test", owner="waiter1@example.test")
        # Other outlet's manager -> REFUSED with POS-OUTLET-MISMATCH
        self.h.frappe.session.user = "other_branch_mgr@example.test"
        with self.assertRaisesRegex(self.h.frappe.PermissionError, "POS-OUTLET-MISMATCH"):
            self.mod.create_pos_return(inv.name, [{"item_row_name": "ROW-1", "qty": 1}], reason="RET-QUALITY")

        # Another server (cashier) on same outlet without PIN -> REFUSED with POS-AUTH-REQUIRED
        self.h.frappe.session.user = "cashier@example.test"
        with self.assertRaisesRegex(self.h.frappe.PermissionError, "POS-AUTH-REQUIRED"):
            self.mod.create_pos_return(inv.name, [{"item_row_name": "ROW-1", "qty": 1}], reason="RET-QUALITY")

        # Independent manager on same outlet -> allowed alone and logged!
        self.h.frappe.session.user = "manager2@example.test"
        res = self.mod.create_pos_return(inv.name, [{"item_row_name": "ROW-1", "qty": 1}], reason="RET-QUALITY")
        self.assertEqual(res["approver"], "manager2@example.test")
        self.assertTrue(any(l.get("privilege") == "return" and l.get("outcome") == "Consumed" for l in self.h.auth_logs))

    # --- 6. Unreferenced return: dedicated privilege only (default deny!) ---

    def test_unreferenced_return_default_denied_and_allowed_only_with_dedicated_privilege(self):
        # Even URY Manager with `return` is REFUSED when custom_unreferenced_return_roles is empty!
        self.h.frappe.session.user = "manager@example.test"
        with self.assertRaisesRegex(self.h.frappe.PermissionError, "POS-RETURN-UNREFERENCED-NOT-ALLOWED"):
            self.mod.create_unreferenced_return(
                "Till A",
                "Walk-in",
                [{"item_code": "BURGER", "qty": 1}],
                [{"mode_of_payment": "Cash", "amount": 10000.0}],
                reason="RET-QUALITY",
            )

        # Enable unreferenced return ONLY for `URY Admin` on Till A
        self.h.profiles["Till A"].custom_unreferenced_return_roles = "URY Admin"

        # Plain URY Manager cannot perform alone (forbid_solo) and cannot approve either!
        self.h.frappe.session.user = "cashier@example.test"
        claim = {
            "unreferenced": 1,
            "pos_profile": "Till A",
            "customer": "Walk-in",
            "items": [{"item_code": "BURGER", "qty": 1.0, "rate": 10000.0}],
            "refund_total": 10000.0,
            "currency": "UGX",
            "refund_payments": [{"amount": 10000.0, "mode_of_payment": "Cash"}],
            "reason": "RET-QUALITY",
            "note": "",
        }
        tok_mgr = self.h.override.mint_token("cashier@example.test", "manager@example.test", "Till A", "return", "Till A", claim)
        with self.assertRaisesRegex(self.h.frappe.PermissionError, "POS-RETURN-UNREFERENCED-NOT-ALLOWED"):
            self.mod.create_unreferenced_return(
                "Till A", "Walk-in", [{"item_code": "BURGER", "qty": 1}],
                [{"mode_of_payment": "Cash", "amount": 10000.0}],
                reason="RET-QUALITY", approval_token=tok_mgr,
            )

        # Distinct approver with `URY Admin` role succeeds!
        tok_gm = self.h.override.mint_token("cashier@example.test", "gm@example.test", "Till A", "return", "Till A", claim)
        res = self.mod.create_unreferenced_return(
            "Till A", "Walk-in", [{"item_code": "BURGER", "qty": 1}],
            [{"mode_of_payment": "Cash", "amount": 10000.0}],
            reason="RET-QUALITY", approval_token=tok_gm,
        )
        ret_doc = self.h.invoices[res["return_invoice"]]
        self.assertEqual(ret_doc.is_return, 1)
        self.assertIsNone(ret_doc.return_against)
        self.assertEqual(ret_doc.grand_total, -10000.0)
        self.assertEqual(res["approver"], "gm@example.test")

    # --- 7. Adversarial #2 (Split & Merged), #4 (Offline), #6 (Day Close), #11 (Concurrent Consolidation) ---

    def test_adversarial_split_and_merged_checks(self):
        self.h.frappe.session.user = "manager2@example.test"
        # Split checks: Split A and Split B are independent closed checks
        split_a = self.h.add_closed_check("POS-SPLIT-A", items=[{"name": "SA-1", "item_code": "BURGER", "qty": 1, "rate": 10000.0}], payments=[{"mode_of_payment": "Cash", "amount": 10000.0}])
        split_b = self.h.add_closed_check("POS-SPLIT-B", items=[{"name": "SB-1", "item_code": "BEER", "qty": 1, "rate": 15000.0}], payments=[{"mode_of_payment": "Cash", "amount": 15000.0}])
        res_a = self.mod.create_pos_return(split_a.name, [{"item_row_name": "SA-1", "qty": 1}], reason="RET-QUALITY")
        self.assertEqual(res_a["refund_total"], 10000.0)
        # Split B remains completely returnable
        info_b = self.mod.get_returnable_check(split_b.name)
        self.assertEqual(info_b["items"][0]["remaining_qty"], 1.0)

        # Legacy linked merged check (`custom_merged_pos_invoice` set) -> REFUSED
        legacy_merged = self.h.add_closed_check("POS-LEGACY-MERGED", custom_merged_pos_invoice="POS-PARENT-9")
        with self.assertRaisesRegex(self.h.frappe.ValidationError, "POS-RETURN-MERGED"):
            self.mod.create_pos_return(legacy_merged.name, [{"item_row_name": "ROW-1", "qty": 1}], reason="RET-QUALITY")

        # #143 Add Check consolidated single-invoice merge (`custom_merged_pos_invoice` is None) -> returns cleanly!
        add_check_merged = self.h.add_closed_check(
            "POS-ADD-CHECK-MERGED",
            items=[
                {"name": "M-1", "item_code": "BURGER", "qty": 2, "rate": 10000.0},
                {"name": "M-2", "item_code": "BEER", "qty": 1, "rate": 15000.0},
            ],
            payments=[{"mode_of_payment": "Cash", "amount": 35000.0}],
        )
        res_m = self.mod.create_pos_return(add_check_merged.name, [{"item_row_name": "M-2", "qty": 1}], reason="RET-QUALITY")
        self.assertEqual(res_m["refund_total"], 15000.0)

    def test_adversarial_return_after_day_close_and_concurrent_consolidation_and_offline(self):
        self.h.frappe.session.user = "manager2@example.test"

        # Offline replay refused
        inv_off = self.h.add_closed_check("POS-OFF-1")
        with self.assertRaisesRegex(self.h.frappe.ValidationError, "POS-OFFLINE-NOT-ALLOWED"):
            self.mod.create_pos_return(inv_off.name, [{"item_row_name": "ROW-1", "qty": 1}], reason="RET-QUALITY", offline_captured=1)

        # Return after day close (status="Consolidated", consolidated_invoice set) -> creates a native
        # POS Return dated today in the currently open shift (ERPNext consolidates the return into a
        # credit note against orig.consolidated_invoice when today's shift closes).
        inv_closed = self.h.add_closed_check(
            "POS-DAY-CLOSED",
            posting_date="2026-11-23",
            status="Consolidated",
            consolidated_invoice="SINV-2026-001",
        )
        self.h.merge_logs.append({"name": "PIML-CLOSED", "docstatus": 1, "invoices": [inv_closed.name]})
        self.h.closing_entries.append({"name": "PCE-CLOSED", "docstatus": 1, "status": "Submitted", "invoices": [inv_closed.name]})
        res_closed = self.mod.create_pos_return(inv_closed.name, [{"item_row_name": "ROW-1", "qty": 1}], reason="RET-QUALITY")
        ret_closed = self.h.invoices[res_closed["return_invoice"]]
        self.assertEqual(ret_closed.is_return, 1)
        self.assertEqual(ret_closed.return_against, inv_closed.name)
        self.assertEqual(ret_closed.docstatus, 1)
        self.assertEqual(ret_closed.posting_date, "2026-11-24")
        self.assertEqual(ret_closed.get("custom_business_date"), "2026-11-24")
        self.assertIsNone(ret_closed.get("consolidated_invoice"))
        self.assertEqual(ret_closed.pos_profile, inv_closed.pos_profile)
        self.assertEqual(res_closed["refund_total"], 10000.0)
        self.assertEqual(res_closed["refund_payments"], [{"mode_of_payment": "Cash", "amount": 10000.0}])

        # Return of a check named in a submitted POS Closing Entry -> creates a return bill dated today
        # in the currently open shift (native ERPNext return path, no refusal).
        inv_pce = self.h.add_closed_check("POS-PCE-1", posting_date="2026-11-23")
        self.h.closing_entries.append({"name": "PCE-1", "docstatus": 1, "status": "Submitted", "invoices": [inv_pce.name]})
        res_pce = self.mod.create_pos_return(inv_pce.name, [{"item_row_name": "ROW-1", "qty": 1}], reason="RET-QUALITY")
        ret_pce = self.h.invoices[res_pce["return_invoice"]]
        self.assertEqual(ret_pce.is_return, 1)
        self.assertEqual(ret_pce.return_against, inv_pce.name)
        self.assertEqual(ret_pce.docstatus, 1)
        self.assertEqual(ret_pce.posting_date, "2026-11-24")
        self.assertEqual(ret_pce.get("custom_business_date"), "2026-11-24")
        self.assertIsNone(ret_pce.get("consolidated_invoice"))

        # Concurrent return and consolidation: consolidation starts while acquiring FOR UPDATE lock
        # (merge log exists while orig is not yet marked Consolidated) -> STILL REFUSED, never half posted!
        inv_race = self.h.add_closed_check("POS-RACE-1")
        invoices_before_race = set(self.h.invoices)

        def _simulate_concurrent_merge(locked_name):
            if locked_name == inv_race.name:
                self.h.merge_logs.append({"name": "PIML-RACE", "docstatus": 1, "invoices": [inv_race.name]})

        self.h.on_lock_original = _simulate_concurrent_merge
        with self.assertRaisesRegex(self.h.frappe.ValidationError, "POS-RETURN-CONSOLIDATED"):
            self.mod.create_pos_return(inv_race.name, [{"item_row_name": "ROW-1", "qty": 1}], reason="RET-QUALITY")
        self.assertIn(("POS Invoice", inv_race.name), self.h.for_update_locks)
        self.assertEqual(set(self.h.invoices), invoices_before_race)
        self.h.on_lock_original = None

        # Queued consolidation in progress (POS Closing Entry docstatus=1, status="Queued", orig not yet Consolidated) -> REFUSED
        inv_queued = self.h.add_closed_check("POS-QUEUED-1")
        self.h.closing_entries.append({"name": "PCE-QUEUED", "docstatus": 1, "status": "Queued", "invoices": [inv_queued.name]})
        with self.assertRaisesRegex(self.h.frappe.ValidationError, "POS-RETURN-CONSOLIDATED"):
            self.mod.create_pos_return(inv_queued.name, [{"item_row_name": "ROW-1", "qty": 1}], reason="RET-QUALITY")

    def test_get_returnable_check_replaces_only_the_shift_refusal_before_item_selection(self):
        inv = self.h.add_closed_check()
        fr = self.h.frappe
        previous = {"message": "Earlier notice"}
        for count, code in ((1, "OUTDATED"), (2, "MULTIPLE")):
            with self.subTest(count=count):
                self.h.open_shifts = [
                    Doc(pos_profile=inv.pos_profile, status="Open", docstatus=1,
                        name=f"SHIFT-{i}", period_start_date="2026-11-23 09:00:00")
                    for i in range(count)
                ]
                fr.local.message_log[:] = [previous]
                probe = fr.new_doc("POS Invoice")
                probe.validate_pos_opening_entry.side_effect = lambda: fr.throw("Session non valide.")
                with patch.object(fr, "new_doc", return_value=probe) as create:
                    with self.assertRaises(fr.ValidationError) as caught:
                        self.mod.get_returnable_check(inv.name)
                create.assert_called_once_with("POS Invoice")
                probe.validate_pos_opening_entry.assert_called_once_with()
                self.assertEqual((probe.pos_profile, probe.company, probe.is_return), (inv.pos_profile, inv.company, 1))
                self.assertEqual(str(probe.posting_date), "2026-11-24")
                self.assertEqual(str(probe.posting_time), "11:30:00")
                self.assertTrue(probe._is_new)
                message = str(caught.exception)
                self.assertTrue(message.endswith(f"[POS-RETURN-SHIFT-{code}]"))
                self.assertNotIn("Session non valide.", message)
                self.assertIn(f"{inv.pos_profile} ", message)
                self.assertEqual(fr.local.message_log, [previous, {"message": message}])

    def test_return_shift_propagates_unexpected_invoice_errors(self):
        inv = self.h.add_closed_check()
        fr = self.h.frappe
        probe = fr.new_doc("POS Invoice")
        probe.validate_pos_opening_entry.side_effect = RuntimeError("Unavailable")
        with patch.object(fr, "new_doc", return_value=probe):
            with self.assertRaisesRegex(RuntimeError, "Unavailable"):
                self.mod.get_returnable_check(inv.name)

    def test_return_shift_logs_business_date_failure_without_private_details(self):
        inv = self.h.add_closed_check()
        self.h.open_shifts = [Doc(pos_profile=inv.pos_profile, status="Open", docstatus=1, name="SHIFT")]
        with patch.object(self.mod, "_shift_context", side_effect=RuntimeError("private details")):
            result = self.mod._require_open_shift_for_return(inv)
        self.assertEqual(result["business_date"], "2026-11-24")
        self.h.frappe.log_error.assert_called_once()
        log = self.h.frappe.log_error.call_args.kwargs
        self.assertTrue(log["title"])
        self.assertTrue(log["message"])
        self.assertNotIn("private details", str(log))

    def test_return_after_shift_close_requires_open_shift_and_keeps_return_rules(self):
        self.h.frappe.session.user = "manager2@example.test"
        inv_closed = self.h.add_closed_check(
            "POS-CLOSED-SHIFT-1",
            posting_date="2026-11-23",
            status="Consolidated",
            consolidated_invoice="SINV-2026-002",
        )

        # An open shift on another till cannot pay out this bill's refund.
        self.h.open_shifts = [Doc(pos_profile="Till B", docstatus=1, status="Open")]
        expected_msg = r"Open a shift on Till A first\. The refund is paid out of today's till\..*POS-RETURN-NO-OPEN-SHIFT"
        with self.assertRaisesRegex(self.h.frappe.ValidationError, expected_msg):
            self.mod.get_returnable_check(inv_closed.name)
        with self.assertRaisesRegex(self.h.frappe.ValidationError, expected_msg):
            self.mod.preview_pos_return(inv_closed.name, [{"item_row_name": "ROW-1", "qty": 1}])
        before_count = len(self.h.invoices)
        with self.assertRaisesRegex(self.h.frappe.ValidationError, expected_msg):
            self.mod.create_pos_return(inv_closed.name, [{"item_row_name": "ROW-1", "qty": 1}], reason="RET-QUALITY")
        self.assertEqual(len(self.h.invoices), before_count)

        desk_ret_no_shift = Doc(
            doctype="POS Invoice", name="POS-RET-DESK-NO-SHIFT", _is_new=True, is_return=1, return_against=inv_closed.name,
            pos_profile="Till A", company="Hotel Co", branch="Branch A",
            waiter="manager2@example.test", cashier="manager2@example.test", modified_by="manager2@example.test",
            cancel_reason="RET-QUALITY", grand_total=-10000.0, rounded_total=-10000.0,
            items=[Doc(item_code="BURGER", pos_invoice_item="ROW-1", qty=-1.0, rate=10000.0, owner="manager2@example.test")],
            payments=[Doc(mode_of_payment="Cash", amount=-10000.0)],
        )
        with self.assertRaisesRegex(self.h.frappe.ValidationError, expected_msg):
            self.inv_hook.validate_invoice(desk_ret_no_shift, "validate")

        # Open today's shift -> get_returnable_check, preview_pos_return, and Desk/REST validate all work on Consolidated check
        self.h.open_shifts = [
            Doc(
                name="POS-OPEN-TODAY",
                pos_profile="Till A",
                user="cashier@example.test",
                period_start_date="2026-11-24 08:00:00",
                posting_date="2026-11-24",
                custom_business_date="2026-11-24",
                docstatus=1,
                status="Open",
            )
        ]
        info = self.mod.get_returnable_check(inv_closed.name)
        self.assertEqual(info["invoice"], inv_closed.name)
        self.assertEqual(info["items"][0]["remaining_qty"], 3.0)

        prev = self.mod.preview_pos_return(inv_closed.name, [{"item_row_name": "ROW-1", "qty": 1}])
        self.assertEqual(prev["refund_total"], 10000.0)

        # Direct Desk/office-view return of a Consolidated check passes validate & before_submit (still logging approval)
        desk_ret_ok = Doc(
            doctype="POS Invoice", name="POS-RET-DESK-CONS", _is_new=True, is_return=1, return_against=inv_closed.name,
            pos_profile="Till A", company="Hotel Co", branch="Branch A",
            order_type="Dine In", no_of_pax=0,
            waiter="manager2@example.test", cashier="manager2@example.test", modified_by="manager2@example.test",
            cancel_reason="RET-QUALITY", grand_total=-10000.0, rounded_total=-10000.0,
            items=[Doc(item_code="BURGER", pos_invoice_item="ROW-1", qty=-1.0, rate=10000.0, owner="manager2@example.test")],
            payments=[Doc(mode_of_payment="Cash", amount=-10000.0)],
        )
        self.inv_hook.validate_invoice(desk_ret_ok, "validate")
        self.assertEqual(desk_ret_ok.get("custom_business_date"), "2026-11-24")

        # All existing return rules remain enforced on a Consolidated check
        with self.assertRaisesRegex(self.h.frappe.ValidationError, "POS-RETURN-OVER-QTY"):
            self.mod.create_pos_return(inv_closed.name, [{"item_row_name": "ROW-1", "qty": 4}], reason="RET-QUALITY")
        with self.assertRaisesRegex(self.h.frappe.ValidationError, "POS-RETURN-DIFFERENT-TENDER"):
            self.mod.create_pos_return(
                inv_closed.name,
                [{"item_row_name": "ROW-1", "qty": 1}],
                reason="RET-QUALITY",
                refund_payments=[{"mode_of_payment": "Card", "amount": 10000.0}],
            )
        inv_rc_closed = self.h.add_closed_check(
            "POS-RC-CLOSED",
            posting_date="2026-11-23",
            status="Consolidated",
            consolidated_invoice="SINV-2026-003",
            room_number="304",
            payments=[{"mode_of_payment": "Room Charge", "amount": 30000.0}],
        )
        with self.assertRaisesRegex(self.h.frappe.ValidationError, "POS-RETURN-ROOM-CHARGE"):
            self.mod.create_pos_return(
                inv_rc_closed.name,
                [{"item_row_name": "ROW-1", "qty": 1}],
                reason="RET-QUALITY",
                refund_payments=[{"mode_of_payment": "Cash", "amount": 10000.0}],
                allow_different_tender=1,
            )

    # --- 8. Mutation-level REST / Desk bypass blocked on return POS Invoices ---

    def test_validate_invoice_hook_blocks_direct_rest_over_return_and_unreferenced_return(self):
        self.h.frappe.session.user = "cashier@example.test"
        orig = self.h.add_closed_check("POS-HOOK-1", items=[{"name": "ROW-1", "item_code": "BURGER", "qty": 1, "rate": 10000.0}])

        # Direct REST over-return (qty -2 against sold 1) -> REFUSED
        bad_over = Doc(
            doctype="POS Invoice", _is_new=True, is_return=1, return_against=orig.name,
            pos_profile="Till A", company="Hotel Co", restaurant_table="T1", invoice_printed=1,
            waiter="waiter1@example.test", modified_by="cashier@example.test",
            items=[Doc(item_code="BURGER", pos_invoice_item="ROW-1", qty=-2.0, rate=10000.0)],
        )
        with self.assertRaisesRegex(self.h.frappe.ValidationError, "POS-RETURN-OVER-QTY"):
            self.inv_hook.validate_invoice(bad_over, "validate")

        # Direct REST unreferenced return when disabled -> REFUSED
        bad_unref = Doc(
            doctype="POS Invoice", _is_new=True, is_return=1, return_against=None,
            pos_profile="Till A", company="Hotel Co", restaurant_table="T1", invoice_printed=1,
            waiter="waiter1@example.test", modified_by="cashier@example.test",
            items=[Doc(item_code="BURGER", qty=-1.0, rate=10000.0)],
        )
        with self.assertRaisesRegex(self.h.frappe.PermissionError, "POS-RETURN-UNREFERENCED-NOT-ALLOWED"):
            self.inv_hook.validate_invoice(bad_unref, "validate")

    def test_three_decimal_currency_kwd_proportional_return_closure(self):
        """0/2/3dp currency precision: KWD (3dp) discounted check returned 1-by-1 closes to exact 3.250."""
        self.h.profiles["Till KWD"] = Doc(
            name="Till KWD",
            company="Hotel Co",
            currency="KWD",
            branch="Branch A",
            warehouse="Kitchen - HC",
            cost_center="Restaurant - HC",
            selling_price_list="KWD Selling",
            custom_unreferenced_return_roles="",
            payments=[Doc(mode_of_payment="Cash", default=1)],
        )
        self.h.frappe.session.user = "manager2@example.test"
        inv = self.h.add_closed_check(
            "POS-KWD-1",
            pos_profile="Till KWD",
            currency="KWD",
            discount_amount=0.500,
            items=[{"name": "KWD-ROW-1", "item_code": "BURGER", "item_name": "Burger", "qty": 3, "rate": 1.250}],
            payments=[{"mode_of_payment": "Cash", "amount": 3.250}],
        )
        prev = self.mod.preview_pos_return(inv.name, [{"item_row_name": "KWD-ROW-1", "qty": 1}])
        self.assertEqual(prev["precision"], 3)
        self.assertEqual(prev["refund_total"], 1.083)

        r1 = self.mod.create_pos_return(inv.name, [{"item_row_name": "KWD-ROW-1", "qty": 1}], reason="RET-QUALITY")
        r2 = self.mod.create_pos_return(inv.name, [{"item_row_name": "KWD-ROW-1", "qty": 1}], reason="RET-QUALITY")
        r3 = self.mod.create_pos_return(inv.name, [{"item_row_name": "KWD-ROW-1", "qty": 1}], reason="RET-QUALITY")
        self.assertEqual([r1["refund_total"], r2["refund_total"], r3["refund_total"]], [1.083, 1.084, 1.083])
        self.assertAlmostEqual(r1["refund_total"] + r2["refund_total"] + r3["refund_total"], 3.250, places=3)

    def test_ugx_zero_decimal_precision_overrides_legacy_currency_fraction_units_100(self):
        """Frappe's shipped UGX Currency fixture carries fraction_units=100; ISO-4217 UGX MUST stay 0dp."""
        orig_get_value = self.h.frappe.db.get_value

        def _get_value_with_ugx_100(dt, filt=None, fieldname=None, *a, **kw):
            if dt == "Currency" and filt == "UGX" and fieldname == "fraction_units":
                return 100
            return orig_get_value(dt, filt, fieldname, *a, **kw)

        self.h.frappe.db.get_value = _get_value_with_ugx_100
        self.assertEqual(self.mod._currency_precision("UGX"), 0)

    # --- 9. Hydrogen R1 / R2 regressions (Findings 1, 2, 3, 5, 6a) ---

    def test_r2_p0_direct_rest_return_by_second_cashier_without_approval_is_refused(self):
        """Finding 1 (P0 Security): second URY Cashier NOT in check_actors cannot bypass via direct REST return."""
        self.h.user_roles["cashier2@example.test"] = ["URY Cashier"]
        self.h.user_branch["cashier2@example.test"] = "Branch A"
        orig = self.h.add_closed_check(
            "POS-REST-1",
            owner="waiter1@example.test",
            cashier="cashier@example.test",
            waiter="waiter1@example.test",
            items=[{"name": "ROW-1", "item_code": "BURGER", "qty": 2, "rate": 10000.0}],
            payments=[{"mode_of_payment": "Cash", "amount": 20000.0}],
        )

        # Direct REST POST by cashier2 (not check actor, no manager role, no approval_token, even spoofing approver) -> REFUSED!
        self.h.frappe.session.user = "cashier2@example.test"
        rest_ret = Doc(
            doctype="POS Invoice", _is_new=True, is_return=1, return_against=orig.name,
            pos_profile="Till A", company="Hotel Co", branch="Branch A",
            restaurant_table=None, invoice_printed=0,
            waiter="cashier2@example.test", modified_by="cashier2@example.test",
            custom_return_approver="manager2@example.test",
            cancel_reason="RET-QUALITY",
            grand_total=-10000.0, rounded_total=-10000.0,
            items=[Doc(item_code="BURGER", pos_invoice_item="ROW-1", qty=-1.0, rate=10000.0)],
            payments=[Doc(mode_of_payment="Cash", amount=-10000.0)],
        )
        with self.assertRaisesRegex(self.h.frappe.PermissionError, "POS-AUTH-REQUIRED"):
            self.inv_hook.validate_invoice(rest_ret, "validate")
        with self.assertRaisesRegex(self.h.frappe.PermissionError, "POS-AUTH-REQUIRED"):
            self.inv_hook.before_submit(rest_ret, "before_submit")

        # Independent URY Manager (has return privilege) without reason -> REFUSED [POS-AUTH-REASON]!
        self.h.frappe.session.user = "manager2@example.test"
        mgr_no_reason = Doc(
            doctype="POS Invoice", _is_new=True, is_return=1, return_against=orig.name,
            pos_profile="Till A", company="Hotel Co", branch="Branch A",
            restaurant_table=None, invoice_printed=0,
            waiter="manager2@example.test", modified_by="manager2@example.test",
            cancel_reason="",
            grand_total=-10000.0, rounded_total=-10000.0,
            items=[Doc(item_code="BURGER", pos_invoice_item="ROW-1", qty=-1.0, rate=10000.0)],
            payments=[Doc(mode_of_payment="Cash", amount=-10000.0)],
        )
        with self.assertRaisesRegex(self.h.frappe.ValidationError, "POS-AUTH-REASON"):
            self.inv_hook.validate_invoice(mgr_no_reason, "validate")

        # Independent URY Manager WITH valid reason -> allowed, server forces custom_return_approver=actor & logs on submit!
        mgr_ok = Doc(
            doctype="POS Invoice", name="POS-RET-DESK-1", _is_new=False, is_return=1, return_against=orig.name,
            pos_profile="Till A", company="Hotel Co", branch="Branch A",
            restaurant_table=None, invoice_printed=0, order_type="Dine In", no_of_pax=0,
            cashier="manager2@example.test", waiter="manager2@example.test", modified_by="manager2@example.test",
            custom_return_approver="spoofed@example.test",
            cancel_reason="RET-QUALITY",
            grand_total=-10000.0, rounded_total=-10000.0,
            items=[Doc(item_code="BURGER", pos_invoice_item="ROW-1", qty=-1.0, rate=10000.0, owner="manager2@example.test")],
            payments=[Doc(mode_of_payment="Cash", amount=-10000.0)],
        )
        self.inv_hook.validate_invoice(mgr_ok, "validate")
        self.assertEqual(mgr_ok.custom_return_approver, "manager2@example.test")
        logs_before = len(self.h.auth_logs)
        self.inv_hook.before_submit(mgr_ok, "before_submit")
        self.assertEqual(len(self.h.auth_logs), logs_before + 1)
        self.assertEqual(self.h.auth_logs[-1].approver, "manager2@example.test")

    def test_r2_p0_efris_credit_note_reasoncode_matches_uganda_compliance_and_dynamic_meta(self):
        """Finding 2 (P0 Runtime): exact uganda_compliance options (102 trailing '.', 103 'Stated' & ',etc.') + dynamic meta lookup."""
        self.assertEqual(
            self.mod.EFRIS_REASON_MAP["REOPEN-TENDER"],
            "102:Cancellation of the purchase.",
        )
        self.assertEqual(
            self.mod.EFRIS_REASON_MAP["REOPEN-SPLIT"],
            "102:Cancellation of the purchase.",
        )
        self.assertEqual(
            self.mod.DEFAULT_EFRIS_CREDIT_REASON,
            "102:Cancellation of the purchase.",
        )
        self.assertEqual(
            self.mod.EFRIS_REASON_MAP["RET-OVERCHARGE"],
            "103:Invoice amount wrongly Stated due to miscalculation of price, tax, or discounts,etc.",
        )

        # Dynamic resolution from POS Invoice meta Select options must follow live options by numeric prefix.
        orig_get_meta = self.h.frappe.get_meta

        def _meta_with_efris_opts(dt):
            m = orig_get_meta(dt)
            if dt == "POS Invoice":
                m.get_field = lambda fn: (
                    SimpleNamespace(
                        options=(
                            "\n101:Custom 101 Option."
                            "\n102:Custom 102 Cancellation."
                            "\n103:Custom 103 Miscalculation."
                        )
                    )
                    if fn == "efris_creditnote_reasoncode"
                    else None
                )
            return m

        self.h.frappe.get_meta = _meta_with_efris_opts
        self.assertEqual(self.mod._resolve_efris_credit_reason("RET-OVERCHARGE"), "103:Custom 103 Miscalculation.")
        self.assertEqual(self.mod._resolve_efris_credit_reason("REOPEN-TENDER"), "102:Custom 102 Cancellation.")
        self.assertEqual(self.mod._resolve_efris_credit_reason("RET-QUALITY"), "101:Custom 101 Option.")

    def test_r2_p1_tax_inclusive_vat_preserved_on_credit_notes_and_tips_payable_excluded(self):
        """Finding 3 (P1 Tax Accounting): inclusive VAT rows (included_in_print_rate=1) are preserved on returns."""
        self.h.frappe.session.user = "manager2@example.test"
        self.h.profiles["Till A"].custom_tips_payable_account = "Tips Payable - HC"
        inv = self.h.add_closed_check(
            "POS-VAT-INCL",
            currency="UGX",
            items=[{"name": "ROW-1", "item_code": "BURGER", "item_name": "Burger", "qty": 2, "rate": 10000.0}],
            taxes=[
                {
                    "charge_type": "On Net Total",
                    "account_head": "VAT - HC",
                    "description": "VAT 18% Inclusive",
                    "rate": 18.0,
                    "tax_amount": 3050.85,
                    "included_in_print_rate": 1,
                    "cost_center": "Restaurant - HC",
                },
                {
                    "charge_type": "Actual",
                    "account_head": "Tips Payable - HC",
                    "description": "Charged Tip",
                    "rate": 0.0,
                    "tax_amount": 5000.0,
                    "included_in_print_rate": 0,
                    "cost_center": "Restaurant - HC",
                },
            ],
            payments=[{"mode_of_payment": "Cash", "amount": 25000.0}],
        )
        inv.custom_charged_tip = 5000.0
        inv.net_total = 16949.15
        inv.total_taxes_and_charges = 8050.85
        inv.grand_total = 25000.0
        inv.rounded_total = 25000.0

        res = self.mod.create_pos_return(inv.name, [{"item_row_name": "ROW-1", "qty": 1}], reason="RET-QUALITY")
        # Inclusive VAT is inside the 10,000 item price, and server tip is excluded from partial item return.
        self.assertEqual(res["refund_total"], 10000.0)
        ret_doc = self.h.invoices[res["return_invoice"]]
        incl_rows = [t for t in ret_doc.taxes if int(t.get("included_in_print_rate") or 0) == 1]
        self.assertEqual(len(incl_rows), 1, "Tax-inclusive VAT row MUST be preserved on credit note")
        self.assertEqual(incl_rows[0].account_head, "VAT - HC")
        self.assertEqual(incl_rows[0].rate, 18.0)
        self.assertLess(float(incl_rows[0].tax_amount), 0.0)
        # Tips Payable row must NOT be copied onto a partial item return, and custom_charged_tip explicitly 0
        tip_rows = [t for t in ret_doc.taxes if t.account_head == "Tips Payable - HC"]
        self.assertEqual(tip_rows, [])
        self.assertEqual(getattr(ret_doc.flags, "ury_return_discount_computed", False), True)

    def test_r2_p1_kwd_partial_returns_reconcile_with_2dp_field_precision_zero_over_refund(self):
        """Finding 5 (P1 Multi-Currency): 3-way partial KWD return on 2dp site never over-refunds 2.500 -> 2.507."""
        self.h.profiles["Till KWD"] = Doc(
            name="Till KWD",
            company="Hotel Co",
            currency="KWD",
            branch="Branch A",
            warehouse="Kitchen - HC",
            cost_center="Restaurant - HC",
            selling_price_list="KWD Selling",
            custom_unreferenced_return_roles="",
            payments=[Doc(mode_of_payment="Cash", default=1)],
        )
        self.h.frappe.session.user = "manager2@example.test"
        inv = self.h.add_closed_check(
            "R1KWD00001",
            pos_profile="Till KWD",
            currency="KWD",
            discount_amount=0.500,
            items=[{"name": "KWD-R1", "item_code": "BURGER", "item_name": "Burger", "qty": 3, "rate": 1.000}],
            payments=[{"mode_of_payment": "Cash", "amount": 2.500}],
        )
        # Simulate Frappe default 2dp POS Invoice.grand_total field precision (as reproduced live in Hydrogen R1).
        inv.precision = lambda fieldname=None: 2

        # Wrap new_doc so returned POS Invoices also round grand_total/paid_amount at 2dp just like live ERPNext!
        orig_new_doc = self.h.frappe.new_doc

        def _new_doc_2dp(dt):
            d = orig_new_doc(dt)
            d.precision = lambda fieldname=None: 2
            orig_ins = d.insert

            def _ins_2dp(ignore_permissions=False):
                orig_ins(ignore_permissions=ignore_permissions)
                d.grand_total = round(float(d.grand_total), 2)
                d.rounded_total = round(float(d.rounded_total), 2)
                d.paid_amount = round(float(d.paid_amount), 2)
                return d

            d.insert = _ins_2dp
            return d

        self.h.frappe.new_doc = _new_doc_2dp

        self.assertEqual(self.mod._currency_precision("KWD", doc=inv), 2)
        r1 = self.mod.create_pos_return(inv.name, [{"item_row_name": "KWD-R1", "qty": 1}], reason="RET-QUALITY")
        r2 = self.mod.create_pos_return(inv.name, [{"item_row_name": "KWD-R1", "qty": 1}], reason="RET-QUALITY")
        r3 = self.mod.create_pos_return(inv.name, [{"item_row_name": "KWD-R1", "qty": 1}], reason="RET-QUALITY")

        planned_sum = round(r1["refund_total"] + r2["refund_total"] + r3["refund_total"], 3)
        self.assertEqual(planned_sum, 2.500, f"Planned refunds must equal 2.500 exact, got {planned_sum}")
        for r in (r1, r2, r3):
            ret_doc = self.h.invoices[r["return_invoice"]]
            self.assertEqual(
                round(float(ret_doc.grand_total), 3),
                round(float(ret_doc.paid_amount), 3),
                f"grand_total ({ret_doc.grand_total}) must equal paid_amount ({ret_doc.paid_amount})",
            )

    def test_r2_p2_showroom_cash_not_misclassified_as_room_charge(self):
        """Finding 6a (P2 Mode Detection): 'Showroom Cash' must NOT be treated as a Room Charge."""
        self.h.mops["Showroom Cash"] = Doc(name="Showroom Cash", type="Cash")
        self.h.mops["Showroom Voucher"] = Doc(name="Showroom Voucher", type="General")
        self.h.mops["R1 Room Charge"] = Doc(name="R1 Room Charge", type="General")
        self.h.profiles["Till A"].payments.append(Doc(mode_of_payment="Showroom Cash", default=0))

        self.assertFalse(self.mod._is_room_charge_mode("Showroom Cash"))
        self.assertFalse(self.mod._is_room_charge_mode("Showroom Voucher"))
        self.assertTrue(self.mod._is_room_charge_mode("Room Charge"))
        self.assertTrue(self.mod._is_room_charge_mode("R1 Room Charge"))

        self.h.frappe.session.user = "manager2@example.test"
        inv = self.h.add_closed_check(
            "POS-SHOWROOM-1",
            payments=[{"mode_of_payment": "Showroom Cash", "amount": 30000.0}],
        )
        prev = self.mod.preview_pos_return(inv.name, [{"item_row_name": "ROW-1", "qty": 1}])
        self.assertFalse(prev["is_room_charge"])
        res = self.mod.create_pos_return(
            inv.name,
            [{"item_row_name": "ROW-1", "qty": 1}],
            reason="RET-QUALITY",
            refund_payments=[{"mode_of_payment": "Showroom Cash", "amount": 10000.0}],
        )
        self.assertFalse(res["is_room_charge"])
        self.assertEqual(res["refund_payments"], [{"mode_of_payment": "Showroom Cash", "amount": 10000.0}])

    def test_r2_p1_foreign_currency_return_copies_conversion_rate_and_plc_fields(self):
        """Foreign-currency returns (e.g. KWD on UGX company) must preserve orig conversion_rate & price_list_currency."""
        self.h.frappe.session.user = "manager2@example.test"
        inv = self.h.add_closed_check(
            "POS-FX-KWD",
            currency="KWD",
            items=[{"name": "FX-R1", "item_code": "COFFEE", "item_name": "Coffee", "qty": 2, "rate": 1.0}],
            payments=[{"mode_of_payment": "Cash", "amount": 2.0}],
        )
        inv.conversion_rate = 12000.0
        inv.price_list_currency = "KWD"
        inv.plc_conversion_rate = 12000.0

        res = self.mod.create_pos_return(inv.name, [{"item_row_name": "FX-R1", "qty": 1}], reason="RET-QUALITY")
        ret = self.h.invoices[res["return_invoice"]]
        self.assertEqual(ret.get("conversion_rate"), 12000.0)
        self.assertEqual(ret.get("price_list_currency"), "KWD")
        self.assertEqual(ret.get("plc_conversion_rate"), 12000.0)

    def test_r3_p2_validate_pos_return_doc_blocks_direct_rest_cash_payout_on_room_charge(self):
        """R3 Finding 3 (P2): direct REST/Desk return against a Room Charge invoice refuses Cash/Card even for a manager."""
        orig = self.h.add_closed_check(
            "POS-ROOM-REST",
            room_number="501",
            owner="waiter1@example.test",
            cashier="cashier@example.test",
            waiter="waiter1@example.test",
            payments=[{"mode_of_payment": "Room Charge", "amount": 30000.0}],
        )
        # Independent manager who holds `return` privilege and supplies a valid reason
        self.h.frappe.session.user = "manager2@example.test"

        rest_cash = Doc(
            doctype="POS Invoice", name="POS-RET-ROOM-CASH", _is_new=False, is_return=1, return_against=orig.name,
            pos_profile="Till A", company="Hotel Co", branch="Branch A",
            restaurant_table=None, invoice_printed=0, order_type="Dine In", no_of_pax=0,
            cashier="manager2@example.test", waiter="manager2@example.test", modified_by="manager2@example.test",
            cancel_reason="RET-QUALITY",
            grand_total=-10000.0, rounded_total=-10000.0,
            items=[Doc(item_code="BURGER", pos_invoice_item="ROW-1", qty=-1.0, rate=10000.0, owner="manager2@example.test")],
            payments=[Doc(mode_of_payment="Cash", amount=-10000.0)],
        )
        with self.assertRaisesRegex(self.h.frappe.ValidationError, "POS-RETURN-ROOM-CHARGE"):
            self.inv_hook.validate_invoice(rest_cash, "validate")
        with self.assertRaisesRegex(self.h.frappe.ValidationError, "POS-RETURN-ROOM-CHARGE"):
            self.inv_hook.before_submit(rest_cash, "before_submit")

        rest_card = Doc(
            doctype="POS Invoice", name="POS-RET-ROOM-CARD", _is_new=False, is_return=1, return_against=orig.name,
            pos_profile="Till A", company="Hotel Co", branch="Branch A",
            restaurant_table=None, invoice_printed=0, order_type="Dine In", no_of_pax=0,
            cashier="manager2@example.test", waiter="manager2@example.test", modified_by="manager2@example.test",
            cancel_reason="RET-QUALITY",
            grand_total=-10000.0, rounded_total=-10000.0,
            items=[Doc(item_code="BURGER", pos_invoice_item="ROW-1", qty=-1.0, rate=10000.0, owner="manager2@example.test")],
            payments=[Doc(mode_of_payment="Card", amount=-10000.0)],
        )
        with self.assertRaisesRegex(self.h.frappe.ValidationError, "POS-RETURN-ROOM-CHARGE"):
            self.inv_hook.validate_invoice(rest_card, "validate")

        # Direct REST return back to Room Charge folio succeeds cleanly
        rest_folio = Doc(
            doctype="POS Invoice", name="POS-RET-ROOM-FOLIO", _is_new=False, is_return=1, return_against=orig.name,
            pos_profile="Till A", company="Hotel Co", branch="Branch A",
            restaurant_table=None, invoice_printed=0, order_type="Dine In", no_of_pax=0,
            cashier="manager2@example.test", waiter="manager2@example.test", modified_by="manager2@example.test",
            cancel_reason="RET-QUALITY",
            grand_total=-10000.0, rounded_total=-10000.0,
            items=[Doc(item_code="BURGER", pos_invoice_item="ROW-1", qty=-1.0, rate=10000.0, owner="manager2@example.test")],
            payments=[Doc(mode_of_payment="Room Charge", amount=-10000.0)],
        )
        self.inv_hook.validate_invoice(rest_folio, "validate")
        self.inv_hook.before_submit(rest_folio, "before_submit")

    def test_create_pos_return_preserves_naming_series_restaurant_and_handles_unpaid_return(self):
        """Defect 1 & 2: create_pos_return preserves valid naming_series & restaurant and keeps a 0-amount payment row for Unpaid checks."""
        self.h.frappe.session.user = "manager2@example.test"
        self.h.naming_series_options = "ACC-PSINV-.YYYY.-\nEXH"

        inv = self.h.add_closed_check(
            "EXH00107",
            naming_series="EXH",
            restaurant="Example Inn",
            payments=[],
            outstanding_amount=30000.0,
            status="Unpaid",
        )
        res = self.mod.create_pos_return(inv.name, [{"item_row_name": "ROW-1", "qty": 1}], reason="RET-QUALITY")
        ret = self.h.invoices[res["return_invoice"]]
        self.assertEqual(ret.get("naming_series"), "EXH")
        self.assertEqual(ret.get("restaurant"), "Example Inn")
        # Unpaid check return refunds zero cash while keeping 1 zero-amount payment row for ERPNext validate_mode_of_payment()
        self.assertEqual(res["refund_payments"], [])
        self.assertEqual(res["unpaid_credit_reduction"], 10000.0)
        self.assertEqual(len(ret.payments), 1)
        self.assertEqual(float(ret.payments[0].amount), 0.0)
        self.assertEqual(ret.paid_amount, 0.0)

        # Retired/invalid naming_series not in POS Invoice options is NOT copied
        inv_bad_ns = self.h.add_closed_check(
            "LEGACY-RET-1",
            naming_series="RETIRED-SERIES-",
            restaurant="Example Inn",
        )
        res_bad = self.mod.create_pos_return(inv_bad_ns.name, [{"item_row_name": "ROW-1", "qty": 1}], reason="RET-QUALITY")
        ret_bad = self.h.invoices[res_bad["return_invoice"]]
        self.assertIsNone(ret_bad.get("naming_series"))
        self.assertEqual(ret_bad.get("restaurant"), "Example Inn")

    def test_partial_and_full_split_return_collapses_duplicate_scoped_vat_rows(self):
        """Partial and full returns of a split check with 4 scoped VAT 18% inclusive rows must collapse to 1 VAT row."""
        self.h.frappe.session.user = "manager2@example.test"
        items = [
            {"name": "R1", "item_code": "ITEM-1", "item_name": "Water", "qty": 1, "rate": 8000.0, "item_tax_rate": '{"VAT - EXH": 18.0}'},
            {"name": "R2", "item_code": "ITEM-2", "item_name": "Main", "qty": 1, "rate": 45000.0, "item_tax_rate": '{"VAT - EXH": 18.0}'},
            {"name": "R3", "item_code": "ITEM-3", "item_name": "Platter", "qty": 1, "rate": 52000.0, "item_tax_rate": '{"VAT - EXH": 18.0}'},
            {"name": "R4", "item_code": "ITEM-4", "item_name": "Fries", "qty": 1, "rate": 12000.0, "item_tax_rate": '{"VAT - EXH": 18.0}'},
            {"name": "R5", "item_code": "ITEM-5", "item_name": "Tea 1", "qty": 1, "rate": 14000.0, "item_tax_rate": '{"VAT - EXH": 18.0}'},
            {"name": "R6", "item_code": "ITEM-6", "item_name": "Tea 2", "qty": 1, "rate": 9000.0, "item_tax_rate": '{"VAT - EXH": 18.0}'},
            {"name": "R7", "item_code": "ITEM-7", "item_name": "Soda", "qty": 1, "rate": 6000.0, "item_tax_rate": '{"VAT - EXH": 18.0}'},
        ]
        taxes = [
            {"idx": 1, "charge_type": "On Net Total", "account_head": "VAT - EXH", "description": "VAT 18%", "rate": 18.0, "included_in_print_rate": 1, "tax_amount": 8084.0, "cost_center": "Main - EXH"},
            {"idx": 2, "charge_type": "On Net Total", "account_head": "VAT - EXH", "description": "VAT 18%", "rate": 18.0, "included_in_print_rate": 1, "tax_amount": 7932.0, "cost_center": "Main - EXH"},
            {"idx": 3, "charge_type": "On Net Total", "account_head": "VAT - EXH", "description": "VAT 18%", "rate": 18.0, "included_in_print_rate": 1, "tax_amount": 1831.0, "cost_center": "Main - EXH"},
            {"idx": 4, "charge_type": "On Net Total", "account_head": "VAT - EXH", "description": "VAT 18%", "rate": 18.0, "included_in_print_rate": 1, "tax_amount": 4424.0, "cost_center": "Main - EXH"},
        ]
        split_json = json.dumps({
            "items": {r["name"]: {"qty": 1, "amount": r["rate"]} for r in items},
            "taxes": [{"account_head": "VAT - EXH", "charge_type": "On Net Total", "rate": 18.0, "included_in_print_rate": 1} for _ in range(4)],
            "details": [
                {"item": "R1", "tax": 0, "amount": 1220.0},
                {"item": "R2", "tax": 0, "amount": 6864.0},
                {"item": "R3", "tax": 1, "amount": 7932.0},
                {"item": "R4", "tax": 2, "amount": 1831.0},
                {"item": "R5", "tax": 3, "amount": 2136.0},
                {"item": "R6", "tax": 3, "amount": 1373.0},
                {"item": "R7", "tax": 3, "amount": 915.0},
            ],
        })

        # Partial return of R3 (52,000, VAT 7,932) -> single collapsed VAT row (-7,932), never 4 rows
        inv = self.h.add_closed_check(
            "EXH00103-PARTIAL",
            currency="UGX",
            items=items,
            taxes=taxes,
            payments=[{"mode_of_payment": "Cash", "amount": 146000.0}],
        )
        inv.custom_split_balance = split_json
        inv.net_total = 123729.0
        inv.total_taxes_and_charges = 22271.0
        inv.grand_total = inv.rounded_total = 146000.0

        res_part = self.mod.create_pos_return(inv.name, [{"item_row_name": "R3", "qty": 1}], reason="RET-QUALITY")
        ret_part = self.h.invoices[res_part["return_invoice"]]
        self.assertEqual(len(ret_part.taxes), 1)
        self.assertEqual(ret_part.taxes[0].account_head, "VAT - EXH")
        self.assertEqual(float(ret_part.taxes[0].rate), 18.0)
        self.assertEqual(int(ret_part.taxes[0].included_in_print_rate), 1)
        self.assertEqual(float(ret_part.taxes[0].tax_amount), -7932.0)

        # Full return of a 4-row split check -> single collapsed VAT row (-22,271)
        inv_full = self.h.add_closed_check(
            "EXH00103-FULL",
            currency="UGX",
            items=items,
            taxes=taxes,
            payments=[{"mode_of_payment": "Cash", "amount": 146000.0}],
        )
        inv_full.custom_split_balance = split_json
        inv_full.net_total = 123729.0
        inv_full.total_taxes_and_charges = 22271.0
        inv_full.grand_total = inv_full.rounded_total = 146000.0

        res_full = self.mod.create_pos_return(
            inv_full.name,
            [{"item_row_name": r["name"], "qty": 1} for r in items],
            reason="RET-QUALITY",
        )
        ret_full = self.h.invoices[res_full["return_invoice"]]
        self.assertEqual(len(ret_full.taxes), 1)
        self.assertEqual(float(ret_full.taxes[0].tax_amount), -22271.0)

        # Exclusive 2-row duplicate split check -> collapses to 1 exclusive VAT row with summed proportional tax
        inv_excl = self.h.add_closed_check(
            "POS-USD-SPLIT-EXCL",
            currency="USD",
            pos_profile="Till USD",
            items=[
                {"name": "E1", "item_code": "STEAK", "item_name": "Steak", "qty": 1, "rate": 20.0},
                {"name": "E2", "item_code": "WINE", "item_name": "Wine", "qty": 1, "rate": 30.0},
            ],
            taxes=[
                {"idx": 1, "charge_type": "On Net Total", "account_head": "VAT - HC", "description": "VAT 18%", "rate": 18.0, "tax_amount": 3.60, "included_in_print_rate": 0},
                {"idx": 2, "charge_type": "On Net Total", "account_head": "VAT - HC", "description": "VAT 18%", "rate": 18.0, "tax_amount": 5.40, "included_in_print_rate": 0},
            ],
            payments=[{"mode_of_payment": "Card", "amount": 59.0}],
        )
        inv_excl.custom_split_balance = '{"items":{},"taxes":[],"details":[]}'
        res_excl = self.mod.create_pos_return(inv_excl.name, [{"item_row_name": "E1", "qty": 1}], reason="RET-QUALITY")
        ret_excl = self.h.invoices[res_excl["return_invoice"]]
        self.assertEqual(len(ret_excl.taxes), 1)
        self.assertEqual(ret_excl.taxes[0].account_head, "VAT - HC")
        self.assertEqual(int(ret_excl.taxes[0].included_in_print_rate), 0)
        self.assertAlmostEqual(float(ret_excl.taxes[0].tax_amount), -3.60, places=2)

    def test_r2_partial_split_return_evaluates_item_tax_rate_on_returned_subset_and_guards_null_and_dangling_row_id(self):
        """R2 P2-1 / P2-2 / P3-1: returned-subset item_tax_rate coverage, JSON null rejection, and dangling row_id coercion."""
        self.h.frappe.session.user = "manager2@example.test"

        # P2-1: Returned line A has item_tax_rate {"VAT - EXH": 18.0}, unreturned sibling B has {}.
        # Coverage MUST evaluate over returned lines only, collapsing the 18% and 0% VAT rows to 1 row.
        with self.subTest("P2-1_returned_subset_item_tax_rate"):
            inv_sub = self.h.add_closed_check(
                "EXH-R2-SUBSET",
                currency="UGX",
                items=[
                    {"name": "A1", "item_code": "FOOD", "item_name": "Food", "qty": 1, "rate": 59000.0, "item_tax_rate": '{"VAT - EXH": 18.0}'},
                    {"name": "B1", "item_code": "EXEMPT", "item_name": "Exempt", "qty": 1, "rate": 10000.0, "item_tax_rate": "{}"},
                ],
                taxes=[
                    {"idx": 1, "charge_type": "On Net Total", "account_head": "VAT - EXH", "description": "VAT 18%", "rate": 18.0, "included_in_print_rate": 1, "tax_amount": 9000.0},
                    {"idx": 2, "charge_type": "On Net Total", "account_head": "VAT - EXH", "description": "VAT 0%", "rate": 0.0, "included_in_print_rate": 1, "tax_amount": 0.0},
                ],
                payments=[{"mode_of_payment": "Cash", "amount": 69000.0}],
            )
            inv_sub.items[0].item_tax_rate = '{"VAT - EXH": 18.0}'
            inv_sub.items[1].item_tax_rate = "{}"
            inv_sub.custom_split_balance = json.dumps({
                "items": {"A1": {"qty": 1, "amount": 59000.0}, "B1": {"qty": 1, "amount": 10000.0}},
                "taxes": [
                    {"account_head": "VAT - EXH", "charge_type": "On Net Total", "rate": 18.0, "included_in_print_rate": 1},
                    {"account_head": "VAT - EXH", "charge_type": "On Net Total", "rate": 0.0, "included_in_print_rate": 1},
                ],
                "details": [{"item": "A1", "tax": 0, "amount": 9000.0}, {"item": "B1", "tax": 1, "amount": 0.0}],
            })
            inv_sub.grand_total = inv_sub.rounded_total = 69000.0
            res_sub = self.mod.create_pos_return(inv_sub.name, [{"item_row_name": "A1", "qty": 1}], reason="RET-QUALITY")
            ret_sub = self.h.invoices[res_sub["return_invoice"]]
            self.assertEqual(len(ret_sub.taxes), 1)
            self.assertEqual(float(ret_sub.taxes[0].tax_amount), -9000.0)

        # P3-1: JSON null in item_tax_rate is NOT a concrete rate override -> must NOT collapse distinct rates
        with self.subTest("P3-1_reject_json_null_item_tax_rate"):
            inv_null = Doc(
                custom_split_balance='{"items":{}}',
                items=[Doc(qty=1.0, item_tax_rate='{"VAT - EXH": null}')],
            )
            self.assertFalse(self.mod._all_items_have_account_tax_rate(inv_null, "VAT - EXH"))
            # Numeric rate and "N/A" remain valid explicit overrides
            inv_na = Doc(
                custom_split_balance='{"items":{}}',
                items=[
                    Doc(qty=1.0, item_tax_rate='{"VAT - EXH": 18.0}'),
                    Doc(qty=1.0, item_tax_rate='{"VAT - EXH": "N/A"}'),
                ],
            )
            self.assertTrue(self.mod._all_items_have_account_tax_rate(inv_na, "VAT - EXH"))

        # P2-2: Dangling row_id (referencing skipped idx=1 or out-of-range idx=10) must coerce to Actual with no row_id,
        # and falsy row_id=0 must NOT emit row_id="0".
        with self.subTest("P2-2_dangling_and_zero_row_id"):
            from decimal import Decimal

            src_dummy = Doc(items=[], custom_split_balance=None)
            dangling_rows = [
                (2, Doc(idx=2, charge_type="On Previous Row Amount", row_id="1", account_head="VAT - EXH", description="VAT on skipped", rate=18.0, included_in_print_rate=1), Decimal("-540")),
                (30, Doc(idx=30, charge_type="On Previous Row Total", row_id="10", account_head="Levy - EXH", description="Levy on missing", rate=2.0, included_in_print_rate=0), Decimal("-100")),
                (40, Doc(idx=40, charge_type="On Net Total", row_id=0, account_head="VAT - EXH", description="VAT 18%", rate=18.0, included_in_print_rate=1), Decimal("-900")),
            ]
            out = self.mod._clone_collapsed_tax_rows(src_dummy, dangling_rows)
            self.assertEqual(len(out), 3)
            self.assertEqual(out[0]["charge_type"], "Actual")
            self.assertNotIn("row_id", out[0])
            self.assertEqual(out[0]["included_in_print_rate"], 0)
            self.assertEqual(out[0]["dont_recompute_tax"], 1)
            self.assertEqual(out[0]["tax_amount"], -540.0)
            self.assertEqual(out[1]["charge_type"], "Actual")
            self.assertNotIn("row_id", out[1])
            self.assertEqual(out[1]["dont_recompute_tax"], 1)
            self.assertEqual(out[1]["tax_amount"], -100.0)
            self.assertNotIn("row_id", out[2])


if __name__ == "__main__":
    unittest.main()
