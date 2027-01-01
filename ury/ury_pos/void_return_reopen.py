"""POS void, waste, return/refund, and reopen/adjust engine (B5a — Simphony/SAP parity).

Matrix rows 5-10, tracker G8 & G34:
- Sent-item void / qty reduction / whole-check cancel with mandatory POS Reason,
  manager PIN override (via B2a `ury.ury_pos.override`), cancel-KOT reason link,
  and native ERPNext Stock Entry (Material Issue / Wastage) for waste reasons.
- Unsent (cart / held) items stay free (Simphony Role Opt 135 Error Correct).
- Closed checks cannot be cancelled directly; voiding a closed check goes through
  a native POS return (or same-day non-fiscal / credit-and-rebill reopen/adjust).
"""

from __future__ import annotations

import datetime as _dt
from decimal import Decimal, ROUND_CEILING, ROUND_HALF_UP
import json
import re
import sys
from types import SimpleNamespace
from typing import Any

import frappe as _default_frappe

from ury.ury.api.seating_membership import set_table_seating
from ury.ury_pos.approval_currency import company_approval_amount, company_currency_for, profile_approval_currency
from ury.ury_pos.auth_challenge import attach_auth_challenge
from ury.ury_pos.commercial_detail import (
    DISCOUNT_COMMERCIAL_FIELDS,
    read_commercial_receipt,
    write_discount_commercial_fields,
)
try:
    from frappe.utils import cint as _frappe_cint
except Exception:
    _frappe_cint = None
try:
    from frappe.utils import flt as _frappe_flt
except Exception:
    _frappe_flt = None


def cint(value: Any, default: int = 0) -> int:
    if callable(_frappe_cint):
        try:
            return int(_frappe_cint(value))
        except Exception:
            return default
    try:
        return int(float(value)) if value not in (None, "") else default
    except (TypeError, ValueError):
        return default


def flt(value: Any, precision: int | None = None) -> float:
    if callable(_frappe_flt):
        try:
            return float(_frappe_flt(value, precision) if precision is not None else _frappe_flt(value))
        except Exception:
            return 0.0
    try:
        num = float(value) if value not in (None, "") else 0.0
    except (TypeError, ValueError):
        return 0.0
    return round(num, precision) if precision is not None else num

# Neutral refusal codes (no vendor/brand names).
CODE_AUTH_REASON = "POS-AUTH-REASON"
CODE_REASON_REQUIRED = CODE_AUTH_REASON
CODE_REASON_NOTE_REQUIRED = CODE_AUTH_REASON
CODE_REASON_INVALID = CODE_AUTH_REASON
CODE_AUTH_REQUIRED = "POS-AUTH-REQUIRED"
CODE_OUTLET_MISMATCH = "POS-OUTLET-MISMATCH"
CODE_VOID_CLOSED_USE_RETURN = "POS-VOID-CLOSED-USE-RETURN"
CODE_VOID_FISCALISED_USE_RETURN = "POS-VOID-FISCALISED-USE-RETURN"
CODE_VOID_PARTIAL_PAYMENT = "POS-VOID-PARTIAL-PAYMENT"
CODE_VOID_OFFLINE_REFUSED = "POS-VOID-OFFLINE-REFUSED"
CODE_OFFLINE_NOT_ALLOWED = "POS-OFFLINE-NOT-ALLOWED"
CODE_RETURN_NOT_CLOSED = "POS-RETURN-NOT-CLOSED"
CODE_RETURN_OF_RETURN = "POS-RETURN-OF-RETURN"
CODE_RETURN_CONSOLIDATED = "POS-RETURN-CONSOLIDATED"
CODE_RETURN_NO_OPEN_SHIFT = "POS-RETURN-NO-OPEN-SHIFT"
CODE_RETURN_SHIFT_MULTIPLE = "POS-RETURN-SHIFT-MULTIPLE"
CODE_RETURN_SHIFT_OUTDATED = "POS-RETURN-SHIFT-OUTDATED"
CODE_RETURN_MERGED = "POS-RETURN-MERGED"
CODE_RETURN_OVER_QTY = "POS-RETURN-OVER-QTY"
CODE_RETURN_INVALID_LINE = "POS-RETURN-INVALID-LINE"
CODE_RETURN_ROOM_CHARGE = "POS-RETURN-ROOM-CHARGE"
CODE_RETURN_DIFFERENT_TENDER = "POS-RETURN-DIFFERENT-TENDER"
CODE_RETURN_OVER_PAID = "POS-RETURN-OVER-PAID"
CODE_RETURN_TENDER_MISMATCH = "POS-RETURN-TENDER-MISMATCH"
CODE_RETURN_OWN_CHECK = "POS-RETURN-OWN-CHECK"
CODE_RETURN_UNREFERENCED_NOT_ALLOWED = "POS-RETURN-UNREFERENCED-NOT-ALLOWED"
CODE_REOPEN_NOT_CLOSED = "POS-REOPEN-NOT-CLOSED"
CODE_REOPEN_OF_RETURN = "POS-REOPEN-OF-RETURN"
CODE_REOPEN_PREVIOUS_DAY = "POS-REOPEN-PREVIOUS-DAY"
CODE_REOPEN_SHIFT_CLOSED = "POS-REOPEN-SHIFT-CLOSED"
CODE_REOPEN_CONSOLIDATED = "POS-REOPEN-CONSOLIDATED"
CODE_REOPEN_ALREADY_RETURNED = "POS-REOPEN-ALREADY-RETURNED"
CODE_REOPEN_FISCALISED = "POS-REOPEN-FISCALISED"
CODE_ADJUST_ITEMS_FORBIDDEN = "POS-ADJUST-ITEMS-FORBIDDEN"
CODE_ADJUST_TOTAL_MISMATCH = "POS-ADJUST-TOTAL-MISMATCH"
CODE_ADJUST_USE_REOPEN = "POS-ADJUST-USE-REOPEN"
CODE_ADJUST_FOLIO_ACCESS = "POS-ADJUST-FOLIO-ACCESS"
CODE_MODIFIER_ORPHAN = "POS-MODIFIER-ORPHAN"

REOPEN_CODES = SimpleNamespace(
    shift_closed=CODE_REOPEN_SHIFT_CLOSED,
    previous_day=CODE_REOPEN_PREVIOUS_DAY,
)

ZERO_DECIMAL_CURRENCIES = frozenset({"UGX", "RWF", "BIF", "JPY", "KRW", "VND", "TZS", "XAF", "XOF"})
THREE_DECIMAL_CURRENCIES = frozenset({"BHD", "IQD", "JOD", "KWD", "LYD", "OMR", "TND"})

EFRIS_REASON_MAP = {
    "RET-QUALITY": "101:Return of products due to expiry or damage, etc.",
    "RET-OVERCHARGE": "103:Invoice amount wrongly Stated due to miscalculation of price, tax, or discounts,etc.",
    "REOPEN-TENDER": "102:Cancellation of the purchase.",
    "REOPEN-SPLIT": "102:Cancellation of the purchase.",
}
DEFAULT_EFRIS_CREDIT_REASON = "102:Cancellation of the purchase."


def _f():
    """Return the active `frappe` module (stays isolated across site-less test suites)."""
    return sys.modules.get("frappe") or _default_frappe


def _tr(message: str) -> str:
    fn = getattr(_f(), "_", None)
    return fn(message) if callable(fn) else message


def _now_dt():
    utils = sys.modules.get("frappe.utils")
    fn = getattr(utils, "now_datetime", None) if utils else None
    if callable(fn):
        res = fn()
        if res is not None:
            return res
    return _dt.datetime.now()


def _today_date() -> str:
    utils = sys.modules.get("frappe.utils")
    fn = getattr(utils, "nowdate", None) if utils else None
    if callable(fn):
        res = fn()
        if isinstance(res, str) and res:
            return res
    return _now_dt().strftime("%Y-%m-%d")


def _now_time() -> str:
    utils = sys.modules.get("frappe.utils")
    fn = getattr(utils, "nowtime", None) if utils else None
    if callable(fn):
        res = fn()
        if isinstance(res, str) and res:
            return res
    return _now_dt().strftime("%H:%M:%S")


def _field(obj: Any, name: str, default: Any = None) -> Any:
    """Read a field without triggering `.get()` method calls on MagicMock doubles."""
    if obj is None:
        return default
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


def _refuse(code: str, message: str, exc=None, *args) -> None:
    fr = _f()
    translated = _tr(message)
    if args:
        translated = translated.format(*args)
    fr.throw(f"{translated} [{code}]", exc or fr.ValidationError)


def _override_module():
    """Return `ury.ury_pos.override` when present (B2a or test stub), else None."""
    mod = sys.modules.get("ury.ury_pos.override")
    if mod is not None:
        return mod
    try:
        from ury.ury_pos import override as ov
        return ov
    except ImportError:
        return None


def _has_field(doctype: str, fieldname: str) -> bool:
    try:
        meta = _f().get_meta(doctype)
        return bool(meta and meta.has_field(fieldname) is True)
    except Exception:
        return False


def _user_roles(user: str | None = None) -> set[str]:
    fr = _f()
    try:
        raw = fr.get_roles(user) if user else fr.get_roles()
    except TypeError:
        raw = fr.get_roles()
    if isinstance(raw, (list, tuple, set, frozenset)):
        return {str(r) for r in raw if isinstance(r, str)}
    return set()


def _safe_profile_name(pos_profile: Any) -> str | None:
    if isinstance(pos_profile, str) and pos_profile.strip():
        return pos_profile.strip()
    return None


def is_fiscalised_invoice(doc) -> bool:
    """True when the invoice has been fiscalised (EFRIS FDN / IRN or active E Invoice)."""
    if not doc:
        return False
    before = None
    if getattr(type(doc), "__module__", "") != "unittest.mock":
        get_before = getattr(doc, "get_doc_before_save", None)
        if callable(get_before):
            before = get_before()
    for candidate in (before, doc):
        if candidate is None:
            continue
        irn = _field(candidate, "efris_irn")
        if isinstance(irn, str) and irn.strip():
            return True
        status = _field(candidate, "efris_status")
        if isinstance(status, str) and status.strip() not in ("", "Cancelled"):
            return True
    name = _field(doc, "name")
    fr = _f()
    if isinstance(name, str) and name and fr.db.exists("DocType", "E Invoice") is True:
        ref = fr.db.get_value(
            "E Invoice",
            {"invoice": name},
            ["irn", "credit_note_application_ref_no"],
            as_dict=True,
        )
        if ref and (_field(ref, "irn") or _field(ref, "credit_note_application_ref_no")):
            return True
    return False


def received_tender_total(invoice) -> float:
    """Sum of confirmed server-marked received tenders on an open check."""
    payments = _field(invoice, "payments")
    if not isinstance(payments, (list, tuple)):
        return 0.0
    total = 0.0
    for row in payments:
        if cint(_field(row, "custom_tender_received", 0)) == 1:
            amt = flt(_field(row, "amount", 0))
            if amt > 0:
                total += amt
    return total


def has_sent_kot_for_invoice(invoice_name: str | None, invoice=None) -> bool:
    """True if an original kitchen/bar ticket (New Order / Order Modified) exists for this check."""
    if not isinstance(invoice_name, str) or not invoice_name:
        return False
    from ury.ury.api.kitchen_ticket_history import invoice_ticket_ledger, owned_ticket_filters

    doc = invoice if invoice is not None else invoice_ticket_ledger(_f(), invoice_name)
    for scope in owned_ticket_filters(doc):
        found = _f().db.exists("URY KOT", dict(scope, type=["in", ["New Order", "Order Modified"]],
                                               docstatus=["in", [1, 2]]))
        if isinstance(found, str) and found:
            return True
    return False


def has_sent_kitchen_activity(invoice) -> bool:
    """True when an open check has already been sent to kitchen/bar or printed."""
    name = _field(invoice, "name")
    if has_sent_kot_for_invoice(name, invoice):
        return True
    printed = _field(invoice, "invoice_printed", 0)
    if isinstance(printed, (int, float, bool)) and cint(printed) == 1:
        return True
    items = _field(invoice, "items")
    if isinstance(items, (list, tuple)):
        positive = [r for r in items if flt(_field(r, "qty", 0)) > 0]
        if positive and any(cint(_field(r, "ury_held", 0)) == 0 for r in positive):
            return True
    return False


def _is_waste_reason(code: str, description: str, is_waste: Any = 0) -> bool:
    if cint(is_waste) == 1:
        return True
    code_up = (code or "").strip().upper()
    if code_up.startswith("WASTE"):
        return True
    desc_low = (description or "").strip().lower()
    return "(waste)" in desc_low or desc_low.startswith("waste")


def _map_wastage_reason(code: str, description: str, note: str = "") -> str:
    """Map POS waste reason to ERPNext/restaurant-controls custom_wastage_reason options."""
    haystack = f"{code} {description} {note}".lower()
    if "broken" in haystack or "break" in haystack or ("drop" in haystack and "spoil" not in haystack):
        return "Broken"
    if "spoil" in haystack or "burn" in haystack or "contaminated" in haystack or "drop" in haystack:
        return "Spoiled"
    if "expir" in haystack:
        return "Expired"
    if "theft" in haystack or "stolen" in haystack:
        return "Theft"
    return "Other"


def _active_pos_reasons(privilege: str) -> list[dict[str, Any]]:
    ov = _override_module()
    if ov is not None and hasattr(ov, "list_reasons"):
        try:
            rows = ov.list_reasons(privilege)
            if isinstance(rows, list):
                valid = [r for r in rows if isinstance(_field(r, "code"), str) and _field(r, "code").strip()]
                if valid:
                    return valid
        except Exception:
            pass
    fr = _f()
    try:
        if fr.db.table_exists("POS Reason") is not True:
            return []
        raw = fr.get_all(
            "POS Reason",
            filters={"disabled": 0},
            fields=["code", "description", "applies_to", "requires_note", "sort_order"],
            order_by="sort_order asc, code asc",
        )
    except Exception:
        return []
    if not isinstance(raw, list):
        return []
    out = []
    for row in raw:
        code = _field(row, "code")
        if not isinstance(code, str) or not code.strip():
            continue
        targets = [
            p.strip()
            for p in str(_field(row, "applies_to") or "").replace(",", "\n").splitlines()
            if p.strip()
        ]
        if privilege and targets and privilege not in targets:
            continue
        out.append({
            "code": code,
            "description": _field(row, "description"),
            "requires_note": cint(_field(row, "requires_note", 0)),
            "applies_to": targets,
        })
    return out


MERGE_DISCARD_PREFIX = "Added to check "


def validate_void_reason_prefix(reason):
    if isinstance(reason, str) and reason.strip().casefold().startswith(MERGE_DISCARD_PREFIX.casefold()):
        _refuse(CODE_REASON_INVALID, "This reason is reserved for merging checks. Choose another void reason.")


def resolve_pos_reason(
    privilege: str,
    pos_profile: str | None,
    reason: Any,
    note: Any = None,
    is_waste: Any = 0,
    *,
    fallback_validator=None,
    invoice_for_fallback=None,
    fallback_privileges: tuple[str, ...] = (),
) -> dict[str, Any]:
    """Validate and normalise a POS Reason (with graceful legacy fallback when no POS Reason rows exist)."""
    fr = _f()
    if privilege in {"cancel_check", "void_sent_item", "reduce_sent_qty"}:
        validate_void_reason_prefix(reason)
    reasons = _active_pos_reasons(privilege)
    if not reasons and fallback_privileges:
        for alt_priv in fallback_privileges:
            reasons = _active_pos_reasons(alt_priv)
            if reasons:
                break
    clean_note = note.strip() if isinstance(note, str) else ""

    # Honour POS Privilege Rule `requires_reason=0` when caller supplied no reason.
    if (not isinstance(reason, str) or not reason.strip()) and not clean_note and cint(is_waste) == 0:
        ov = _override_module()
        profile_name = _safe_profile_name(pos_profile)
        if ov is not None and profile_name and callable(getattr(ov, "requires_reason", None)):
            try:
                privs_to_check = (privilege, *fallback_privileges)
                if any(ov.requires_reason(profile_name, p) is False for p in privs_to_check):
                    return {
                        "code": "",
                        "description": "",
                        "note": "",
                        "display": "",
                        "stored": "",
                        "is_waste": False,
                    }
            except Exception:
                pass

    if reasons:
        if not isinstance(reason, str) or not reason.strip():
            _refuse(CODE_REASON_REQUIRED, "Choose a reason before continuing.", fr.ValidationError)
        candidate = reason.strip()

        # Support legacy "Other: <note>" syntax cleanly when OTHER reason exists.
        if candidate.startswith("Other: ") and not clean_note:
            other_row = next((r for r in reasons if str(r.get("code") or "").upper() == "OTHER"), None)
            if other_row is not None:
                clean_note = candidate[len("Other: "):].strip()
                candidate = other_row["code"]

        matched = None
        for row in reasons:
            if candidate == row.get("code") or candidate == row.get("description"):
                matched = row
                break
        if matched is None:
            cand_low = candidate.lower()
            prefix_matches = [
                row
                for row in reasons
                if str(row.get("description") or "").lower().startswith(cand_low + " /")
            ]
            if len(prefix_matches) == 1:
                matched = prefix_matches[0]

        if matched is None:
            _refuse(CODE_REASON_INVALID, "Choose an active configured reason.", fr.ValidationError)

        if cint(matched.get("requires_note")) == 1 and len(clean_note) < 4:
            _refuse(
                CODE_REASON_NOTE_REQUIRED,
                "Enter a note of at least 4 characters for this reason.",
                fr.ValidationError,
            )

        code = str(matched["code"])
        description = str(matched.get("description") or code)
        waste_flag = _is_waste_reason(code, description, is_waste=is_waste)
        text = f"{description}: {clean_note}" if clean_note else description
        display = f"[WASTE] {text}" if waste_flag else text
        stored = f"Other: {clean_note}" if code.upper() == "OTHER" and clean_note else text
        return {
            "code": code,
            "description": description,
            "note": clean_note,
            "display": display,
            "stored": stored,
            "is_waste": waste_flag,
        }

    # No POS Reason rows configured on this site yet: keep existing POS Profile / 4-char rule usable.
    if fallback_validator is not None and invoice_for_fallback is not None:
        stored = fallback_validator(invoice_for_fallback, reason)
    else:
        if not isinstance(reason, str) or len(reason.strip()) < 4:
            _refuse(CODE_REASON_REQUIRED, "Enter a reason (at least 4 characters).", fr.ValidationError)
        stored = reason.strip()
        if clean_note:
            stored = f"{stored}: {clean_note}"

    waste_flag = _is_waste_reason(stored, stored, is_waste=is_waste)
    display = f"[WASTE] {stored}" if waste_flag else stored
    return {
        "code": stored,
        "description": stored,
        "note": clean_note,
        "display": display,
        "stored": stored,
        "is_waste": waste_flag,
    }


def write_authorisation_log(
    *,
    requester: str | None,
    approver: str | None,
    privilege: str,
    pos_profile: str | None,
    company: str | None,
    reference_doctype: str,
    reference_name: str,
    claim: dict[str, Any],
    reason: str = "",
    outcome: str = "Consumed",
    refusal_code: str = "",
) -> None:
    """Record a server-managed POS Authorisation Log entry (insert-only, never leaks PINs)."""
    fr = _f()
    try:
        if fr.db.table_exists("POS Authorisation Log") is not True:
            return
    except Exception:
        return
    doc = fr.get_doc(
        {
            "doctype": "POS Authorisation Log",
            "requester": requester,
            "approver": approver,
            "privilege": privilege,
            "pos_profile": pos_profile,
            "company": company,
            "reference_doctype": reference_doctype,
            "reference_name": reference_name,
            "claim_values": json.dumps(claim or {}, sort_keys=True, separators=(",", ":"), default=str),
            "reason": str(reason or "").strip()[:500],
            "outcome": outcome,
            "refusal_code": refusal_code,
            "event_time": _now_dt(),
        }
    )
    doc.flags.pos_override_server_insert = True
    doc.insert(ignore_permissions=True)


def is_override_policy_active(company: str | None) -> bool:
    """True when `ury.ury_pos.override` is present and active rules exist for `company`."""
    if not isinstance(company, str) or not company.strip():
        return False
    ov = _override_module()
    if ov is None:
        return False
    fr = _f()
    try:
        if fr.db.table_exists("POS Privilege Rule") is not True:
            return False
    except Exception:
        return False
    return bool(ov.is_policy_active(company))


def can_perform_pos_privilege(
    user: str | None,
    pos_profile: str | None,
    privilege: str,
    *,
    percent: float | None = None,
    amount: float | None = None,
    privilege_group: int = 0,
    fallback_privileges: tuple[str, ...] = (),
) -> bool:
    """True if `user` can perform `privilege` alone under POS Privilege Rules (via `ury.ury_pos.override`)."""
    fr = _f()
    profile_name = _safe_profile_name(pos_profile)
    actor = user or getattr(getattr(fr, "session", None), "user", None) or ""
    ov = _override_module()
    if ov is None or not profile_name or not callable(getattr(ov, "may_perform", None)):
        return False
    if ov.may_perform(
        actor,
        profile_name,
        privilege,
        percent=percent,
        amount=amount,
        privilege_group=privilege_group,
    ):
        return True
    for alt_priv in fallback_privileges:
        if ov.may_perform(
            actor,
            profile_name,
            alt_priv,
            percent=percent,
            amount=amount,
            privilege_group=privilege_group,
        ):
            return True
    return False


class _VerifiedNewReturnProof:
    """In-process proof for newly inserted POS Return docs whose name is assigned during `insert()`."""

    __slots__ = ("doc", "privilege")

    def __init__(self, doc: Any, privilege: str):
        self.doc = doc
        self.privilege = privilege


def mark_verified_pos_approval(doc, privilege: str, approval=None) -> None:
    """Attach B2a's unforgeable in-process approval proof to `doc` when available."""
    if doc is not None and hasattr(doc, "flags"):
        setattr(doc.flags, f"_pos_verified_{privilege}_proof", _VerifiedNewReturnProof(doc, privilege))
    ov = _override_module()
    if ov is not None and hasattr(ov, "mark_verified_approval") and doc is not None:
        ov.mark_verified_approval(doc, privilege, approval)


def _select_token_claim_and_privilege(
    ov,
    token: str,
    privilege: str,
    claim: dict[str, Any],
    fallback_privileges: tuple[str, ...],
    alt_claim: dict[str, Any] | None,
) -> tuple[str, dict[str, Any]]:
    """Choose between B5a's claim/privilege and B2a's compat claim without weakening hash checks."""
    if not fallback_privileges and alt_claim is None:
        return privilege, claim
    hash_fn = getattr(ov, "_token_digest", None) or getattr(ov, "_hash_token", None)
    if not callable(hash_fn):
        return privilege, claim
    token_hash = hash_fn(str(token).strip())
    fr = _f()
    row = None
    try:
        has_isolated = getattr(ov, "_has_real_isolated_db", None)
        with_isolated = getattr(ov, "_with_isolated_db", None)
        if callable(has_isolated) and has_isolated() and callable(with_isolated):
            def _fetch(db):
                rows = db.sql(
                    """
                    SELECT `privilege`, `claim_values`
                    FROM `tabPOS Authorisation Log`
                    WHERE `token_hash` = %s AND `outcome` = 'Approved'
                    LIMIT 1
                    """,
                    (token_hash,),
                    as_dict=True,
                )
                return rows[0] if rows else None

            row = with_isolated(_fetch, commit=False)
        else:
            if fr.db.table_exists("POS Authorisation Log") is not True:
                return privilege, claim
            row = fr.db.get_value(
                "POS Authorisation Log",
                {"token_hash": token_hash, "outcome": "Approved"},
                ["privilege", "claim_values"],
                as_dict=True,
            )
    except Exception:
        return privilege, claim
    if not row:
        return privilege, claim
    stored_priv = _field(row, "privilege")
    chosen_priv = stored_priv if stored_priv in (privilege, *fallback_privileges) else privilege
    chosen_claim = claim
    if alt_claim is not None:
        raw_cv = _field(row, "claim_values") or ""
        if isinstance(raw_cv, str) and '"action":' in raw_cv:
            chosen_claim = alt_claim
    return chosen_priv, chosen_claim


def require_pos_override(
    privilege: str,
    pos_profile: str | None,
    reference_doctype: str,
    reference_name: str,
    claim: dict[str, Any],
    *,
    approval_token: str | None = None,
    percent: float | None = None,
    amount: float | None = None,
    privilege_group: int = 0,
    forbid_solo: bool = False,
    doc=None,
    fallback_privileges: tuple[str, ...] = (),
    alt_claim: dict[str, Any] | None = None,
) -> str:
    """Enforce Simphony/SAP privilege or single-use manager PIN token and always log use."""
    fr = _f()
    ov = _override_module()
    profile_name = _safe_profile_name(pos_profile)
    company = (
        fr.db.get_value("POS Profile", profile_name, "company")
        if profile_name
        else None
    )
    if not isinstance(company, str):
        company = None
    user = getattr(getattr(fr, "session", None), "user", None) or ""

    if approval_token:
        if ov is None:
            _refuse(CODE_AUTH_REQUIRED, "Manager approval service is unavailable.", fr.PermissionError)
        chosen_priv, chosen_claim = _select_token_claim_and_privilege(
            ov, approval_token, privilege, claim, fallback_privileges, alt_claim
        )
        limit_kwargs = {"reference_doctype": reference_doctype}
        if amount is not None:
            limit_kwargs["approval_amount"] = amount
        consumed = ov.consume(approval_token, chosen_priv, profile_name, reference_name, chosen_claim, **limit_kwargs)
        if doc is not None:
            mark_verified_pos_approval(doc, chosen_priv, consumed)
            if chosen_priv != privilege:
                mark_verified_pos_approval(doc, privilege, consumed)
        return str(consumed.approver)

    def add_challenge():
        attach_auth_challenge(
            privilege=privilege, pos_profile=profile_name,
            reference_doctype=reference_doctype, reference_name=reference_name,
            claim=claim, amount=amount, percent=percent, framework=fr,
        )

    if forbid_solo:
        add_challenge()
        _refuse(CODE_AUTH_REQUIRED, "A different manager must approve this action.", fr.PermissionError)

    if ov is None or not profile_name or not callable(getattr(ov, "may_perform", None)):
        add_challenge()
        _refuse(CODE_AUTH_REQUIRED, "A manager must approve this action.", fr.PermissionError)

    allowed_priv = None
    if ov.may_perform(
        user,
        profile_name,
        privilege,
        percent=percent,
        amount=amount,
        privilege_group=privilege_group,
    ):
        allowed_priv = privilege
    else:
        for alt_priv in fallback_privileges:
            if ov.may_perform(
                user,
                profile_name,
                alt_priv,
                percent=percent,
                amount=amount,
                privilege_group=privilege_group,
            ):
                allowed_priv = alt_priv
                break
    if allowed_priv is None:
        add_challenge()
        if callable(getattr(ov, "require", None)):
            ov.require(
                privilege,
                profile_name,
                reference_name,
                claim,
                token=None,
                percent=percent,
                amount=amount,
                privilege_group=privilege_group,
            )
            allowed_priv = privilege
        else:
            _refuse(CODE_AUTH_REQUIRED, "A manager must approve this action.", fr.PermissionError)
    if doc is not None:
        mark_verified_pos_approval(doc, allowed_priv)
        if allowed_priv != privilege:
            mark_verified_pos_approval(doc, privilege)
    write_authorisation_log(
        requester=user,
        approver=user,
        privilege=allowed_priv,
        pos_profile=profile_name,
        company=company,
        reference_doctype=reference_doctype,
        reference_name=reference_name,
        claim=claim,
        reason=str(claim.get("reason") or ""),
        outcome="Consumed",
    )
    return user


_MODIFIER_BUNDLE_ITEM_FIELDS = (
    "reservation_line_key",
    "custom_parent_line_key",
    "custom_line_role",
    "custom_is_modifier",
    "custom_modifier_prefix",
    "custom_modifier_group",
    "custom_modifier_option",
    "custom_modifiers_json",
    "custom_bundle_overrides_json",
    "custom_inherit_parent_routing",
    "custom_hide_unpriced_on_receipt",
    "comment",
    "custom_course",
)

_PRIVILEGED_PRICING_ITEM_FIELDS = (
    "custom_original_price_list_rate",
    "custom_price_overridden",
    "custom_price_override_reason",
    "custom_price_override_approver",
    "custom_is_open_item",
    "custom_open_item_reference",
    "custom_is_complimentary",
    "custom_comp_type",
    "custom_comp_reason",
    "custom_comp_approver",
    "custom_efris_tax_category",
)

_PRIVILEGED_PRICING_HEADER_FIELDS = (
    "custom_is_complimentary",
    "custom_comp_type",
    "custom_comp_reason",
    "custom_comp_approver",
    "custom_tax_exempt",
    "custom_tax_exempt_reason",
    "custom_tax_exempt_certificate",
    "custom_tax_exempt_approver",
    "custom_tax_exempt_customer",
    "custom_efris_tax_category",
    "custom_service_charge_waived",
    "custom_service_charge_override_rate",
    "custom_service_charge_override_amount",
    "custom_service_charge_reason",
    "custom_service_charge_approver",
)


def _copy_item_modifier_and_bundle_fields(src_row: Any, dst_payload: dict[str, Any]) -> None:
    """Copy #156 modifier linkage, prep notes, and Product Bundle override metadata onto a target item dict."""
    for fname in _MODIFIER_BUNDLE_ITEM_FIELDS:
        val = _field(src_row, fname, None)
        if val is None:
            continue
        if fname in ("custom_is_modifier", "custom_inherit_parent_routing", "custom_hide_unpriced_on_receipt"):
            dst_payload[fname] = cint(val)
        else:
            dst_payload[fname] = val


def _copy_item_privileged_pricing_fields(src_row: Any, dst_payload: dict[str, Any]) -> None:
    """Copy #152 privileged item pricing/override/comp metadata onto a target item dict."""
    for fname in _PRIVILEGED_PRICING_ITEM_FIELDS:
        val = _field(src_row, fname, None)
        if val not in (None, "", 0, 0.0):
            dst_payload[fname] = val
    base_plr = _field(src_row, "base_price_list_rate", None)
    if base_plr not in (None, 0, 0.0):
        dst_payload["base_price_list_rate"] = flt(base_plr)
    if (
        cint(_field(src_row, "ignore_pricing_rule", 0)) == 1
        or cint(_field(src_row, "custom_price_overridden", 0)) == 1
        or cint(_field(src_row, "custom_is_complimentary", 0)) == 1
    ):
        dst_payload["ignore_pricing_rule"] = 1


def _linked_child_rows_for_parent(orig_items: list[Any], parent_row: Any) -> list[Any]:
    """Return priced child modifier / combo upcharge rows linked to `parent_row`."""
    if cint(_field(parent_row, "custom_is_modifier", 0)) == 1:
        return []
    parent_key = (_field(parent_row, "reservation_line_key") or "").strip()
    if not parent_key:
        return []
    parent_name = _field(parent_row, "name")
    return [
        row
        for row in orig_items
        if _field(row, "name") != parent_name
        and cint(_field(row, "custom_is_modifier", 0)) == 1
        and (_field(row, "custom_parent_line_key") or "").strip() == parent_key
        and _dec(_field(row, "qty", 0)) > 0
    ]


def _required_child_return_qty(
    parent_sold: Decimal,
    parent_rem: Decimal,
    req_parent: Decimal,
    child_sold: Decimal,
    child_rem: Decimal,
) -> Decimal:
    """Minimum linked child qty that must accompany a parent return so no child is left orphaned."""
    if req_parent <= 0 or child_rem <= 0:
        return Decimal("0")
    parent_rem_after = parent_rem - req_parent
    if parent_rem_after <= Decimal("1e-9"):
        return child_rem
    if parent_sold > 0:
        scaled = (child_sold * req_parent) / parent_sold
        rounded = scaled.to_integral_value(rounding=ROUND_HALF_UP)
        if abs(scaled - rounded) < Decimal("1e-6"):
            return min(child_rem, rounded)
        max_remaining_child = ((child_sold * parent_rem_after) / parent_sold).to_integral_value(
            rounding=ROUND_CEILING
        )
        return max(Decimal("0"), min(child_rem, child_rem - max_remaining_child))
    return Decimal("0")


def _expand_stock_waste_items(waste_items: list[dict[str, Any]], default_warehouse: str | None) -> list[dict[str, Any]]:
    """Expand Product Bundles (honoring `custom_bundle_overrides_json`) and filter to stock items only."""
    fr = _f()
    expanded: list[dict[str, Any]] = []
    for entry in waste_items:
        item_code = entry.get("item_code")
        qty = flt(entry.get("qty"))
        if not item_code or qty <= 0:
            continue
        if (entry.get("custom_line_role") or "") == "Combo Upcharge":
            continue
        warehouse = entry.get("warehouse") or default_warehouse

        raw_overrides = entry.get("custom_bundle_overrides_json") or entry.get("bundle_overrides")
        bundle_name = fr.db.exists("Product Bundle", {"new_item_code": item_code})
        if not (isinstance(bundle_name, str) and bundle_name):
            bundle_val = fr.db.get_value("Product Bundle", {"new_item_code": item_code}, "name")
            if isinstance(bundle_val, str) and bundle_val:
                bundle_name = bundle_val
            elif fr.db.exists("Product Bundle", item_code):
                bundle_name = item_code

        if isinstance(bundle_name, str) and bundle_name:
            resolved_components = []
            try:
                from ury.ury.api.ury_bundle_resolver import resolve_bundle_components

                resolved_components = resolve_bundle_components(
                    item_code, overrides=raw_overrides, qty=qty
                ) or []
            except Exception:
                resolved_components = []

            if resolved_components:
                for comp in resolved_components:
                    comp_code = _field(comp, "item_code")
                    comp_qty = flt(_field(comp, "qty"))
                    if not comp_code or comp_qty <= 0:
                        continue
                    comp_info = fr.db.get_value(
                        "Item", comp_code, ["is_stock_item", "stock_uom"], as_dict=True
                    )
                    if comp_info is not None and cint(_field(comp_info, "is_stock_item", 0)) == 1:
                        expanded.append({
                            "item_code": comp_code,
                            "qty": comp_qty,
                            "uom": _field(comp, "uom") or _field(comp_info, "stock_uom"),
                            "warehouse": warehouse,
                        })
                continue

            components = fr.get_all(
                "Product Bundle Item",
                filters={"parent": bundle_name, "parenttype": "Product Bundle"},
                fields=["item_code", "qty", "uom"],
                order_by="idx",
            ) or []
            for comp in components:
                comp_code = _field(comp, "item_code")
                comp_info = fr.db.get_value(
                    "Item", comp_code, ["is_stock_item", "stock_uom"], as_dict=True
                )
                if comp_info is not None and cint(_field(comp_info, "is_stock_item", 0)) == 1:
                    expanded.append({
                        "item_code": comp_code,
                        "qty": qty * flt(_field(comp, "qty") or 1),
                        "uom": _field(comp, "uom") or _field(comp_info, "stock_uom"),
                        "warehouse": warehouse,
                    })
            continue

        item_info = fr.db.get_value("Item", item_code, ["is_stock_item", "stock_uom"], as_dict=True)
        if item_info is not None and cint(_field(item_info, "is_stock_item", 0)) == 1:
            expanded.append({
                "item_code": item_code,
                "qty": qty,
                "uom": entry.get("uom") or _field(item_info, "stock_uom"),
                "warehouse": warehouse,
            })
    return expanded


def _resolve_waste_expense_account(company: str | None) -> str | None:
    if not company:
        return None
    fr = _f()
    accounts = fr.get_all(
        "Account",
        filters={
            "account_name": "Wastage and Spoilage",
            "company": company,
            "is_group": 0,
            "root_type": "Expense",
        },
        pluck="name",
        limit_page_length=2,
    )
    if isinstance(accounts, list) and len(accounts) == 1:
        return accounts[0]
    return fr.db.get_value("Company", company, "stock_adjustment_account")


def _resolve_waste_cost_center(pos_profile, company: str | None, branch: str | None) -> str | None:
    fr = _f()
    cc = _field(pos_profile, "cost_center") if pos_profile else None
    if cc:
        return cc
    if branch:
        cc = fr.db.get_value("Cost Center", {"branch": branch, "is_group": 0}, "name")
        if cc:
            return cc
    if company:
        return fr.db.get_value("Company", company, "cost_center")
    return None


def post_waste_stock_entry(
    pos_invoice,
    pos_profile,
    waste_items: list[dict[str, Any]],
    reason_info: dict[str, Any],
    *,
    cancel_kot_names: list[str] | None = None,
    approver: str | None = None,
) -> str | None:
    """Post a native ERPNext Stock Entry (Material Issue / Wastage) for wasted sent items.

    Skips non-stock items cleanly. Links the Stock Entry onto created cancel KOTs and
    onto the invoice when the link fields exist.
    """
    fr = _f()
    default_wh = _field(pos_profile, "warehouse") if pos_profile else None
    stock_lines = _expand_stock_waste_items(waste_items, default_wh)
    if not stock_lines:
        return None

    company = _field(pos_invoice, "company") or (_field(pos_profile, "company") if pos_profile else None)
    branch = _field(pos_invoice, "branch") or (_field(pos_profile, "branch") if pos_profile else None)

    use_wastage_type = (
        bool(fr.db.exists("Stock Entry Type", "Wastage"))
        and fr.db.get_value("Stock Entry Type", "Wastage", "purpose") == "Material Issue"
    )
    entry_type = "Wastage" if use_wastage_type else "Material Issue"
    expense_account = _resolve_waste_expense_account(company)
    cost_center = _resolve_waste_cost_center(pos_profile, company, branch)

    se = fr.new_doc("Stock Entry")
    se.stock_entry_type = entry_type
    se.purpose = "Material Issue"
    se.company = company
    if branch:
        se.branch = branch
    if default_wh:
        se.from_warehouse = default_wh
    se.posting_date = _today_date()
    se.posting_time = _now_time()

    if _has_field("Stock Entry", "custom_wastage_reason"):
        se.custom_wastage_reason = _map_wastage_reason(
            reason_info.get("code", ""),
            reason_info.get("description", ""),
            reason_info.get("note", ""),
        )

    kot_ref = ", ".join(cancel_kot_names or [])
    requester = getattr(getattr(fr, "session", None), "user", None) or ""
    se.remarks = (
        f"POS Waste | Check: {pos_invoice.name}"
        + (f" | Cancel KOT: {kot_ref}" if kot_ref else "")
        + f" | Reason: {reason_info.get('stored') or reason_info.get('code')}"
        + f" | By: {requester}"
        + (f" | Approved by: {approver}" if approver else "")
    )

    for line in stock_lines:
        row = {
            "item_code": line["item_code"],
            "qty": flt(line["qty"]),
            "s_warehouse": line["warehouse"] or default_wh,
            "allow_zero_valuation_rate": 1,
        }
        if line.get("uom"):
            row["uom"] = line["uom"]
        if expense_account:
            row["expense_account"] = expense_account
        if cost_center:
            row["cost_center"] = cost_center
        se.append("items", row)

    se.insert(ignore_permissions=True)
    se.submit()

    # Link the posted Stock Entry back onto the cancel KOT(s) and invoice when fields exist.
    if cancel_kot_names and _has_field("URY KOT", "custom_waste_stock_entry"):
        for kot_name in cancel_kot_names:
            try:
                kot_doc = fr.get_doc("URY KOT", kot_name)
                kot_doc.custom_waste_stock_entry = se.name
            except Exception:
                pass
            fr.db.set_value("URY KOT Items", {"parent": kot_name, "cancelled_qty": [">", 0]},
                            "disposition", "Wasted", update_modified=False)
            fr.db.set_value("URY KOT", kot_name, "custom_waste_stock_entry", se.name, update_modified=False)

    inv_name = _field(pos_invoice, "name")
    if _has_field("POS Invoice", "custom_waste_stock_entry") and isinstance(inv_name, str) and inv_name:
        if hasattr(pos_invoice, "db_set"):
            pos_invoice.db_set("custom_waste_stock_entry", se.name, update_modified=False)
        else:
            fr.db.set_value("POS Invoice", inv_name, "custom_waste_stock_entry", se.name, update_modified=False)

    return se.name


# ---------------------------------------------------------------------------
# Slice 2: POS Return / Refund at the till (Matrix row 9, tracker G34)
# ---------------------------------------------------------------------------


def _pos_invoice_field_precision(doc: Any = None, fieldname: str = "grand_total") -> int | None:
    """Return the actual POS Invoice currency field precision when known (ignoring unittest mocks)."""
    if doc is not None and getattr(type(doc), "__module__", "") != "unittest.mock":
        prec_fn = getattr(doc, "precision", None)
        if callable(prec_fn) and getattr(type(prec_fn), "__module__", "") != "unittest.mock":
            try:
                p = prec_fn(fieldname)
                if isinstance(p, int) and not isinstance(p, bool) and p >= 0:
                    return p
            except Exception:
                pass
    fr = _f()
    get_prec = getattr(fr, "get_precision", None)
    if callable(get_prec) and getattr(type(get_prec), "__module__", "") != "unittest.mock":
        try:
            p = get_prec("POS Invoice", fieldname)
            if isinstance(p, int) and not isinstance(p, bool) and p >= 0:
                return p
        except Exception:
            pass
    return None


def _currency_precision(currency: str | None, doc: Any = None) -> int:
    code = (currency or (_field(doc, "currency") if doc is not None else None) or "").strip().upper()
    if code in ZERO_DECIMAL_CURRENCIES:
        iso_prec = 0
    elif code in THREE_DECIMAL_CURRENCIES:
        iso_prec = 3
    else:
        iso_prec = 2
        if code:
            try:
                frac = _f().db.get_value("Currency", code, "fraction_units")
                if isinstance(frac, int) and not isinstance(frac, bool):
                    if frac <= 1:
                        iso_prec = 0
                    elif frac == 1000:
                        iso_prec = 3
                    elif frac == 100:
                        iso_prec = 2
            except Exception:
                pass

    field_prec = _pos_invoice_field_precision(doc, "grand_total")
    if field_prec is not None:
        return min(iso_prec, field_prec)
    return iso_prec


def _dec(value: Any) -> Decimal:
    return Decimal(str(value if value is not None else 0))


def _q(value: Any, precision: int) -> Decimal:
    dec_val = value if isinstance(value, Decimal) else _dec(value)
    quantum = Decimal("1") if precision <= 0 else Decimal(f"1e-{precision}")
    return dec_val.quantize(quantum, rounding=ROUND_HALF_UP)


def _parse_json_arg(val: Any) -> Any:
    if isinstance(val, str):
        return json.loads(val)
    return val


def _assert_same_outlet(doc_branch: str | None) -> None:
    fr = _f()
    actor = getattr(getattr(fr, "session", None), "user", None) or ""
    if actor == "Administrator":
        return
    if not isinstance(doc_branch, str) or not doc_branch.strip():
        return
    from ury.ury_pos.api import getBranch

    user_branch = getBranch()
    if isinstance(user_branch, str) and user_branch.strip() and user_branch.strip() != doc_branch.strip():
        _refuse(
            CODE_OUTLET_MISMATCH,
            "Not permitted to process checks from another outlet.",
            fr.PermissionError,
        )


_ROOM_CHARGE_NAME_RE = re.compile(
    r"(?:\broom[\s_-]*charge\b|\bguest[\s_-]*folio\b|\bfolio\b|\bpms[\s_-]*charge\b|\bpost[\s_-]*to[\s_-]*room\b|\broom[\s_-]*posting\b|^room$)",
    re.IGNORECASE,
)


def _is_room_charge_mode(mode_of_payment: str | None, *, company: str | None = None) -> bool:
    if not isinstance(mode_of_payment, str) or not mode_of_payment.strip():
        return False
    mode = mode_of_payment.strip()
    fr = _f()
    if isinstance(company, str) and company.strip() and _has_field("Company", "custom_guest_ledger_clearing"):
        try:
            clearing = fr.db.get_value("Company", company.strip(), "custom_guest_ledger_clearing")
            if isinstance(clearing, str) and clearing.strip():
                acct = fr.db.get_value(
                    "Mode of Payment Account",
                    {"parent": mode, "company": company.strip()},
                    "default_account",
                )
                if isinstance(acct, str) and acct.strip() == clearing.strip():
                    return True
        except Exception:
            pass
    if _has_field("Mode of Payment", "custom_is_room_charge"):
        try:
            flagged = fr.db.get_value("Mode of Payment", mode, "custom_is_room_charge")
            if cint(flagged) == 1:
                return True
        except Exception:
            pass
    mop_type = fr.db.get_value("Mode of Payment", mode, "type")
    if isinstance(mop_type, str):
        mop_type_low = mop_type.strip().lower()
        if mop_type_low in ("room charge", "folio"):
            return True
        # Standard Cash / Bank / Phone modes (e.g. "Showroom Cash") are never room charges.
        if mop_type_low in ("cash", "bank", "phone"):
            return False
    return bool(_ROOM_CHARGE_NAME_RE.search(mode))


def _is_room_charge_invoice(inv) -> bool:
    room = _field(inv, "room_number")
    if isinstance(room, str) and room.strip():
        return True
    stay = _field(inv, "custom_room_charge_stay")
    if isinstance(stay, str) and stay.strip():
        return True
    company = _field(inv, "company")
    for p in _field(inv, "payments") or []:
        if flt(_field(p, "amount", 0)) > 0 and _is_room_charge_mode(_field(p, "mode_of_payment"), company=company):
            return True
    return False


def _tips_payable_account(doc: Any, pos_profile_doc: Any = None) -> str | None:
    if pos_profile_doc is not None:
        acct = _field(pos_profile_doc, "custom_tips_payable_account")
        if isinstance(acct, str) and acct.strip():
            return acct.strip()
    profile_name = _safe_profile_name(_field(doc, "pos_profile"))
    if profile_name:
        acct = _f().db.get_value("POS Profile", profile_name, "custom_tips_payable_account")
        if isinstance(acct, str) and acct.strip():
            return acct.strip()
    return None


def _is_tip_tax_row(row: Any, tips_account: str | None) -> bool:
    if not tips_account:
        return False
    return _field(row, "account_head") == tips_account and (_field(row, "charge_type") or "Actual") == "Actual"


def _get_charged_tip(doc: Any, pos_profile_doc: Any = None, precision: int | None = None) -> Decimal:
    raw = _field(doc, "custom_charged_tip", None)
    if raw is not None and flt(raw) != 0:
        val = _dec(raw)
        return _q(val, precision) if precision is not None else val
    tips_account = _tips_payable_account(doc, pos_profile_doc)
    if tips_account:
        tip_sum = sum(
            _dec(_field(t, "tax_amount", 0))
            for t in (_field(doc, "taxes") or [])
            if _is_tip_tax_row(t, tips_account)
        )
        if tip_sum != 0:
            return _q(tip_sum, precision) if precision is not None else tip_sum
    return Decimal("0")


def _clone_tax_row_dict(row: Any, *, tax_amount: float) -> dict[str, Any]:
    out: dict[str, Any] = {
        "charge_type": _field(row, "charge_type") or "Actual",
        "account_head": _field(row, "account_head"),
        "description": _field(row, "description") or _field(row, "account_head"),
        "rate": float(_field(row, "rate") or 0),
        "tax_amount": float(tax_amount),
        "included_in_print_rate": cint(_field(row, "included_in_print_rate", 0)),
    }
    if _field(row, "cost_center"):
        out["cost_center"] = _field(row, "cost_center")
    if cint(_field(row, "row_id", 0)) > 0:
        out["row_id"] = str(cint(_field(row, "row_id", 0)))
    if _field(row, "included_in_paid_amount") is not None:
        out["included_in_paid_amount"] = cint(_field(row, "included_in_paid_amount", 0))
    if _field(row, "branch"):
        out["branch"] = _field(row, "branch")
    if _field(row, "add_deduct_tax"):
        out["add_deduct_tax"] = _field(row, "add_deduct_tax")
    if _field(row, "custom_pos_charge_kind"):
        out["custom_pos_charge_kind"] = _field(row, "custom_pos_charge_kind")
    return out


_RATE_BASED_TAX_CHARGE_TYPES = {
    "On Net Total",
    "On Item Quantity",
    "On Previous Row Amount",
    "On Previous Row Total",
}
_PREVIOUS_ROW_TAX_CHARGE_TYPES = {
    "On Previous Row Amount",
    "On Previous Row Total",
}


def _all_items_have_account_tax_rate(doc: Any, account_head: str | None, *, items: Any = None) -> bool:
    """Return True when every positive-qty item explicitly declares a concrete rate or 'N/A' for `account_head`."""
    if not account_head:
        return False
    source_items = _field(doc, "items") if items is None else items
    positive_items = [r for r in (source_items or []) if flt(_field(r, "qty", 0)) > 0]
    if not positive_items:
        return False
    for row in positive_items:
        raw = _field(row, "item_tax_rate")
        if not raw:
            return False
        if isinstance(raw, str):
            try:
                parsed = json.loads(raw)
            except (TypeError, ValueError):
                return False
        elif isinstance(raw, dict):
            parsed = raw
        else:
            return False
        if not isinstance(parsed, dict) or account_head not in parsed:
            return False
        val = parsed[account_head]
        if not ((isinstance(val, (int, float)) and not isinstance(val, bool)) or val == "N/A"):
            return False
    return True


def _clone_collapsed_tax_rows(
    src: Any,
    rows_with_amounts: list[tuple[int, Any, Decimal]],
    *,
    items: Any = None,
) -> list[dict[str, Any]]:
    """Clone tax rows onto an unsplit return/replacement check, collapsing duplicate scoped split rows.

    Checks carrying `custom_split_balance` (from split rounds or Add Check merges) can hold
    multiple identical-signature tax rows partitioned across disjoint subsets of items via
    `ScopedSplitTaxes`. Reversal returns, partial returns, and replacement checks do not carry
    `custom_split_balance` / `ury_split_tax_scopes`, so cloning duplicate rate-based rows
    verbatim causes ERPNext to apply every row to every item (multiplying VAT).

    Preserves order, collapses duplicate scoped rows while summing `tax_amount`, remaps
    `row_id` references on `On Previous Row Amount` / `On Previous Row Total` rows, and coerces
    dangling previous-row references (whose base row was skipped/omitted) to non-recomputed `Actual`.
    """
    has_split_balance = bool(_field(src, "custom_split_balance"))
    collapsed: list[dict[str, Any]] = []
    collapsed_decimals: list[Decimal] = []
    key_to_out_idx: dict[tuple[Any, ...], int] = {}
    old_to_new_idx: dict[int, int] = {}
    acct_rate_coverage_cache: dict[str | None, bool] = {}

    for orig_idx, row, amt_dec in rows_with_amounts:
        charge_type = _field(row, "charge_type") or "Actual"
        account_head = _field(row, "account_head")
        rate = float(_field(row, "rate") or 0)
        incl_print = cint(_field(row, "included_in_print_rate", 0))
        incl_paid = cint(_field(row, "included_in_paid_amount", 0))
        cost_center = _field(row, "cost_center") or ""
        branch = _field(row, "branch") or ""
        add_deduct = _field(row, "add_deduct_tax") or "Add"
        charge_kind = _field(row, "custom_pos_charge_kind") or ""
        raw_row_id = _field(row, "row_id")

        mapped_row_id: str | None = None
        coerced_to_actual = False
        if charge_type in _PREVIOUS_ROW_TAX_CHARGE_TYPES:
            ref_idx = cint(raw_row_id)
            if ref_idx > 0 and ref_idx in old_to_new_idx:
                mapped_row_id = str(old_to_new_idx[ref_idx])
            else:
                coerced_to_actual = True
                charge_type = "Actual"
                rate = 0.0
                incl_print = 0
                incl_paid = 0

        collapse_key: tuple[Any, ...] | None = None
        use_item_rates = False
        if charge_type in _RATE_BASED_TAX_CHARGE_TYPES:
            if has_split_balance and charge_type in ("On Net Total", "On Item Quantity"):
                if account_head not in acct_rate_coverage_cache:
                    acct_rate_coverage_cache[account_head] = _all_items_have_account_tax_rate(
                        src, account_head, items=items
                    )
                use_item_rates = acct_rate_coverage_cache[account_head]
            rate_key = None if use_item_rates else round(rate, 9)
            row_id_key = mapped_row_id if charge_type in _PREVIOUS_ROW_TAX_CHARGE_TYPES else None
            collapse_key = (
                charge_type,
                account_head,
                rate_key,
                incl_print,
                incl_paid,
                cost_center,
                branch,
                add_deduct,
                charge_kind,
                row_id_key,
            )
        elif has_split_balance and charge_type == "Actual":
            description = _field(row, "description") or account_head or ""
            collapse_key = (
                "Actual",
                account_head,
                description,
                incl_print,
                incl_paid,
                cost_center,
                branch,
                add_deduct,
                charge_kind,
            )

        if collapse_key is not None and collapse_key in key_to_out_idx:
            out_pos = key_to_out_idx[collapse_key]
            collapsed_decimals[out_pos] += amt_dec
            collapsed[out_pos]["tax_amount"] = float(collapsed_decimals[out_pos])
            if use_item_rates and float(collapsed[out_pos].get("rate") or 0) == 0 and rate != 0:
                collapsed[out_pos]["rate"] = rate
            old_to_new_idx[orig_idx] = out_pos + 1
            continue

        cloned = _clone_tax_row_dict(row, tax_amount=float(amt_dec))
        if coerced_to_actual:
            cloned["charge_type"] = "Actual"
            cloned["rate"] = 0.0
            cloned["included_in_print_rate"] = 0
            cloned["included_in_paid_amount"] = 0
            cloned["dont_recompute_tax"] = 1
            cloned.pop("row_id", None)
        elif charge_type in _PREVIOUS_ROW_TAX_CHARGE_TYPES and mapped_row_id:
            cloned["row_id"] = mapped_row_id
        out_pos = len(collapsed)
        collapsed.append(cloned)
        collapsed_decimals.append(amt_dec)
        old_to_new_idx[orig_idx] = out_pos + 1
        if collapse_key is not None:
            key_to_out_idx[collapse_key] = out_pos

    return collapsed


def _copy_item_tax_fields(src_row: Any, dst_row: dict[str, Any]) -> None:
    if _field(src_row, "item_tax_template"):
        dst_row["item_tax_template"] = _field(src_row, "item_tax_template")
    if _field(src_row, "item_tax_rate"):
        dst_row["item_tax_rate"] = _field(src_row, "item_tax_rate")


def _copy_currency_rate_fields(src: Any, dst: Any) -> None:
    """Preserve FX exchange rates from the source check so foreign-currency returns/reopens match exact FX."""
    conv = flt(_field(src, "conversion_rate", 0))
    if conv > 0:
        dst.conversion_rate = conv
    plc = _field(src, "price_list_currency")
    if plc:
        dst.price_list_currency = plc
    plc_conv = flt(_field(src, "plc_conversion_rate", 0))
    if plc_conv > 0:
        dst.plc_conversion_rate = plc_conv


def _pos_invoice_naming_series_options() -> list[str]:
    """Read live POS Invoice.naming_series Select options when installed."""
    try:
        meta = _f().get_meta("POS Invoice")
        field = meta.get_field("naming_series") if meta else None
        raw = getattr(field, "options", None)
        if isinstance(raw, str) and raw.strip():
            return [line.strip() for line in raw.splitlines() if line.strip()]
    except Exception:
        pass
    return []


def _copy_outlet_series_and_restaurant(orig: Any, dst: Any, *, pos_profile_doc: Any = None) -> None:
    """Preserve outlet `naming_series` (when valid on POS Invoice) and `restaurant` (when field exists)."""
    raw_series = _field(orig, "naming_series")
    if isinstance(raw_series, str) and raw_series.strip():
        series = raw_series.strip()
        options = _pos_invoice_naming_series_options()
        if not options or series in options:
            dst.naming_series = series

    raw_restaurant = _field(orig, "restaurant")
    if not (isinstance(raw_restaurant, str) and raw_restaurant.strip()) and pos_profile_doc is not None:
        raw_restaurant = _field(pos_profile_doc, "restaurant")
    if isinstance(raw_restaurant, str) and raw_restaurant.strip() and _has_field("POS Invoice", "restaurant"):
        dst.restaurant = raw_restaurant.strip()


def _default_zero_payment_mode(orig: Any, pos_profile_doc: Any = None) -> str | None:
    """Pick a valid till Mode of Payment for a zero-amount unpaid/reversal placeholder row.

    ERPNext v16 `POSInvoice.validate_mode_of_payment()` requires at least one payment row
    on save/validate; `clear_unallocated_mode_of_payments()` strips `amount == 0` rows on submit.
    """
    if pos_profile_doc is not None:
        prof_pays = _field(pos_profile_doc, "payments") or []
        for row in prof_pays:
            mop = _field(row, "mode_of_payment")
            if cint(_field(row, "default", 0)) == 1 and isinstance(mop, str) and mop.strip():
                return mop.strip()
        for row in prof_pays:
            mop = _field(row, "mode_of_payment")
            if isinstance(mop, str) and mop.strip():
                return mop.strip()
    for row in (_field(orig, "payments") or []):
        mop = _field(row, "mode_of_payment")
        if isinstance(mop, str) and mop.strip():
            return mop.strip()
    return None


def _account_currency_and_rate(orig: Any, profile_doc: Any, fr: Any) -> tuple[str, float]:
    """Return `(account_currency, conversion_rate)` for On Account exposure calculations."""
    company = _field(orig, "company") or (_field(profile_doc, "company") if profile_doc is not None else None)
    raw_company_currency = (
        fr.get_cached_value("Company", company, "default_currency")
        if isinstance(company, str) and company.strip()
        else None
    )
    inv_currency = (_field(orig, "currency") or (_field(profile_doc, "currency") if profile_doc is not None else "") or "").strip()
    acct_currency = (
        raw_company_currency.strip()
        if isinstance(raw_company_currency, str) and raw_company_currency.strip()
        else inv_currency
    )
    same_currency = not acct_currency or not inv_currency or acct_currency.upper() == inv_currency.upper()
    raw_conv = flt(_field(orig, "conversion_rate", 0))
    if same_currency:
        return acct_currency, raw_conv if raw_conv > 0 else 1.0
    return acct_currency, raw_conv


def _get_on_account_check_context(orig: Any, profile_doc: Any) -> dict[str, Any] | None:
    """Read-only On Account credit context for `get_returnable_check` (never throws or leaks balances)."""
    if profile_doc is None or cint(_field(profile_doc, "allow_partial_payment", 0)) != 1:
        return None
    from ury.ury_pos.credit import (
        balance,
        credit_limit,
        default_accounts,
        is_credit_held,
        overdue_limit_exceeded,
        require_credit_access,
    )

    fr = _f()
    customer = _field(orig, "customer") or ""
    customer_name = _field(orig, "customer_name") or customer
    company = _field(orig, "company") or _field(profile_doc, "company") or ""
    acct_currency, conv_rate = _account_currency_and_rate(orig, profile_doc, fr)

    is_default = (
        not customer
        or not _field(profile_doc, "customer")
        or customer in default_accounts(profile_doc)
    )
    if is_default:
        return {
            "enabled": True,
            "selectable": False,
            "eligible": False,
            "is_default_customer": True,
            "customer": customer,
            "customer_name": customer_name,
            "company": company,
            "currency": acct_currency,
            "conversion_rate": conv_rate or None,
            "limit": 0.0,
            "balance": 0.0,
            "available": 0.0,
            "credit_hold": False,
            "overdue_blocked": False,
            "disabled": False,
            "reason_code": "CREDIT-001",
            "reason": _tr("Select a named customer account."),
        }

    try:
        require_credit_access(profile_doc)
        if not fr.has_permission("Customer", "read", doc=customer):
            fr.throw(_tr("Not permitted to use this account."), fr.PermissionError)
    except Exception as exc:
        return {
            "enabled": True,
            "selectable": True,
            "eligible": False,
            "is_default_customer": False,
            "customer": customer,
            "customer_name": customer_name,
            "company": company,
            "currency": acct_currency,
            "conversion_rate": conv_rate or None,
            "limit": 0.0,
            "balance": 0.0,
            "available": 0.0,
            "credit_hold": False,
            "overdue_blocked": False,
            "disabled": False,
            "reason_code": "PERMISSION",
            "reason": str(exc) or _tr("Not permitted to charge accounts on this till."),
        }

    customer_disabled = cint(fr.db.get_value("Customer", customer, "disabled") or 0) == 1
    credit_hold = bool(is_credit_held(customer))
    overdue_blocked = bool(overdue_limit_exceeded(customer, company)[0])
    limit = flt(credit_limit(customer, company, for_update=False))
    current_bal = flt(balance(customer, company, orig.name, current=False))
    available = flt(limit) - current_bal

    eligible = True
    reason_code = None
    reason_msg = None
    if customer_disabled:
        eligible = False
        reason_code = "CREDIT-002"
        reason_msg = _tr("This customer is inactive.")
    elif credit_hold:
        eligible = False
        reason_code = "CREDIT-005"
        reason_msg = _tr("This customer account is on credit hold.")
    elif overdue_blocked:
        eligible = False
        reason_code = "CREDIT-006"
        reason_msg = _tr("This customer account has overdue invoices exceeding the allowed overdue limit.")
    elif limit <= 0:
        eligible = False
        reason_code = "CREDIT-003"
        reason_msg = _tr("This customer has no positive credit limit for the company.")

    return {
        "enabled": True,
        "selectable": True,
        "eligible": eligible,
        "is_default_customer": False,
        "customer": customer,
        "customer_name": customer_name,
        "company": company,
        "currency": acct_currency,
        "conversion_rate": conv_rate or None,
        "limit": float(limit),
        "balance": float(current_bal),
        "available": float(available),
        "credit_hold": credit_hold,
        "overdue_blocked": overdue_blocked,
        "disabled": customer_disabled,
        "reason_code": reason_code,
        "reason": reason_msg,
    }


def _unreferenced_return_roles(pos_profile_doc) -> set[str]:
    raw = _field(pos_profile_doc, "custom_unreferenced_return_roles") or ""
    if not isinstance(raw, str):
        return set()
    return {part.strip() for part in raw.replace(",", "\n").splitlines() if part.strip()}


def _assert_not_consolidated_or_day_closed(orig) -> None:
    """Allow returning already-consolidated checks, but block mid-consolidation races."""
    fr = _f()
    orig_name = _field(orig, "name")
    if _field(orig, "consolidated_invoice") or str(_field(orig, "status") or "") == "Consolidated":
        return
    if isinstance(orig_name, str) and orig_name:
        if fr.db.table_exists("POS Invoice Reference") is True:
            merge_rows = fr.db.sql(
                """
                SELECT piml.name
                FROM `tabPOS Invoice Merge Log` piml
                INNER JOIN `tabPOS Invoice Reference` pir
                    ON pir.parent = piml.name AND pir.parenttype = 'POS Invoice Merge Log'
                WHERE piml.docstatus IN (0, 1) AND pir.pos_invoice = %s
                LIMIT 1
                """,
                (orig_name,),
            )
            if merge_rows:
                _refuse(
                    CODE_RETURN_CONSOLIDATED,
                    "This check is currently being consolidated. Wait for consolidation to finish and try again.",
                    fr.ValidationError,
                )
            queued_close_rows = fr.db.sql(
                """
                SELECT pce.name
                FROM `tabPOS Closing Entry` pce
                INNER JOIN `tabPOS Invoice Reference` pir
                    ON pir.parent = pce.name AND pir.parenttype = 'POS Closing Entry'
                WHERE pce.docstatus = 1 AND pce.status = 'Queued' AND pir.pos_invoice = %s
                LIMIT 1
                """,
                (orig_name,),
            )
            if queued_close_rows:
                _refuse(
                    CODE_RETURN_CONSOLIDATED,
                    "This check is currently being consolidated. Wait for consolidation to finish and try again.",
                    fr.ValidationError,
                )


def _require_open_shift_for_return(orig) -> dict[str, Any] | None:
    """Require an open shift on the original check's till so the refund posts to today's till."""
    fr = _f()
    if fr.db.table_exists("POS Opening Entry") is not True:
        return None
    profile_name = _safe_profile_name(_field(orig, "pos_profile"))
    if not profile_name:
        _refuse(
            CODE_RETURN_NO_OPEN_SHIFT,
            "Open a shift on the till that sold this bill first. The refund is paid out of today's till.",
            fr.ValidationError,
        )
    opening_fields = ["name", "period_start_date", "posting_date"]
    if _has_field("POS Opening Entry", "custom_business_date"):
        opening_fields.append("custom_business_date")
    openings = (
        fr.get_all(
            "POS Opening Entry",
            filters={"pos_profile": profile_name, "docstatus": 1, "status": "Open"},
            fields=opening_fields,
            order_by="period_start_date desc",
        )
        or []
    )
    if not openings:
        _refuse(
            CODE_RETURN_NO_OPEN_SHIFT,
            "Open a shift on {0} first. The refund is paid out of today's till.",
            fr.ValidationError,
            profile_name,
        )

    # Ask the invoice controller before the cashier selects items or requests approval.
    probe = fr.new_doc("POS Invoice")
    probe.pos_profile = profile_name
    probe.company = _field(orig, "company")
    probe.is_return = 1
    now = _now_dt()
    probe.posting_date = now.date().isoformat()
    probe.posting_time = now.time().isoformat()
    probe.set_posting_time = 0

    message_count = len(fr.local.message_log)
    try:
        probe.validate_pos_opening_entry()
    except fr.ValidationError:
        # Remove the controller's translated refusal, preserving earlier notices.
        del fr.local.message_log[message_count:]
        if len(openings) > 1:
            _refuse(
                CODE_RETURN_SHIFT_MULTIPLE,
                "{0} has more than one open shift. Close the older one and try again.",
                fr.ValidationError,
                profile_name,
            )
        _refuse(
            CODE_RETURN_SHIFT_OUTDATED,
            "The open shift on {0} is from an earlier day. Close it, open a new one and try again.",
            fr.ValidationError,
            profile_name,
        )

    opening = openings[0]
    business_date = _field(opening, "custom_business_date")
    if not business_date:
        try:
            ctx = _shift_context(profile_name)
            if ctx.get("cutoff") is not None or ctx.get("hotel_date"):
                from ury.ury_pos.business_date import opening_business_date

                business_date = opening_business_date(opening, ctx["cutoff"])
        except Exception as exc:
            fr.log_error(
                title="POS refund business date unavailable",
                message=f"Using today's date after {type(exc).__name__}.",
            )
            business_date = None
    return {
        "opening": opening,
        "opening_name": _field(opening, "name"),
        "business_date": str(business_date)[:10] if business_date else _today_date(),
    }


def _load_prior_returns(orig_name: str, *, for_update: bool = False) -> list[Any]:
    fr = _f()
    if for_update:
        rows = fr.db.sql(
            """
            SELECT name FROM `tabPOS Invoice`
            WHERE return_against = %s AND is_return = 1 AND docstatus = 1
            ORDER BY creation ASC, name ASC
            FOR UPDATE
            """,
            (orig_name,),
        )
        names = [r[0] if isinstance(r, (list, tuple)) else _field(r, "name") for r in (rows or [])]
    else:
        names = fr.get_all(
            "POS Invoice",
            filters={"return_against": orig_name, "is_return": 1, "docstatus": 1},
            pluck="name",
        ) or []
    return [fr.get_doc("POS Invoice", n) for n in names if isinstance(n, str) and n]


def _prior_returned_qty_by_line(orig, prior_returns: list[Any]) -> dict[str, Decimal]:
    """Return already-returned positive quantities keyed by original `POS Invoice Item.name`."""
    returned: dict[str, Decimal] = {}
    orig_items = list(_field(orig, "items") or [])
    by_name = {_field(r, "name"): r for r in orig_items if _field(r, "name")}
    by_code: dict[str, list[Any]] = {}
    for r in orig_items:
        by_code.setdefault(_field(r, "item_code"), []).append(r)

    for ret in prior_returns:
        for row in _field(ret, "items") or []:
            qty_abs = abs(_dec(_field(row, "qty", 0)))
            if qty_abs <= 0:
                continue
            ref = _field(row, "pos_invoice_item")
            if ref and ref in by_name:
                returned[ref] = returned.get(ref, Decimal("0")) + qty_abs
                continue
            # Fallback when ERPNext/legacy return omitted pos_invoice_item: allocate FIFO by item_code.
            remaining = qty_abs
            for cand in by_code.get(_field(row, "item_code"), []):
                cname = _field(cand, "name")
                cap = _dec(_field(cand, "qty", 0)) - returned.get(cname, Decimal("0"))
                if cap <= 0:
                    continue
                take = min(remaining, cap)
                returned[cname] = returned.get(cname, Decimal("0")) + take
                remaining -= take
                if remaining <= 0:
                    break
    return returned


def _net_original_payments(orig, precision: int) -> list[dict[str, Any]]:
    """Return original positive payment modes net of `change_amount`."""
    raw_payments = [
        {"mode_of_payment": _field(p, "mode_of_payment"), "amount": _dec(_field(p, "amount", 0))}
        for p in (_field(orig, "payments") or [])
        if _dec(_field(p, "amount", 0)) > 0 and _field(p, "mode_of_payment")
    ]
    change = _dec(_field(orig, "change_amount", 0))
    if change > 0 and raw_payments:
        # Deduct change from Cash tender first (standard POS convention), then last tender.
        remaining_change = change
        for p in raw_payments:
            mop_type = _f().db.get_value("Mode of Payment", p["mode_of_payment"], "type")
            if mop_type == "Cash" or p["mode_of_payment"].strip().lower() == "cash":
                deduct = min(p["amount"], remaining_change)
                p["amount"] -= deduct
                remaining_change -= deduct
                if remaining_change <= 0:
                    break
        if remaining_change > 0:
            for p in reversed(raw_payments):
                deduct = min(p["amount"], remaining_change)
                p["amount"] -= deduct
                remaining_change -= deduct
                if remaining_change <= 0:
                    break

    # Aggregate by mode_of_payment preserving original order
    agg: dict[str, Decimal] = {}
    order: list[str] = []
    for p in raw_payments:
        amt = _q(p["amount"], precision)
        if amt <= 0:
            continue
        mop = p["mode_of_payment"]
        if mop not in agg:
            order.append(mop)
            agg[mop] = Decimal("0")
        agg[mop] += amt
    return [{"mode_of_payment": mop, "amount": agg[mop]} for mop in order]


def _default_refund_payments_for_amount(
    orig,
    prior_returns: list[Any],
    target_refund: Decimal,
    precision: int,
) -> list[dict[str, float]]:
    if target_refund <= 0:
        return []
    orig_net = _net_original_payments(orig, precision)
    prior_by_mop: dict[str, Decimal] = {}
    for ret in prior_returns:
        for p in _field(ret, "payments") or []:
            mop = _field(p, "mode_of_payment")
            amt = abs(_dec(_field(p, "amount", 0)))
            if mop and amt > 0:
                prior_by_mop[mop] = prior_by_mop.get(mop, Decimal("0")) + amt

    available: list[dict[str, Any]] = []
    for entry in orig_net:
        rem = entry["amount"] - prior_by_mop.get(entry["mode_of_payment"], Decimal("0"))
        if rem > 0:
            available.append({"mode_of_payment": entry["mode_of_payment"], "amount": rem})

    out: list[dict[str, float]] = []
    left = target_refund
    for entry in available:
        if left <= 0:
            break
        take = _q(min(left, entry["amount"]), precision)
        if take > 0:
            out.append({"mode_of_payment": entry["mode_of_payment"], "amount": float(take)})
            left -= take
    return out


def _allocated_split_return_vat(orig, qty_by_name, prior_qty, precision):
    """Use cumulative per-line VAT until the final returned unit exhausts its allocation."""
    raw = _field(orig, "custom_split_balance")
    if not raw:
        return {}
    try:
        saved = json.loads(raw)
    except (ValueError, TypeError):
        return {}
    if not isinstance(saved, dict) or not saved.get("details"):
        return {}
    bindings = saved.get("billing_rows", {})
    lines = {bindings.get(_field(row, "name")) or _field(row, "custom_origin_invoice_item") or _field(row, "name"): row
             for row in _field(orig, "items", [])}
    allocations = {}
    saved_taxes = saved.get("taxes", [])
    for index, tax in enumerate(_field(orig, "taxes", [])):
        if index >= len(saved_taxes) or not cint(_field(tax, "included_in_print_rate")):
            continue
        if saved_taxes[index].get("account_head") != _field(tax, "account_head"):
            continue
        details = [d for d in saved.get("details", []) if d.get("tax") == index]
        if not details or any(d.get("item") not in lines for d in details):
            continue
        if sum(_dec(d.get("amount")) for d in details) != _dec(_field(tax, "tax_amount")):
            continue
        returned = Decimal(0)
        for detail in details:
            row = lines[detail["item"]]
            name = _field(row, "name")
            if name in qty_by_name:
                sold = _dec(_field(row, "qty"))
                previous = prior_qty.get(name, Decimal(0))
                amount = _dec(detail["amount"])
                returned += (_q(amount * (previous + qty_by_name[name]) / sold, precision)
                             - _q(amount * previous / sold, precision))
        allocations[id(tax)] = returned
    return allocations


def _compute_return_plan(
    orig,
    prior_returns: list[Any],
    items_req: Any,
    refund_payments_req: Any = None,
    allow_different_tender: int = 0,
    pos_profile_doc=None,
) -> dict[str, Any]:
    """Compute exact proportional discount/tax/refund tender plan with cumulative-remainder closure."""
    fr = _f()
    parsed_items = _parse_json_arg(items_req)
    if not isinstance(parsed_items, list) or not parsed_items:
        _refuse(CODE_RETURN_INVALID_LINE, "Select at least one item to return.", fr.ValidationError)

    currency = _field(orig, "currency") or "UGX"
    precision = _currency_precision(currency, doc=orig)
    orig_items = list(_field(orig, "items") or [])
    orig_by_name = {_field(r, "name"): r for r in orig_items if _field(r, "name")}
    prior_qty = _prior_returned_qty_by_line(orig, prior_returns)

    # Aggregate requested qty per original row so duplicate payload entries cannot bypass caps.
    req_by_row: dict[str, Decimal] = {}
    req_order: list[str] = []
    for entry in parsed_items:
        if not isinstance(entry, dict):
            _refuse(CODE_RETURN_INVALID_LINE, "Each return line must be an object.", fr.ValidationError)
        row_name = entry.get("item_row_name") or entry.get("pos_invoice_item") or entry.get("name")
        if not isinstance(row_name, str) or row_name not in orig_by_name:
            _refuse(CODE_RETURN_INVALID_LINE, "Return item line was not found on the original check.", fr.ValidationError)
        qty_d = _dec(entry.get("qty", 0))
        if qty_d <= 0:
            _refuse(CODE_RETURN_INVALID_LINE, "Return quantity must be greater than zero.", fr.ValidationError)
        if row_name not in req_by_row:
            req_order.append(row_name)
            req_by_row[row_name] = Decimal("0")
        req_by_row[row_name] += qty_d

    # Proportionally include linked child modifiers / combo upcharges whenever a parent row is
    # returned so partial parent returns can never orphan priced child modifier lines.
    for row_name in list(req_order):
        parent_row = orig_by_name[row_name]
        linked_children = _linked_child_rows_for_parent(orig_items, parent_row)
        if not linked_children:
            continue
        parent_sold = _dec(_field(parent_row, "qty", 0))
        parent_rem = max(Decimal("0"), parent_sold - prior_qty.get(row_name, Decimal("0")))
        req_parent = req_by_row[row_name]
        insert_pos = req_order.index(row_name) + 1
        for child in linked_children:
            child_name = _field(child, "name")
            if not child_name:
                continue
            child_sold = _dec(_field(child, "qty", 0))
            child_rem = max(Decimal("0"), child_sold - prior_qty.get(child_name, Decimal("0")))
            min_child = _required_child_return_qty(parent_sold, parent_rem, req_parent, child_sold, child_rem)
            if min_child > Decimal("0"):
                existing_req = req_by_row.get(child_name, Decimal("0"))
                if existing_req + Decimal("1e-9") < min_child:
                    req_by_row[child_name] = min_child
                    if child_name not in req_order:
                        req_order.insert(insert_pos, child_name)
                        insert_pos += 1

    selected_lines: list[dict[str, Any]] = []
    this_gross = Decimal("0")
    for row_name in req_order:
        orig_row = orig_by_name[row_name]
        sold = _dec(_field(orig_row, "qty", 0))
        already = prior_qty.get(row_name, Decimal("0"))
        remaining = sold - already
        req_qty = req_by_row[row_name]
        if req_qty > remaining + Decimal("1e-9"):
            _refuse(
                CODE_RETURN_OVER_QTY,
                f"Cannot return {req_qty} of {_field(orig_row, 'item_name') or _field(orig_row, 'item_code')}; only {remaining} remaining.",
                fr.ValidationError,
            )
        rate = _dec(_field(orig_row, "rate", 0))
        line_gross = req_qty * rate
        if _field(orig, "custom_split_balance") and _field(orig_row, "amount") is not None:
            allocated = _dec(_field(orig_row, "amount"))
            line_gross = _q(allocated * (already + req_qty) / sold, precision) - _q(
                allocated * already / sold, precision,
            )
            rate = line_gross / req_qty
        this_gross += line_gross
        selected_lines.append({
            "item_row_name": row_name,
            "item_code": _field(orig_row, "item_code"),
            "item_name": _field(orig_row, "item_name") or _field(orig_row, "item_code"),
            "qty": float(req_qty),
            "rate": float(rate),
            "gross": float(_q(line_gross, precision)),
            "orig_row": orig_row,
        })

    orig_gross = sum(_dec(_field(r, "qty", 0)) * _dec(_field(r, "rate", 0)) for r in orig_items)
    if _field(orig, "custom_split_balance"):
        orig_gross = sum(_dec(_field(r, "amount", _dec(_field(r, "qty")) * _dec(_field(r, "rate"))))
                         for r in orig_items)
    if orig_gross <= 0:
        _refuse(CODE_RETURN_INVALID_LINE, "Original check has no returnable line total.", fr.ValidationError)

    tips_account = _tips_payable_account(orig, pos_profile_doc)
    orig_tip = _get_charged_tip(orig, pos_profile_doc, precision)

    prior_gross = Decimal("0")
    prior_discount = Decimal("0")
    prior_excl_tax = Decimal("0")
    prior_incl_tax = Decimal("0")
    prior_total = Decimal("0")
    prior_paid_refunded = Decimal("0")
    for ret in prior_returns:
        prior_gross += sum(abs(_dec(_field(r, "qty", 0))) * _dec(_field(r, "rate", 0)) for r in (_field(ret, "items") or []))
        prior_discount += _q(abs(_dec(_field(ret, "discount_amount", 0))), precision)
        for t in (_field(ret, "taxes") or []):
            if _is_tip_tax_row(t, tips_account):
                continue
            t_amt = abs(_dec(_field(t, "tax_amount", 0)))
            if cint(_field(t, "included_in_print_rate", 0)) == 0:
                prior_excl_tax += _q(t_amt, precision)
            else:
                prior_incl_tax += t_amt
        prior_total += _q(abs(_dec(_field(ret, "rounded_total") or _field(ret, "grand_total") or 0)), precision)
        prior_paid_refunded += _q(sum(abs(_dec(_field(p, "amount", 0))) for p in (_field(ret, "payments") or [])), precision)

    # Cumulative-remainder proportional discount allocation (zero drift at effective precision!).
    orig_discount = _q(abs(_dec(_field(orig, "discount_amount", 0))), precision)
    cum_gross = prior_gross + this_gross
    if orig_discount > 0:
        cum_discount = _q(min(orig_discount, orig_discount * cum_gross / orig_gross), precision)
        this_discount = max(Decimal("0"), cum_discount - prior_discount)
    else:
        this_discount = Decimal("0")

    # Separate exclusive taxes (added on top of net), inclusive taxes (embedded in print rate),
    # and #145 Tips Payable Actual rows (never prorated into partial item returns).
    orig_taxes = list(_field(orig, "taxes") or [])
    non_tip_taxes = [t for t in orig_taxes if not _is_tip_tax_row(t, tips_account)]
    excl_rows = [t for t in non_tip_taxes if cint(_field(t, "included_in_print_rate", 0)) == 0]
    incl_rows = [t for t in non_tip_taxes if cint(_field(t, "included_in_print_rate", 0)) == 1]

    orig_excl_tax = _q(sum((_dec(_field(t, "tax_amount", 0)) for t in excl_rows), Decimal("0")), precision)
    orig_incl_tax = sum((_dec(_field(t, "tax_amount", 0)) for t in incl_rows), Decimal("0"))
    orig_net = _q(orig_gross, precision) - orig_discount
    this_net = _q(this_gross, precision) - this_discount
    prior_net = _q(prior_gross, precision) - prior_discount

    if orig_excl_tax > 0 and orig_net > 0:
        cum_net = prior_net + this_net
        cum_excl_tax = _q(min(orig_excl_tax, orig_excl_tax * cum_net / orig_net), precision)
        this_excl_tax = max(Decimal("0"), cum_excl_tax - prior_excl_tax)
    else:
        this_excl_tax = Decimal("0")

    if orig_incl_tax > 0 and orig_net > 0:
        cum_net = prior_net + this_net
        incl_prec = max(precision, 2)
        cum_incl_tax = _q(min(orig_incl_tax, orig_incl_tax * cum_net / orig_net), incl_prec)
        this_incl_tax = max(Decimal("0"), cum_incl_tax - prior_incl_tax)
    else:
        this_incl_tax = Decimal("0")

    raw_orig_grand = _q(
        _dec(_field(orig, "rounded_total") or _field(orig, "grand_total") or (orig_net + orig_excl_tax)),
        precision,
    )
    # Item returns cap strictly against pre-tip check grand_total (server tips are not prorated out of items).
    orig_grand = max(Decimal("0"), raw_orig_grand - orig_tip)
    remaining_grand = max(Decimal("0"), orig_grand - prior_total)

    # Check if this return exhausts every remaining line on the check -> guarantee exact grand_total closure.
    is_final_return = all(
        (prior_qty.get(_field(r, "name"), Decimal("0")) + req_by_row.get(_field(r, "name"), Decimal("0"))) >= _dec(_field(r, "qty", 0)) - Decimal("1e-9")
        for r in orig_items
        if _dec(_field(r, "qty", 0)) > 0
    )
    if is_final_return:
        refund_total = remaining_grand
    else:
        refund_total = max(Decimal("0"), min(remaining_grand, _q(this_net + this_excl_tax, precision)))

    # Reconcile any 1-minor-unit rounding remainder cleanly into tax/discount so grand_total == paid_amount.
    computed = this_net + this_excl_tax
    diff = refund_total - computed
    if diff != 0:
        if orig_excl_tax > 0 and this_excl_tax + diff >= 0:
            this_excl_tax += diff
        elif orig_discount > 0 and this_discount - diff >= 0:
            this_discount -= diff
        elif orig_excl_tax > 0:
            this_excl_tax += diff
        else:
            this_discount = max(Decimal("0"), this_discount - diff)

    # Build native return taxes child table preserving BOTH exclusive AND tax-inclusive VAT rows in original order!
    excl_alloc: dict[int, Decimal] = {}
    if excl_rows and this_excl_tax > 0 and orig_excl_tax > 0:
        allocated = Decimal("0")
        for idx, t in enumerate(excl_rows):
            if idx == len(excl_rows) - 1:
                amt = this_excl_tax - allocated
            else:
                amt = _q(this_excl_tax * _dec(_field(t, "tax_amount", 0)) / orig_excl_tax, precision)
                allocated += amt
            excl_alloc[id(t)] = amt

    incl_alloc: dict[int, Decimal] = {}
    if incl_rows:
        incl_prec = max(precision, 2)
        allocated = Decimal("0")
        for idx, t in enumerate(incl_rows):
            if orig_incl_tax > 0 and this_incl_tax > 0:
                if idx == len(incl_rows) - 1:
                    amt = this_incl_tax - allocated
                else:
                    amt = _q(this_incl_tax * _dec(_field(t, "tax_amount", 0)) / orig_incl_tax, incl_prec)
                    allocated += amt
            else:
                amt = Decimal("0")
            incl_alloc[id(t)] = amt

        incl_alloc.update(_allocated_split_return_vat(orig, req_by_row, prior_qty, precision))
    orig_idx_by_id = {
        id(t): cint(_field(t, "idx", 0)) or pos
        for pos, t in enumerate(_field(orig, "taxes") or [], start=1)
    }
    selected_tax_rows: list[tuple[int, Any, Decimal]] = []
    for t in non_tip_taxes:
        orig_idx = orig_idx_by_id.get(id(t), 0)
        if cint(_field(t, "included_in_print_rate", 0)) == 1:
            amt = incl_alloc.get(id(t), Decimal("0"))
            selected_tax_rows.append((orig_idx, t, -amt))
        elif id(t) in excl_alloc:
            amt = excl_alloc[id(t)]
            selected_tax_rows.append((orig_idx, t, -amt))
    tax_rows_out = _clone_collapsed_tax_rows(
        orig,
        selected_tax_rows,
        items=[ln["orig_row"] for ln in selected_lines],
    )

    # Refund payment cap: never hand back more cash/tender than was actually paid!
    orig_net_payments = _net_original_payments(orig, precision)
    orig_net_paid = sum(p["amount"] for p in orig_net_payments)
    remaining_paid = max(Decimal("0"), orig_net_paid - prior_paid_refunded)
    max_cash_refundable = min(refund_total, remaining_paid)
    unpaid_credit_reduction = max(Decimal("0"), refund_total - max_cash_refundable)

    default_payments = _default_refund_payments_for_amount(orig, prior_returns, max_cash_refundable, precision)
    is_room_charge = _is_room_charge_invoice(orig)

    # Validate caller-supplied refund_payments if given; else use default same-tender payments.
    if refund_payments_req is not None:
        parsed_pay = _parse_json_arg(refund_payments_req)
        if not isinstance(parsed_pay, list):
            _refuse(CODE_RETURN_TENDER_MISMATCH, "Refund payments must be a list.", fr.ValidationError)
        orig_modes = {p["mode_of_payment"] for p in orig_net_payments}
        profile_modes = (
            {_field(p, "mode_of_payment") for p in (_field(pos_profile_doc, "payments") or []) if _field(p, "mode_of_payment")}
            if pos_profile_doc is not None
            else set()
        )
        normalized_payments: list[dict[str, float]] = []
        pay_sum = Decimal("0")
        for p in parsed_pay:
            mop = p.get("mode_of_payment") if isinstance(p, dict) else None
            amt = _q(_dec(p.get("amount", 0) if isinstance(p, dict) else 0), precision)
            if not isinstance(mop, str) or not mop.strip() or amt <= 0:
                _refuse(CODE_RETURN_TENDER_MISMATCH, "Each refund tender must have a valid payment method and positive amount.", fr.ValidationError)
            mop = mop.strip()
            if is_room_charge and not _is_room_charge_mode(mop):
                _refuse(
                    CODE_RETURN_ROOM_CHARGE,
                    "A room charge check can only be refunded back to the room folio, not cash or card.",
                    fr.ValidationError,
                )
            if mop not in orig_modes:
                if cint(allow_different_tender) != 1:
                    _refuse(
                        CODE_RETURN_DIFFERENT_TENDER,
                        "Refund must use the original payment method unless a manager approves a different tender.",
                        fr.ValidationError,
                    )
                if profile_modes and mop not in profile_modes:
                    _refuse(
                        CODE_RETURN_DIFFERENT_TENDER,
                        f"Payment method '{mop}' is not enabled on this till.",
                        fr.ValidationError,
                    )
            pay_sum += amt
            normalized_payments.append({"mode_of_payment": mop, "amount": float(amt)})

        if pay_sum > max_cash_refundable + Decimal("1e-9"):
            _refuse(
                CODE_RETURN_OVER_PAID,
                f"Refund tenders ({pay_sum}) cannot exceed the paid amount available to refund ({max_cash_refundable}).",
                fr.ValidationError,
            )
        if abs(pay_sum - max_cash_refundable) > Decimal("1e-9"):
            _refuse(
                CODE_RETURN_TENDER_MISMATCH,
                f"Refund tenders ({pay_sum}) must equal the refundable paid amount ({max_cash_refundable}).",
                fr.ValidationError,
            )
        final_payments = normalized_payments
    else:
        final_payments = default_payments

    return {
        "currency": currency,
        "conversion_rate": flt(_field(orig, "conversion_rate", 0)) or None,
        "precision": precision,
        "items": selected_lines,
        "subtotal": float(_q(this_gross, precision)),
        "discount_amount": float(this_discount),
        "tax_amount": float(this_excl_tax),
        "refund_total": float(refund_total),
        "max_cash_refundable": float(max_cash_refundable),
        "unpaid_credit_reduction": float(unpaid_credit_reduction),
        "default_refund_payments": default_payments,
        "refund_payments": final_payments,
        "tax_rows": tax_rows_out,
        "is_room_charge": is_room_charge,
        "is_fiscalised": is_fiscalised_invoice(orig),
    }


def _efris_select_options() -> list[str]:
    """Read live POS Invoice.efris_creditnote_reasoncode Select options when installed."""
    try:
        meta = _f().get_meta("POS Invoice")
        field = meta.get_field("efris_creditnote_reasoncode") if meta else None
        raw = getattr(field, "options", None)
        if isinstance(raw, str) and raw.strip():
            return [line.strip() for line in raw.splitlines() if line.strip()]
    except Exception:
        pass
    return []


def _match_efris_option(candidate: str, options: list[str]) -> str:
    if not options:
        return candidate
    if candidate in options:
        return candidate
    prefix = ""
    if ":" in candidate:
        prefix = candidate.split(":", 1)[0].strip() + ":"
    elif candidate.isdigit():
        prefix = candidate + ":"
    if prefix:
        for opt in options:
            if opt.startswith(prefix):
                return opt
    norm_cand = "".join(ch for ch in candidate.lower() if ch.isalnum())
    for opt in options:
        if "".join(ch for ch in opt.lower() if ch.isalnum()) == norm_cand:
            return opt
    return candidate


def _resolve_efris_credit_reason(reason_code: str, explicit_code: str | None = None) -> str:
    options = _efris_select_options()
    if isinstance(explicit_code, str) and explicit_code.strip():
        return _match_efris_option(explicit_code.strip(), options)
    mapped = EFRIS_REASON_MAP.get((reason_code or "").strip().upper(), DEFAULT_EFRIS_CREDIT_REASON)
    return _match_efris_option(mapped, options)


@_default_frappe.whitelist()
def get_returnable_check(invoice_id: str) -> dict[str, Any]:
    """Return a closed check's remaining returnable lines, tenders, and flags for the till UI."""
    fr = _f()
    orig = fr.get_doc("POS Invoice", invoice_id)
    _assert_same_outlet(_field(orig, "branch"))
    if cint(_field(orig, "docstatus", 0)) != 1:
        _refuse(CODE_RETURN_NOT_CLOSED, "Only closed checks can be returned.", fr.ValidationError)
    if cint(_field(orig, "is_return", 0)) == 1:
        _refuse(CODE_RETURN_OF_RETURN, "A return check cannot be returned again.", fr.ValidationError)
    if _field(orig, "custom_merged_pos_invoice"):
        _refuse(CODE_RETURN_MERGED, "Legacy linked merged checks cannot be returned individually.", fr.ValidationError)
    _assert_not_consolidated_or_day_closed(orig)
    _require_open_shift_for_return(orig)

    prior_returns = _load_prior_returns(orig.name, for_update=False)
    prior_qty = _prior_returned_qty_by_line(orig, prior_returns)
    currency = _field(orig, "currency") or "UGX"
    precision = _currency_precision(currency, doc=orig)
    orig_net_payments = _net_original_payments(orig, precision)
    orig_net_paid = sum(p["amount"] for p in orig_net_payments)
    prior_paid_refunded = sum(
        abs(_dec(_field(p, "amount", 0)))
        for ret in prior_returns
        for p in (_field(ret, "payments") or [])
    )

    items_out = []
    for row in _field(orig, "items") or []:
        rname = _field(row, "name")
        sold = _dec(_field(row, "qty", 0))
        returned = prior_qty.get(rname, Decimal("0"))
        rem = max(Decimal("0"), sold - returned)
        items_out.append({
            "item_row_name": rname,
            "item_code": _field(row, "item_code"),
            "item_name": _field(row, "item_name") or _field(row, "item_code"),
            "sold_qty": float(sold),
            "returned_qty": float(returned),
            "remaining_qty": float(rem),
            "rate": float(_field(row, "rate", 0)),
            "amount": float(_field(row, "amount", 0)),
            "reservation_line_key": _field(row, "reservation_line_key") or None,
            "custom_parent_line_key": _field(row, "custom_parent_line_key") or None,
            "custom_is_modifier": cint(_field(row, "custom_is_modifier", 0)),
            "custom_line_role": _field(row, "custom_line_role") or "Standard",
            "custom_modifier_prefix": _field(row, "custom_modifier_prefix") or "",
            "custom_modifier_group": _field(row, "custom_modifier_group") or None,
            "custom_modifier_option": _field(row, "custom_modifier_option") or None,
            "custom_modifiers_json": _field(row, "custom_modifiers_json") or "",
            "custom_bundle_overrides_json": _field(row, "custom_bundle_overrides_json") or "",
        })

    from ury.ury_pos.tender_policy import payment_mode_requirements

    profile_name = _safe_profile_name(_field(orig, "pos_profile"))
    profile_doc = fr.get_doc("POS Profile", profile_name) if profile_name and fr.db.exists("POS Profile", profile_name) else None
    orig_tip = _get_charged_tip(orig, profile_doc, precision)
    profile_modes = [
        _field(p, "mode_of_payment")
        for p in (_field(profile_doc, "payments") or [])
        if _field(p, "mode_of_payment")
    ]
    adjust_modes = [payment_mode_requirements(profile_doc, m, _frappe=fr) for m in profile_modes]
    is_rc = _is_room_charge_invoice(orig)
    room_charge_info = None
    if is_rc:
        rc_stay = _field(orig, "custom_room_charge_stay") or None
        rc_guest = None
        if isinstance(rc_stay, str) and rc_stay.strip():
            try:
                rc_guest = fr.db.get_value("Reservation", rc_stay.strip(), "guest_name") or None
            except Exception:
                rc_guest = None
        room_charge_info = {
            "room_number": _field(orig, "room_number") or None,
            "stay": rc_stay,
            "guest_name": rc_guest,
        }
    room_lookup_method = None
    if profile_doc is not None:
        raw_lookup = _field(profile_doc, "room_lookup_method") or _field(profile_doc, "custom_room_lookup_method")
        if isinstance(raw_lookup, str) and raw_lookup.strip():
            room_lookup_method = raw_lookup.strip()
    orig_grand = _q(_dec(_field(orig, "rounded_total") or _field(orig, "grand_total") or 0), precision)
    orig_outstanding = max(Decimal("0"), orig_grand - orig_net_paid)
    is_on_account_orig = bool(orig_grand > 0 and orig_net_paid <= 0 and orig_outstanding > 0)
    on_account_info = _get_on_account_check_context(orig, profile_doc)
    return {
        "invoice": orig.name,
        "pos_profile": profile_name,
        "branch": _field(orig, "branch"),
        "customer": _field(orig, "customer"),
        "currency": currency,
        "conversion_rate": flt(_field(orig, "conversion_rate", 0)) or None,
        "precision": precision,
        "grand_total": float(_field(orig, "rounded_total") or _field(orig, "grand_total") or 0),
        "discount_amount": float(_field(orig, "discount_amount") or 0),
        "total_taxes_and_charges": float(_field(orig, "total_taxes_and_charges") or 0),
        "charged_tip": float(orig_tip),
        "net_paid_amount": float(orig_net_paid),
        "already_refunded_amount": float(prior_paid_refunded),
        "remaining_refundable_amount": float(max(Decimal("0"), orig_net_paid - prior_paid_refunded)),
        "original_payments": [{"mode_of_payment": p["mode_of_payment"], "amount": float(p["amount"])} for p in orig_net_payments],
        "available_modes": profile_modes,
        "adjust_modes": adjust_modes,
        "is_room_charge": is_rc,
        "room_number": _field(orig, "room_number"),
        "room_charge": room_charge_info,
        "room_lookup_method": room_lookup_method,
        "is_on_account": is_on_account_orig,
        "on_account": on_account_info,
        "is_fiscalised": is_fiscalised_invoice(orig),
        "items": items_out,
        "reasons": _active_pos_reasons("return"),
    }


@_default_frappe.whitelist()
def preview_pos_return(
    original_invoice: str,
    items: Any,
    refund_payments: Any = None,
    allow_different_tender: int = 0,
) -> dict[str, Any]:
    """Read-only calculation of proportional discount, tax, and default refund tenders."""
    fr = _f()
    orig = fr.get_doc("POS Invoice", original_invoice)
    _assert_same_outlet(_field(orig, "branch"))
    if cint(_field(orig, "docstatus", 0)) != 1:
        _refuse(CODE_RETURN_NOT_CLOSED, "Only closed checks can be returned.", fr.ValidationError)
    if cint(_field(orig, "is_return", 0)) == 1:
        _refuse(CODE_RETURN_OF_RETURN, "A return check cannot be returned again.", fr.ValidationError)
    if _field(orig, "custom_merged_pos_invoice"):
        _refuse(CODE_RETURN_MERGED, "Legacy linked merged checks cannot be returned individually.", fr.ValidationError)
    _assert_not_consolidated_or_day_closed(orig)
    _require_open_shift_for_return(orig)

    profile_name = _safe_profile_name(_field(orig, "pos_profile"))
    profile_doc = fr.get_doc("POS Profile", profile_name) if profile_name and fr.db.exists("POS Profile", profile_name) else None
    prior_returns = _load_prior_returns(orig.name, for_update=False)
    plan = _compute_return_plan(
        orig,
        prior_returns,
        items,
        refund_payments_req=refund_payments,
        allow_different_tender=cint(allow_different_tender),
        pos_profile_doc=profile_doc,
    )
    return {
        "original_invoice": orig.name,
        "currency": plan["currency"],
        "precision": plan["precision"],
        "items": [{k: v for k, v in ln.items() if k != "orig_row"} for ln in plan["items"]],
        "subtotal": plan["subtotal"],
        "discount_amount": plan["discount_amount"],
        "tax_amount": plan["tax_amount"],
        "refund_total": plan["refund_total"],
        "max_cash_refundable": plan["max_cash_refundable"],
        "unpaid_credit_reduction": plan["unpaid_credit_reduction"],
        "default_refund_payments": plan["default_refund_payments"],
        "refund_payments": plan["refund_payments"],
        "is_room_charge": plan["is_room_charge"],
        "is_fiscalised": plan["is_fiscalised"],
    }


@_default_frappe.whitelist()
def create_pos_return(
    original_invoice: str,
    items: Any,
    reason: Any,
    note: Any = None,
    refund_payments: Any = None,
    allow_different_tender: int = 0,
    approval_token: str | None = None,
    efris_reason_code: str | None = None,
    offline_captured: int = 0,
) -> dict[str, Any]:
    """Create and submit a native ERPNext POS Return against a closed check (Matrix row 9)."""
    fr = _f()
    if cint(offline_captured) == 1:
        _refuse(CODE_OFFLINE_NOT_ALLOWED, "Returns and refunds cannot be processed offline.", fr.ValidationError)

    # Lock original check and prior returns in deterministic order to block concurrent double-return
    # and concurrent day-close consolidation races.
    orig = fr.get_doc("POS Invoice", original_invoice, for_update=True)
    _assert_same_outlet(_field(orig, "branch"))
    if cint(_field(orig, "docstatus", 0)) != 1:
        _refuse(CODE_RETURN_NOT_CLOSED, "Only closed checks can be returned.", fr.ValidationError)
    if cint(_field(orig, "is_return", 0)) == 1:
        _refuse(CODE_RETURN_OF_RETURN, "A return check cannot be returned again.", fr.ValidationError)
    if _field(orig, "custom_merged_pos_invoice"):
        _refuse(CODE_RETURN_MERGED, "Legacy linked merged checks cannot be returned individually.", fr.ValidationError)

    # Re-check mid-consolidation race AFTER acquiring FOR UPDATE lock and require an open shift today.
    _assert_not_consolidated_or_day_closed(orig)
    open_shift = _require_open_shift_for_return(orig)
    prior_returns = _load_prior_returns(orig.name, for_update=True)

    profile_name = _safe_profile_name(_field(orig, "pos_profile"))
    profile_doc = fr.get_doc("POS Profile", profile_name) if profile_name and fr.db.exists("POS Profile", profile_name) else None

    plan = _compute_return_plan(
        orig,
        prior_returns,
        items,
        refund_payments_req=refund_payments,
        allow_different_tender=cint(allow_different_tender),
        pos_profile_doc=profile_doc,
    )

    reason_info = resolve_pos_reason("return", profile_name, reason, note=note)

    session_user = getattr(getattr(fr, "session", None), "user", None) or ""
    check_actors = {
        a for a in (_field(orig, "owner"), _field(orig, "cashier"), _field(orig, "waiter"))
        if isinstance(a, str) and a.strip()
    }
    is_own_check = bool(session_user and session_user in check_actors)

    claim = {
        "original_invoice": orig.name,
        "items": sorted(
            [
                {
                    "item_row_name": ln["item_row_name"],
                    "item_code": ln["item_code"],
                    "qty": float(ln["qty"]),
                }
                for ln in plan["items"]
            ],
            key=lambda x: (x["item_row_name"], x["item_code"]),
        ),
        "refund_total": float(plan["refund_total"]),
        "currency": plan["currency"],
        "refund_payments": sorted(
            [{"mode_of_payment": p["mode_of_payment"], "amount": float(p["amount"])} for p in plan["refund_payments"]],
            key=lambda x: x["mode_of_payment"],
        ),
        "allow_different_tender": 1 if cint(allow_different_tender) == 1 else 0,
        "reason": reason_info["code"],
        "note": reason_info["note"],
    }

    # Four-eyes: never return own check alone; even an approving manager cannot be an original check actor.
    approver = require_pos_override(
        "return",
        profile_name,
        "POS Invoice",
        orig.name,
        claim,
        approval_token=approval_token,
        amount=company_approval_amount(orig, plan["refund_total"], fr),
        forbid_solo=is_own_check,
    )
    if approval_token and approver in check_actors:
        _refuse(
            CODE_RETURN_OWN_CHECK,
            "The person who served or settled this check cannot approve its return.",
            fr.PermissionError,
        )

    ret = fr.new_doc("POS Invoice")
    ret.is_return = 1
    ret.return_against = orig.name
    ret.company = _field(orig, "company")
    ret.branch = _field(orig, "branch")
    ret.pos_profile = profile_name
    ret.customer = _field(orig, "customer")
    ret.customer_name = _field(orig, "customer_name") or _field(orig, "customer")
    ret.currency = plan["currency"]
    ret.selling_price_list = _field(orig, "selling_price_list")
    _copy_currency_rate_fields(orig, ret)
    _copy_outlet_series_and_restaurant(orig, ret, pos_profile_doc=profile_doc)
    ret.posting_date = _today_date()
    ret.posting_time = _now_time()
    ret.set_posting_time = 0
    if open_shift and open_shift.get("business_date") and _has_field("POS Invoice", "custom_business_date"):
        ret.custom_business_date = open_shift["business_date"]
    ret.update_stock = cint(_field(orig, "update_stock", 0))
    ret.invoice_printed = 0
    ret.restaurant_table = None
    ret.cashier = session_user
    ret.waiter = session_user
    ret.update_billed_amount_in_sales_order = 0
    ret.update_billed_amount_in_delivery_note = 1
    if plan["is_room_charge"] and _field(orig, "room_number"):
        ret.room_number = _field(orig, "room_number")

    for ln in plan["items"]:
        orow = ln["orig_row"]
        item_payload = {
            "item_code": ln["item_code"],
            "item_name": ln["item_name"],
            "qty": -float(ln["qty"]),
            "rate": float(ln["rate"]),
            "uom": _field(orow, "uom") or "Nos",
            "warehouse": _field(orow, "warehouse") or (_field(profile_doc, "warehouse") if profile_doc else None),
            "income_account": _field(orow, "income_account"),
            "cost_center": _field(orow, "cost_center") or (_field(profile_doc, "cost_center") if profile_doc else None),
            "pos_invoice_item": ln["item_row_name"],
            "ury_held": 0,
        }
        _copy_item_tax_fields(orow, item_payload)
        _copy_item_modifier_and_bundle_fields(orow, item_payload)
        ret.append("items", item_payload)

    if plan["discount_amount"] > 0:
        ret.apply_discount_on = _field(orig, "apply_discount_on") or "Grand Total"
        ret.discount_amount = -float(plan["discount_amount"])

    for trow in plan["tax_rows"]:
        ret.append("taxes", trow)

    # Explicitly keep partial/item returns free of #145 charged-tip reversal so Tips Payable
    # rows are never resurrected on item returns.
    if _has_field("POS Invoice", "custom_charged_tip"):
        ret.custom_charged_tip = 0.0
    if _has_field("POS Invoice", "custom_tip_server"):
        ret.custom_tip_server = None

    if plan["refund_payments"]:
        for prow in plan["refund_payments"]:
            ret.append("payments", {
                "mode_of_payment": prow["mode_of_payment"],
                "amount": -float(prow["amount"]),
            })
    else:
        zero_mop = _default_zero_payment_mode(orig, profile_doc)
        if zero_mop:
            ret.append("payments", {"mode_of_payment": zero_mop, "amount": 0.0})

    efris_code = None
    if plan["is_fiscalised"] or _has_field("POS Invoice", "efris_creditnote_reasoncode"):
        efris_code = _resolve_efris_credit_reason(reason_info["code"], efris_reason_code)
        if _has_field("POS Invoice", "efris_creditnote_reasoncode"):
            ret.efris_creditnote_reasoncode = efris_code
        if _has_field("POS Invoice", "efris_creditnote_reason"):
            ret.efris_creditnote_reason = reason_info["stored"]

    if _has_field("POS Invoice", "custom_return_approver"):
        ret.custom_return_approver = approver
    if _has_field("POS Invoice", "cancel_reason"):
        ret.cancel_reason = reason_info["stored"]

    if hasattr(ret, "flags"):
        ret.flags.ury_return_discount_computed = True
    mark_verified_pos_approval(ret, "return")
    ret.insert(ignore_permissions=True)
    ret.submit()
    from ury.ury_pos.void_events import record_reversal
    already = _prior_returned_qty_by_line(orig, prior_returns)
    remaining = {row.name: flt(row.qty) - flt(already.get(row.name)) for row in orig.items}
    full_check = not prior_returns and all(
        any(line["item_row_name"] == name and line["qty"] == qty for line in plan["items"])
        for name, qty in remaining.items() if qty > 0
    )
    record_reversal(ret, "Void Closed Check" if full_check else "Return", reason_info, approver,
                    remaining=remaining, approval_token=approval_token)

    return {
        "return_invoice": ret.name,
        "original_invoice": orig.name,
        "currency": plan["currency"],
        "subtotal": plan["subtotal"],
        "discount_amount": plan["discount_amount"],
        "tax_amount": plan["tax_amount"],
        "refund_total": plan["refund_total"],
        "max_cash_refundable": plan["max_cash_refundable"],
        "unpaid_credit_reduction": plan["unpaid_credit_reduction"],
        "refund_payments": plan["refund_payments"],
        "approver": approver,
        "reason": reason_info["code"],
        "is_room_charge": plan["is_room_charge"],
        "is_fiscalised": plan["is_fiscalised"],
        "efris_creditnote_reasoncode": efris_code,
    }


@_default_frappe.whitelist()
def create_unreferenced_return(
    pos_profile: str,
    customer: str,
    items: Any,
    refund_payments: Any,
    reason: Any,
    note: Any = None,
    approval_token: str | None = None,
    offline_captured: int = 0,
) -> dict[str, Any]:
    """Create a standalone return without an original check — default DENIED unless dedicated roles configured."""
    fr = _f()
    if cint(offline_captured) == 1:
        _refuse(CODE_OFFLINE_NOT_ALLOWED, "Unreferenced returns cannot be processed offline.", fr.ValidationError)

    profile_name = _safe_profile_name(pos_profile)
    if not profile_name or not fr.db.exists("POS Profile", profile_name):
        _refuse(CODE_RETURN_INVALID_LINE, "Select a valid POS Profile.", fr.ValidationError)
    profile_doc = fr.get_doc("POS Profile", profile_name)
    _assert_same_outlet(_field(profile_doc, "branch"))

    # Dedicated privilege gate: default-empty `custom_unreferenced_return_roles` denies EVERYONE!
    allowed_roles = _unreferenced_return_roles(profile_doc)
    if not allowed_roles:
        _refuse(
            CODE_RETURN_UNREFERENCED_NOT_ALLOWED,
            "Unreferenced returns are disabled on this till. Configure dedicated approval roles on the POS Profile.",
            fr.PermissionError,
        )

    parsed_items = _parse_json_arg(items)
    if not isinstance(parsed_items, list) or not parsed_items:
        _refuse(CODE_RETURN_INVALID_LINE, "Add at least one item to return.", fr.ValidationError)

    currency = _field(profile_doc, "currency") or company_currency_for(_field(profile_doc, "company"), fr) or "UGX"
    precision = _currency_precision(currency)
    price_list = _field(profile_doc, "selling_price_list") or "Standard Selling"

    normalized_items = []
    total_refund = Decimal("0")
    for entry in parsed_items:
        code = entry.get("item_code") if isinstance(entry, dict) else None
        qty_d = _dec(entry.get("qty", 0) if isinstance(entry, dict) else 0)
        if not isinstance(code, str) or not code.strip() or qty_d <= 0:
            _refuse(CODE_RETURN_INVALID_LINE, "Each unreferenced return line needs a valid item and positive quantity.", fr.ValidationError)
        code = code.strip()
        item_info = fr.db.get_value("Item", code, ["item_name", "stock_uom"], as_dict=True)
        if not item_info:
            _refuse(CODE_RETURN_INVALID_LINE, f"Item '{code}' was not found.", fr.ValidationError)
        rate_val = fr.db.get_value("Item Price", {"item_code": code, "price_list": price_list}, "price_list_rate")
        rate_d = _q(_dec(rate_val if rate_val is not None else entry.get("rate", 0)), precision)
        if rate_d <= 0:
            _refuse(CODE_RETURN_INVALID_LINE, f"Item '{code}' has no valid selling price.", fr.ValidationError)
        total_refund += _q(qty_d * rate_d, precision)
        normalized_items.append({
            "item_code": code,
            "item_name": _field(item_info, "item_name") or code,
            "uom": _field(item_info, "stock_uom") or "Nos",
            "qty": float(qty_d),
            "rate": float(rate_d),
        })

    parsed_pay = _parse_json_arg(refund_payments)
    if not isinstance(parsed_pay, list) or not parsed_pay:
        _refuse(CODE_RETURN_TENDER_MISMATCH, "Select a refund payment method.", fr.ValidationError)
    profile_modes = {_field(p, "mode_of_payment") for p in (_field(profile_doc, "payments") or []) if _field(p, "mode_of_payment")}
    normalized_pay = []
    pay_sum = Decimal("0")
    for p in parsed_pay:
        mop = p.get("mode_of_payment") if isinstance(p, dict) else None
        amt = _q(_dec(p.get("amount", 0) if isinstance(p, dict) else 0), precision)
        if not isinstance(mop, str) or not mop.strip() or amt <= 0:
            _refuse(CODE_RETURN_TENDER_MISMATCH, "Each refund tender must have a valid payment method and positive amount.", fr.ValidationError)
        mop = mop.strip()
        if profile_modes and mop not in profile_modes:
            _refuse(CODE_RETURN_DIFFERENT_TENDER, f"Payment method '{mop}' is not enabled on this till.", fr.ValidationError)
        pay_sum += amt
        normalized_pay.append({"mode_of_payment": mop, "amount": float(amt)})
    if abs(pay_sum - total_refund) > Decimal("1e-9"):
        _refuse(CODE_RETURN_TENDER_MISMATCH, "Refund tenders must equal the unreferenced return total.", fr.ValidationError)

    reason_info = resolve_pos_reason("return", profile_name, reason, note=note)
    claim = {
        "unreferenced": 1,
        "pos_profile": profile_name,
        "customer": customer,
        "items": sorted(
            [{"item_code": i["item_code"], "qty": i["qty"], "rate": i["rate"]} for i in normalized_items],
            key=lambda x: x["item_code"],
        ),
        "refund_total": float(total_refund),
        "currency": currency,
        "refund_payments": sorted(normalized_pay, key=lambda x: x["mode_of_payment"]),
        "reason": reason_info["code"],
        "note": reason_info["note"],
    }

    # Unreferenced returns ALWAYS require a distinct manager PIN (`forbid_solo=True`), AND the
    # approving manager MUST hold one of the profile's configured `custom_unreferenced_return_roles`!
    posting_date = _today_date()
    approval_currency = profile_approval_currency(profile_doc, fr, posting_date=posting_date, rate_type="for_selling")
    approver = require_pos_override(
        "return",
        profile_name,
        "POS Profile",
        profile_name,
        claim,
        approval_token=approval_token,
        amount=company_approval_amount(profile_doc, total_refund, fr, currency_and_rate=approval_currency),
        forbid_solo=True,
    )
    approver_roles = _user_roles(approver)
    if not (approver_roles & allowed_roles):
        _refuse(
            CODE_RETURN_UNREFERENCED_NOT_ALLOWED,
            "Approving manager does not hold the dedicated privilege for unreferenced returns.",
            fr.PermissionError,
        )

    session_user = getattr(getattr(fr, "session", None), "user", None) or ""
    ret = fr.new_doc("POS Invoice")
    ret.is_return = 1
    ret.return_against = None
    ret.company = _field(profile_doc, "company")
    ret.branch = _field(profile_doc, "branch")
    ret.pos_profile = profile_name
    ret.customer = customer
    ret.currency = currency
    ret.selling_price_list = price_list
    ret.posting_date = posting_date
    ret.conversion_rate = float(approval_currency[1])
    ret.posting_time = _now_time()
    ret.set_posting_time = 0
    ret.update_stock = cint(_field(profile_doc, "update_stock", 0))
    ret.invoice_printed = 0
    ret.restaurant_table = None
    ret.cashier = session_user
    ret.waiter = session_user
    for i in normalized_items:
        ret.append("items", {
            "item_code": i["item_code"],
            "item_name": i["item_name"],
            "qty": -float(i["qty"]),
            "rate": float(i["rate"]),
            "uom": i["uom"],
            "warehouse": _field(profile_doc, "warehouse"),
            "cost_center": _field(profile_doc, "cost_center"),
            "ury_held": 0,
        })
    for prow in normalized_pay:
        ret.append("payments", {
            "mode_of_payment": prow["mode_of_payment"],
            "amount": -float(prow["amount"]),
        })
    if _has_field("POS Invoice", "custom_return_approver"):
        ret.custom_return_approver = approver
    if _has_field("POS Invoice", "cancel_reason"):
        ret.cancel_reason = reason_info["stored"]

    mark_verified_pos_approval(ret, "return")
    ret.insert(ignore_permissions=True)
    ret.submit()
    from ury.ury_pos.void_events import record_reversal
    record_reversal(ret, "Return", reason_info, approver, approval_token=approval_token)

    return {
        "return_invoice": ret.name,
        "unreferenced": True,
        "currency": currency,
        "refund_total": float(total_refund),
        "refund_payments": normalized_pay,
        "approver": approver,
        "reason": reason_info["code"],
    }


def validate_pos_return_doc(doc, *, on_submit_check: bool = False) -> None:
    """Mutation-level POS Invoice validation hook for `is_return=1` (blocks REST/Desk bypass)."""
    fr = _f()
    if getattr(fr.flags, "in_patch", False) or getattr(fr.flags, "in_migrate", False):
        return

    # Always keep return checks detached from tables and unprinted on creation.
    if doc.is_new():
        doc.restaurant_table = None
        doc.invoice_printed = 0

    ov = _override_module()
    local_proof = getattr(getattr(doc, "flags", None), "_pos_verified_return_proof", None)
    ov_verified = False
    if ov is not None and callable(getattr(ov, "has_verified_approval", None)):
        try:
            ov_verified = bool(ov.has_verified_approval(doc, "return"))
        except AttributeError:
            ov_verified = False
    has_verified = bool(
        (isinstance(local_proof, _VerifiedNewReturnProof) and local_proof.doc is doc and local_proof.privilege == "return")
        or ov_verified
    )
    actor = getattr(getattr(fr, "session", None), "user", None) or ""

    return_against = _field(doc, "return_against")
    if return_against:
        orig = fr.get_doc("POS Invoice", return_against)
        if _field(orig, "custom_merged_pos_invoice"):
            _refuse(CODE_RETURN_MERGED, "Legacy linked merged checks cannot be returned individually.", fr.ValidationError)
        _assert_not_consolidated_or_day_closed(orig)
        open_shift = _require_open_shift_for_return(orig)
        if (
            doc.is_new()
            and open_shift
            and open_shift.get("business_date")
            and _has_field("POS Invoice", "custom_business_date")
            and not _field(doc, "custom_business_date")
        ):
            doc.custom_business_date = open_shift["business_date"]
        if _is_room_charge_invoice(orig):
            for prow in _field(doc, "payments") or []:
                if abs(flt(_field(prow, "amount", 0))) > 0 and not _is_room_charge_mode(_field(prow, "mode_of_payment")):
                    _refuse(
                        CODE_RETURN_ROOM_CHARGE,
                        "A room charge check can only be refunded back to the room folio, not cash or card.",
                        fr.ValidationError,
                    )
        prior_returns = [
            r for r in _load_prior_returns(orig.name, for_update=False)
            if _field(r, "name") != _field(doc, "name")
        ]
        prior_qty = _prior_returned_qty_by_line(orig, prior_returns)
        orig_items = list(_field(orig, "items") or [])
        orig_by_name = {_field(r, "name"): r for r in orig_items if _field(r, "name")}
        req_by_name: dict[str, Decimal] = {}
        req_unlinked_by_code: dict[str, Decimal] = {}
        for row in _field(doc, "items") or []:
            qty_abs = abs(_dec(_field(row, "qty", 0)))
            if qty_abs <= 0:
                continue
            ref = _field(row, "pos_invoice_item")
            if ref and ref in orig_by_name:
                req_by_name[ref] = req_by_name.get(ref, Decimal("0")) + qty_abs
            else:
                code = _field(row, "item_code")
                if code:
                    req_unlinked_by_code[code] = req_unlinked_by_code.get(code, Decimal("0")) + qty_abs
        for ref, req_qty in req_by_name.items():
            sold = _dec(_field(orig_by_name[ref], "qty", 0))
            rem = sold - prior_qty.get(ref, Decimal("0"))
            if req_qty > rem + Decimal("1e-9"):
                _refuse(
                    CODE_RETURN_OVER_QTY,
                    f"Return quantity ({req_qty}) exceeds remaining returnable quantity ({rem}).",
                    fr.ValidationError,
                )
        if req_unlinked_by_code:
            rem_by_code: dict[str, Decimal] = {}
            for r in orig_items:
                code = _field(r, "item_code")
                rname = _field(r, "name")
                rem_row = _dec(_field(r, "qty", 0)) - prior_qty.get(rname, Decimal("0")) - req_by_name.get(rname, Decimal("0"))
                rem_by_code[code] = rem_by_code.get(code, Decimal("0")) + max(Decimal("0"), rem_row)
            for code, req_qty in req_unlinked_by_code.items():
                rem_code = rem_by_code.get(code, Decimal("0"))
                if req_qty > rem_code + Decimal("1e-9"):
                    _refuse(
                        CODE_RETURN_OVER_QTY,
                        f"Return quantity ({req_qty}) for {code} exceeds remaining returnable quantity ({rem_code}).",
                        fr.ValidationError,
                    )

        # Prevent direct REST/Desk partial parent returns from orphaning linked priced child modifiers.
        for ref, req_parent in req_by_name.items():
            parent_row = orig_by_name.get(ref)
            if not parent_row or req_parent <= 0:
                continue
            linked_children = _linked_child_rows_for_parent(orig_items, parent_row)
            if not linked_children:
                continue
            parent_sold = _dec(_field(parent_row, "qty", 0))
            parent_rem = max(Decimal("0"), parent_sold - prior_qty.get(ref, Decimal("0")))
            for child in linked_children:
                child_name = _field(child, "name")
                if not child_name:
                    continue
                child_sold = _dec(_field(child, "qty", 0))
                child_rem = max(Decimal("0"), child_sold - prior_qty.get(child_name, Decimal("0")))
                min_child = _required_child_return_qty(parent_sold, parent_rem, req_parent, child_sold, child_rem)
                if min_child <= 0:
                    continue
                actual_child = req_by_name.get(child_name, Decimal("0"))
                if actual_child + Decimal("1e-9") < min_child:
                    _refuse(
                        CODE_MODIFIER_ORPHAN,
                        (
                            f"Returning {_field(parent_row, 'item_name') or _field(parent_row, 'item_code')} "
                            f"requires also returning {min_child} of its linked modifier "
                            f"{_field(child, 'item_name') or _field(child, 'item_code')}."
                        ),
                        fr.ValidationError,
                    )

        if not has_verified and actor != "Administrator":
            _assert_same_outlet(_field(orig, "branch"))
            orig_profile = _safe_profile_name(_field(orig, "pos_profile"))
            doc_profile = _safe_profile_name(_field(doc, "pos_profile"))
            if orig_profile and doc_profile and doc_profile != orig_profile:
                _refuse(
                    CODE_OUTLET_MISMATCH,
                    "Return check must stay on the original check's till profile.",
                    fr.PermissionError,
                )
            profile_name = orig_profile or doc_profile

            check_actors = {
                a for a in (_field(orig, "owner"), _field(orig, "cashier"), _field(orig, "waiter"))
                if isinstance(a, str) and a.strip()
            }
            if actor in check_actors:
                _refuse(CODE_AUTH_REQUIRED, "You cannot approve a return on your own check.", fr.PermissionError)

            return_amount = abs(flt(_field(doc, "rounded_total") or _field(doc, "grand_total") or 0))
            if return_amount <= 0:
                return_amount = sum(
                    abs(flt(_field(r, "qty", 0))) * flt(_field(r, "rate", 0))
                    for r in (_field(doc, "items") or [])
                )
            approval_amount = company_approval_amount(orig, return_amount, fr)
            if not can_perform_pos_privilege(actor, profile_name, "return", amount=approval_amount):
                _refuse(
                    CODE_AUTH_REQUIRED,
                    "Returning or refunding a closed check requires manager approval.",
                    fr.PermissionError,
                )

            raw_reason = (
                _field(doc, "custom_return_reason")
                or _field(doc, "cancel_reason")
                or _field(doc, "efris_creditnote_reason")
                or ""
            )
            reason_info = resolve_pos_reason("return", profile_name, raw_reason)
            if _has_field("POS Invoice", "custom_return_approver"):
                doc.custom_return_approver = actor
            if _has_field("POS Invoice", "cancel_reason") and reason_info.get("stored") and not _field(doc, "cancel_reason"):
                doc.cancel_reason = reason_info["stored"]
            if on_submit_check:
                company = _field(orig, "company") or _field(doc, "company")
                write_authorisation_log(
                    requester=actor,
                    approver=actor,
                    privilege="return",
                    pos_profile=profile_name,
                    company=company,
                    reference_doctype="POS Invoice",
                    reference_name=orig.name,
                    claim={
                        "original_invoice": orig.name,
                        "return_invoice": _field(doc, "name") or "",
                        "refund_total": float(return_amount),
                        "reason": reason_info.get("code") or "",
                        "direct_submit": 1,
                    },
                    reason=reason_info.get("code") or "",
                    outcome="Consumed",
                )
    else:
        # Unreferenced return: ALWAYS blocked unless profile grants dedicated roles AND verified approval!
        raw_actor = getattr(getattr(fr, "session", None), "user", None)
        if not isinstance(raw_actor, str) and not _field(doc, "company"):
            return
        profile_name = _safe_profile_name(_field(doc, "pos_profile"))
        raw_roles = (
            fr.db.get_value("POS Profile", profile_name, "custom_unreferenced_return_roles")
            if profile_name
            else ""
        )
        allowed_roles = (
            {part.strip() for part in raw_roles.replace(",", "\n").splitlines() if part.strip()}
            if isinstance(raw_roles, str) and raw_roles.strip()
            else set()
        )
        if not allowed_roles or (not has_verified and actor != "Administrator"):
            _refuse(
                CODE_RETURN_UNREFERENCED_NOT_ALLOWED,
                "Unreferenced returns require dedicated POS Profile roles and manager PIN approval.",
                fr.PermissionError,
            )


# ---------------------------------------------------------------------------
# Slice 3: Reopen / Adjust Closed Check (Matrix row 10, Simphony Opt 67/68, SAP FP17)
# ---------------------------------------------------------------------------


def _to_datetime(value: Any, *, time_part: Any = None) -> _dt.datetime:
    if isinstance(value, _dt.datetime) and time_part is None:
        return value
    if time_part is not None:
        if isinstance(time_part, _dt.timedelta):
            day = value if isinstance(value, _dt.date) and not isinstance(value, _dt.datetime) else _dt.date.fromisoformat(str(value)[:10])
            return _dt.datetime.combine(day, _dt.time.min) + time_part
        combined = f"{str(value)[:10]} {time_part or '00:00:00'}"
    else:
        combined = value
    utils = sys.modules.get("frappe.utils")
    fn = getattr(utils, "get_datetime", None) if utils else None
    if callable(fn):
        res = fn(combined)
        if isinstance(res, _dt.datetime):
            return res
    if isinstance(combined, _dt.datetime):
        return combined
    if isinstance(combined, _dt.date):
        return _dt.datetime(combined.year, combined.month, combined.day)
    text = str(combined).strip()
    if " " in text:
        d_part, t_part = text.split(" ", 1)
        h_part = t_part.split(":", 1)[0]
        if len(h_part) == 1:
            t_part = f"0{t_part}"
        text = f"{d_part} {t_part}"
    return _dt.datetime.fromisoformat(text)


def _shift_context(profile_name: str) -> dict[str, Any]:
    """Test seam. Returns {"cutoff", "property", "hotel_date", "shift_mode", "max_shift_hours"}."""
    from ury.ury_pos.business_date import (
        hotel_business_date,
        profile_day_cutoff,
        profile_property,
        profile_shift_policy,
    )

    policy = profile_shift_policy(profile_name)
    prop = profile_property(profile_name)
    hotel_date = None if policy.get("business_date_source") == "POS Cutoff" else hotel_business_date(prop)
    return {
        "cutoff": profile_day_cutoff(profile_name),
        "property": prop,
        "hotel_date": hotel_date,
        "shift_mode": policy["shift_mode"],
        "max_shift_hours": policy["max_shift_hours"],
    }


def _assert_check_in_open_business_day(orig, *, codes=REOPEN_CODES) -> dict[str, Any]:
    """R1. Returns {"opening", "day", "window"}. Raises with codes.shift_closed / codes.previous_day."""
    from ury.ury_pos.business_date import (
        DEFAULT_MAX_SHIFT_HOURS,
        DEFAULT_SHIFT_MODE,
        check_business_date,
        done_audit,
        opening_business_date,
        shift_window,
    )

    fr = _f()
    orig_name = _field(orig, "name")
    # (a) Closing-entry membership
    if isinstance(orig_name, str) and orig_name and fr.db.table_exists("POS Invoice Reference") is True:
        close_rows = fr.db.sql(
            """
            SELECT pce.name
            FROM `tabPOS Closing Entry` pce
            INNER JOIN `tabPOS Invoice Reference` pir
                ON pir.parent = pce.name AND pir.parenttype = 'POS Closing Entry'
            WHERE pce.docstatus = 1 AND pir.pos_invoice = %s
            LIMIT 1
            """,
            (orig_name,),
        )
        if close_rows:
            _refuse(
                codes.shift_closed,
                "The shift for this check has already closed.",
                fr.ValidationError,
            )

    # (b) Owning shift
    profile_name = _safe_profile_name(_field(orig, "pos_profile"))
    if not profile_name:
        _refuse(
            codes.shift_closed,
            "An open shift on this till is required to reopen or adjust a closed check.",
            fr.ValidationError,
        )
    opening_fields = ["name", "period_start_date", "posting_date"]
    if _has_field("POS Opening Entry", "custom_business_date"):
        opening_fields.append("custom_business_date")
    openings = (
        fr.get_all(
            "POS Opening Entry",
            filters={"pos_profile": profile_name, "docstatus": 1, "status": "Open"},
            fields=opening_fields,
            order_by="period_start_date desc",
        )
        if fr.db.table_exists("POS Opening Entry") is True
        else []
    )
    if not openings:
        _refuse(
            codes.shift_closed,
            "An open shift on this till is required to reopen or adjust a closed check.",
            fr.ValidationError,
        )

    posted = _to_datetime(_field(orig, "posting_date"), time_part=_field(orig, "posting_time") or "00:00:00")
    ordered_openings = sorted(
        openings,
        key=lambda o: _to_datetime(_field(o, "period_start_date") or _field(o, "posting_date")),
        reverse=True,
    )
    owning = next(
        (o for o in ordered_openings if _to_datetime(_field(o, "period_start_date") or _field(o, "posting_date")) <= posted),
        None,
    )
    if owning is None:
        _refuse(
            codes.shift_closed,
            "Check {0} was settled in an earlier shift. Only checks from the open shift {1} can be changed here.",
            fr.ValidationError,
            orig_name,
            _field(ordered_openings[0], "name"),
        )

    ctx = _shift_context(profile_name)
    if ctx["cutoff"] is None and not ctx["hotel_date"]:
        # (c-legacy) Unconfigured site: keep today's calendar rule unchanged (behaviour case J).
        if str(_field(orig, "posting_date") or "")[:10] != _today_date():
            _refuse(
                codes.previous_day,
                "Only checks from the current business day can be reopened or adjusted.",
                fr.ValidationError,
            )
        return {"opening": owning, "day": _today_date(), "window": None}

    day = opening_business_date(owning, ctx["cutoff"])
    stamped = check_business_date(orig, cutoff=None if ctx["hotel_date"] else ctx["cutoff"])
    if stamped and stamped != day:
        # (d) Check stamped on a different business date (e.g., mis-stamped or shift rolled)
        _refuse(
            codes.previous_day,
            "Check {0} belongs to business date {1}. The open shift {2} is on business date {3}.",
            fr.ValidationError,
            orig_name,
            stamped,
            _field(owning, "name"),
            day,
        )

    audit = done_audit(ctx["property"], day) if ctx["hotel_date"] else None
    owning_start = _to_datetime(_field(owning, "period_start_date") or _field(owning, "posting_date"))
    window = shift_window(
        owning_start,
        _field(owning, "custom_business_date"),
        ctx["cutoff"],
        ctx["hotel_date"],
        audit_done=bool(audit),
        max_shift_hours=ctx.get("max_shift_hours", DEFAULT_MAX_SHIFT_HOURS),
        shift_mode=ctx.get("shift_mode", DEFAULT_SHIFT_MODE),
    )
    if window["closed"]:
        # (e) Night audit closed the business date
        _refuse(
            codes.previous_day,
            "Business date {0} is closed. Correct this check with a return on the current business date.",
            fr.ValidationError,
            window["day"],
        )
    if window["deadline"] and _now_dt() >= window["deadline"]:
        # (f) 24 h cap or business-day end passed
        deadline = window["deadline"]
        deadline_label = (
            deadline.strftime("%Y-%m-%d %H:%M:%S")
            if hasattr(deadline, "strftime")
            else str(deadline).split(".", 1)[0]
        )
        _refuse(
            codes.shift_closed,
            "Open shift {0} has passed its posting window ({1}). Close the shift and open a new one.",
            fr.ValidationError,
            _field(owning, "name"),
            deadline_label,
        )
    return {"opening": owning, "day": day, "window": window}


def _assert_shift_still_open(orig) -> None:
    _assert_check_in_open_business_day(orig)


def _is_consolidated(doc) -> bool:
    """True when `doc` is already consolidated via header fields or a submitted POS Invoice Merge Log."""
    if _field(doc, "consolidated_invoice") or str(_field(doc, "status") or "") == "Consolidated":
        return True
    fr = _f()
    name = _field(doc, "name")
    if isinstance(name, str) and name and fr.db.table_exists("POS Invoice Reference") is True:
        merge_rows = fr.db.sql(
            """
            SELECT piml.name
            FROM `tabPOS Invoice Merge Log` piml
            INNER JOIN `tabPOS Invoice Reference` pir
                ON pir.parent = piml.name AND pir.parenttype = 'POS Invoice Merge Log'
            WHERE piml.docstatus = 1 AND pir.pos_invoice = %s
            LIMIT 1
            """,
            (name,),
        )
        if merge_rows:
            return True
    return False


def _validate_reopen_or_adjust_context(orig, *, credit_and_rebill: int = 0) -> dict[str, Any]:
    """Enforce shared same-day / open-shift / unconsolidated / unreturned / fiscal limits and return shift context."""
    fr = _f()
    _assert_same_outlet(_field(orig, "branch"))
    if cint(_field(orig, "docstatus", 0)) != 1:
        _refuse(CODE_REOPEN_NOT_CLOSED, "Only closed checks can be reopened or adjusted.", fr.ValidationError)
    if cint(_field(orig, "is_return", 0)) == 1:
        _refuse(CODE_REOPEN_OF_RETURN, "A return check cannot be reopened or adjusted.", fr.ValidationError)
    if _field(orig, "custom_merged_pos_invoice"):
        _refuse(CODE_RETURN_MERGED, "Legacy linked merged checks cannot be reopened individually.", fr.ValidationError)

    # Consolidation check
    if _is_consolidated(orig):
        _refuse(
            CODE_REOPEN_CONSOLIDATED,
            "This check is already consolidated and cannot be reopened or adjusted.",
            fr.ValidationError,
        )

    # Open shift and current business day (R1)
    shift_binding = _assert_check_in_open_business_day(orig)

    # Not already returned
    prior_returns = _load_prior_returns(orig.name, for_update=True)
    if prior_returns:
        _refuse(
            CODE_REOPEN_ALREADY_RETURNED,
            "This check already has a return and cannot be reopened or adjusted.",
            fr.ValidationError,
        )

    # Fiscalised check requires explicit credit-and-rebill confirmation
    is_fiscal = is_fiscalised_invoice(orig)
    if is_fiscal and cint(credit_and_rebill) != 1:
        _refuse(
            CODE_REOPEN_FISCALISED,
            "This check was fiscalised. Confirm credit and rebill to issue an EFRIS credit note and replacement check.",
            fr.ValidationError,
        )
    return {
        "is_fiscal": is_fiscal,
        "business_date": shift_binding.get("day"),
        "opening": shift_binding.get("opening"),
        "window": shift_binding.get("window"),
    }


def _validate_reopen_or_adjust_base(orig, *, credit_and_rebill: int = 0) -> bool:
    """Enforce shared same-day / open-shift / unconsolidated / unreturned / fiscal limits."""
    return bool(_validate_reopen_or_adjust_context(orig, credit_and_rebill=credit_and_rebill)["is_fiscal"])


def _build_full_reversal_return(
    orig,
    reason_info: dict[str, Any],
    approver: str,
    is_fiscal: bool,
    *,
    pos_profile_doc=None,
    privilege="reopen_check",
    approval_token=None,
    business_date: str | None = None,
):
    """Create and submit a full reversal POS Return against `orig` (preserving inclusive VAT & reversing charged tips)."""
    fr = _f()
    currency = _field(orig, "currency") or "UGX"
    precision = _currency_precision(currency, doc=orig)
    session_user = getattr(getattr(fr, "session", None), "user", None) or ""
    orig_net_payments = _net_original_payments(orig, precision)
    tips_account = _tips_payable_account(orig, pos_profile_doc)
    orig_tip = _get_charged_tip(orig, pos_profile_doc, precision)

    rev = fr.new_doc("POS Invoice")
    rev.is_return = 1
    rev.return_against = orig.name
    rev.company = _field(orig, "company")
    rev.branch = _field(orig, "branch")
    rev.pos_profile = _field(orig, "pos_profile")
    rev.customer = _field(orig, "customer")
    rev.customer_name = _field(orig, "customer_name") or _field(orig, "customer")
    rev.currency = currency
    rev.selling_price_list = _field(orig, "selling_price_list")
    _copy_currency_rate_fields(orig, rev)
    _copy_outlet_series_and_restaurant(orig, rev, pos_profile_doc=pos_profile_doc)
    rev.posting_date = _today_date()
    rev.posting_time = _now_time()
    rev.set_posting_time = 0
    if business_date and _has_field("POS Invoice", "custom_business_date"):
        rev.custom_business_date = business_date
    rev.update_stock = cint(_field(orig, "update_stock", 0))
    rev.invoice_printed = 0
    rev.restaurant_table = None
    rev.cashier = session_user
    rev.waiter = session_user
    if _field(orig, "room_number"):
        rev.room_number = _field(orig, "room_number")

    for row in _field(orig, "items") or []:
        qty = flt(_field(row, "qty", 0))
        if qty <= 0:
            continue
        item_payload = {
            "item_code": _field(row, "item_code"),
            "item_name": _field(row, "item_name") or _field(row, "item_code"),
            "qty": -qty,
            "rate": flt(_field(row, "rate", 0)),
            "uom": _field(row, "uom") or "Nos",
            "warehouse": _field(row, "warehouse"),
            "income_account": _field(row, "income_account"),
            "cost_center": _field(row, "cost_center"),
            "pos_invoice_item": _field(row, "name"),
            "ury_held": 0,
        }
        _copy_item_tax_fields(row, item_payload)
        _copy_item_modifier_and_bundle_fields(row, item_payload)
        rev.append("items", item_payload)

    disc = abs(flt(_field(orig, "discount_amount", 0)))
    if disc > 0:
        rev.apply_discount_on = _field(orig, "apply_discount_on") or "Grand Total"
        rev.discount_amount = -disc

    reversal_tax_rows: list[tuple[int, Any, Decimal]] = []
    for pos, t in enumerate(_field(orig, "taxes") or [], start=1):
        if _is_tip_tax_row(t, tips_account):
            continue
        orig_idx = cint(_field(t, "idx", 0)) or pos
        reversal_tax_rows.append((orig_idx, t, -abs(_dec(_field(t, "tax_amount", 0)))))
    for cloned_tax in _clone_collapsed_tax_rows(orig, reversal_tax_rows):
        rev.append("taxes", cloned_tax)

    if orig_tip > 0:
        if _has_field("POS Invoice", "custom_charged_tip"):
            rev.custom_charged_tip = -float(orig_tip)
        if _has_field("POS Invoice", "custom_tip_server"):
            rev.custom_tip_server = _field(orig, "custom_tip_server") or _field(orig, "waiter") or session_user
        if tips_account:
            rev.append("taxes", {
                "charge_type": "Actual",
                "account_head": tips_account,
                "description": _tr("Charged Tip"),
                "tax_amount": -float(orig_tip),
                "cost_center": (_field(pos_profile_doc, "cost_center") if pos_profile_doc else None) or _field(orig, "cost_center"),
                "included_in_print_rate": 0,
            })
    else:
        if _has_field("POS Invoice", "custom_charged_tip"):
            rev.custom_charged_tip = 0.0
        if _has_field("POS Invoice", "custom_tip_server"):
            rev.custom_tip_server = None

    if orig_net_payments:
        for p in orig_net_payments:
            rev.append("payments", {
                "mode_of_payment": p["mode_of_payment"],
                "amount": -float(p["amount"]),
            })
    else:
        # Unpaid (On Account) original check: keep one zero-amount payment row so ERPNext v16
        # `validate_mode_of_payment()` passes without creating spurious negative cash outflow.
        zero_mop = _default_zero_payment_mode(orig, pos_profile_doc)
        if zero_mop:
            rev.append("payments", {"mode_of_payment": zero_mop, "amount": 0.0})

    if is_fiscal or _has_field("POS Invoice", "efris_creditnote_reasoncode"):
        efris_code = _resolve_efris_credit_reason(reason_info["code"])
        if _has_field("POS Invoice", "efris_creditnote_reasoncode"):
            rev.efris_creditnote_reasoncode = efris_code
        if _has_field("POS Invoice", "efris_creditnote_reason"):
            rev.efris_creditnote_reason = reason_info["stored"]

    if _has_field("POS Invoice", "custom_return_approver"):
        rev.custom_return_approver = approver
    if _has_field("POS Invoice", "cancel_reason"):
        rev.cancel_reason = reason_info["stored"]

    if hasattr(rev, "flags"):
        rev.flags.ury_return_discount_computed = True
    mark_verified_pos_approval(rev, "return")
    rev.insert(ignore_permissions=True)
    rev.submit()
    from ury.ury_pos.void_events import record_reversal
    record_reversal(rev, "Reopen Adjust", reason_info, approver, privilege, approval_token=approval_token)
    return rev


def _clone_check_lines_and_taxes(src, dst, *, pos_profile_doc=None) -> dict[tuple[str, Any], float]:
    tips_account = _tips_payable_account(src, pos_profile_doc)
    currency = _field(src, "currency") or _field(dst, "currency") or "UGX"
    precision = _currency_precision(currency, doc=src)
    verified_priv_child_rates: dict[tuple[str, Any], float] = {}
    has_line_discount = False
    for row in _field(src, "items") or []:
        qty = flt(_field(row, "qty", 0))
        if qty <= 0:
            continue
        rate = flt(_field(row, "rate", 0))
        plr = flt(_field(row, "price_list_rate", 0)) or rate
        disc_pct = flt(_field(row, "discount_percentage", 0))
        disc_amt = flt(_field(row, "discount_amount", 0))
        margin_type = _field(row, "margin_type")
        margin_val = flt(_field(row, "margin_rate_or_amount", 0))
        if disc_pct > 0 or disc_amt > 0 or (plr > 0 and plr > rate + 1e-6):
            has_line_discount = True
        item_payload = {
            "item_code": _field(row, "item_code"),
            "item_name": _field(row, "item_name") or _field(row, "item_code"),
            "qty": qty,
            "price_list_rate": plr,
            "discount_percentage": disc_pct,
            "discount_amount": disc_amt,
            "rate": rate,
            "uom": _field(row, "uom") or "Nos",
            "warehouse": _field(row, "warehouse"),
            "income_account": _field(row, "income_account"),
            "cost_center": _field(row, "cost_center"),
            "ury_held": 0,
        }
        if margin_type:
            item_payload["margin_type"] = margin_type
            item_payload["margin_rate_or_amount"] = margin_val
        _copy_item_tax_fields(row, item_payload)
        _copy_item_modifier_and_bundle_fields(row, item_payload)
        _copy_item_privileged_pricing_fields(row, item_payload)
        appended = dst.append("items", item_payload)
        if appended is None and _field(dst, "items"):
            appended = _field(dst, "items")[-1]
        if (
            appended is not None
            and cint(_field(row, "custom_is_modifier", 0)) == 1
            and (
                cint(_field(row, "custom_price_overridden", 0)) == 1
                or cint(_field(row, "custom_is_complimentary", 0)) == 1
            )
        ):
            verified_rate = flt(rate, precision)
            verified_priv_child_rates[("row_id", id(appended))] = verified_rate
            rkey = _field(row, "reservation_line_key")
            if rkey:
                verified_priv_child_rates[("rkey", str(rkey))] = verified_rate

    for priv_hdr in _PRIVILEGED_PRICING_HEADER_FIELDS:
        val = _field(src, priv_hdr, None)
        if val not in (None, "", 0, 0.0) and _has_field("POS Invoice", priv_hdr):
            setattr(dst, priv_hdr, val)

    disc = abs(flt(_field(src, "discount_amount", 0)))
    add_disc_pct = flt(_field(src, "additional_discount_percentage", 0))
    has_header_discount = disc > 0 or add_disc_pct > 0
    if has_header_discount:
        dst.apply_discount_on = _field(src, "apply_discount_on") or "Grand Total"
        if add_disc_pct > 0:
            dst.additional_discount_percentage = add_disc_pct
        if disc > 0:
            dst.discount_amount = disc
        coupon = _field(src, "coupon_code")
        if coupon and (_has_field("POS Invoice", "coupon_code") or hasattr(dst, "coupon_code")):
            dst.coupon_code = coupon

    src_receipt = read_commercial_receipt(src)
    if (
        has_header_discount
        or has_line_discount
        or _field(src, "ury_discount_meta", None) is not None
        or _field(src_receipt, "custom_discount_approver", None) is not None
    ):
        write_discount_commercial_fields(
            dst,
            {
                disc_field: _field(src_receipt, disc_field, None)
                for disc_field in DISCOUNT_COMMERCIAL_FIELDS
                if _field(src_receipt, disc_field, None) is not None
            },
        )
        meta_val = _field(src, "ury_discount_meta", None)
        if meta_val is not None and _has_field("POS Invoice", "ury_discount_meta"):
            dst.ury_discount_meta = meta_val

    cloned_src_taxes: list[tuple[int, Any, Decimal]] = []
    for pos, t in enumerate(_field(src, "taxes") or [], start=1):
        if _is_tip_tax_row(t, tips_account):
            continue
        orig_idx = cint(_field(t, "idx", 0)) or pos
        cloned_src_taxes.append((orig_idx, t, _dec(_field(t, "tax_amount", 0))))
    for cloned_tax in _clone_collapsed_tax_rows(src, cloned_src_taxes):
        dst.append("taxes", cloned_tax)

    return verified_priv_child_rates


def _record_before_after_audit(orig, replacement, action: str, before: dict[str, Any], after: dict[str, Any], approver: str, reason_info: dict[str, Any]) -> None:
    summary = (
        f"{action} | Original: {orig.name} -> Replacement: {replacement.name} "
        f"| Reason: {reason_info['stored']} | Approved by: {approver} "
        f"| Before: {json.dumps(before, sort_keys=True, default=str)} "
        f"| After: {json.dumps(after, sort_keys=True, default=str)}"
    )
    for target in (orig, replacement):
        add_comment = getattr(target, "add_comment", None)
        if callable(add_comment):
            add_comment("Info", summary)


def _replacement_table(orig, *, room_charge: bool, room: str | None):
    """T9: drop a room-service table when leaving Room Charge or moving to a different room; keep dining tables."""
    table = _field(orig, "restaurant_table")
    if not table or not _has_field("URY Table", "custom_kamra_room"):
        return table
    fr = _f()
    table_room = fr.db.get_value("URY Table", table, "custom_kamra_room")
    if not table_room:
        return table
    table_room_no = fr.db.get_value("Room", table_room, "room_number") or table_room
    return table if room_charge and room and str(room).strip() == str(table_room_no).strip() else None


def _has_folio_write_permission(fr, doc=None) -> bool:
    if doc is not None:
        try:
            return bool(fr.has_permission("Folio", "write", doc=doc))
        except TypeError:
            return bool(fr.has_permission("Folio", "write"))
    return bool(fr.has_permission("Folio", "write"))


def _preflight_room_charge(
    orig,
    rep,
    profile,
    *,
    room_number: str | None,
    room_charge_stay: str | None,
    room_charge_approval: str | None,
    room_charge_reason: str | None,
    consume_token: bool = True,
) -> dict[str, Any]:
    """Pre-reversal room-charge verification and Folio write permission check (§5.4, T7, T8, R5)."""
    from ury.ury_pos.room_charge import enforce_room_charge_settlement

    fr = _f()
    folio_doctype_exists = bool(fr.db.exists("DocType", "Folio"))
    if folio_doctype_exists and not _has_folio_write_permission(fr):
        _refuse(
            CODE_ADJUST_FOLIO_ACCESS,
            "You can't post to guest folios. Ask a cashier with Room Charge access to make this change.",
            fr.PermissionError,
        )

    orig_is_rc = _is_room_charge_invoice(orig)
    eff_room = (room_number or "").strip() or None
    eff_stay = (room_charge_stay or "").strip() or None
    if orig_is_rc:
        orig_room = str(_field(orig, "room_number") or "").strip() or None
        orig_stay = str(_field(orig, "custom_room_charge_stay") or "").strip() or None
        if not eff_room:
            eff_room = orig_room
            eff_stay = eff_stay or orig_stay
        elif orig_room and eff_room == orig_room and not eff_stay:
            eff_stay = orig_stay

    try:
        verified = enforce_room_charge_settlement(
            rep,
            profile,
            _field(rep, "payments"),
            room_number=eff_room,
            room_charge_stay=eff_stay,
            room_charge_approval=room_charge_approval,
            room_charge_reason=room_charge_reason,
            consume_token=consume_token,
            approval_docname=orig.name,
            _frappe=fr,
        )
    except fr.ValidationError as exc:
        msg_low = str(exc).lower()
        if orig_is_rc and ("checked out" in msg_low or "checked_out" in msg_low or "departed" in msg_low):
            _refuse(
                "POS-RC-UNAVAILABLE",
                "The guest has checked out. Return the check to the folio and settle it on another tender.",
                fr.ValidationError,
            )
        raise

    if verified is None:
        _refuse(
            "POS-RC-UNCONFIGURED",
            "Room charge posting is not configured for this company. Set the guest ledger clearing account before posting room charges.",
            fr.ValidationError,
        )

    verified = verified if isinstance(verified, dict) else {}
    resolved_folio = (
        _field(rep, "custom_room_charge_folio")
        or verified.get("folio")
        or getattr(getattr(rep, "flags", None), "pos_verified_room_charge_folio", None)
    )
    if resolved_folio and folio_doctype_exists and not _has_folio_write_permission(fr, doc=resolved_folio):
        _refuse(
            CODE_ADJUST_FOLIO_ACCESS,
            "You can't post to guest folios. Ask a cashier with Room Charge access to make this change.",
            fr.PermissionError,
        )
    return verified


def _preflight_on_account(
    orig,
    rep,
    profile_doc,
    *,
    expected_total: Decimal,
    on_account_approval: str | None = None,
    on_account_reason: str | None = None,
    consume_token: bool = True,
) -> dict[str, Any]:
    """Pre-reversal On Account credit enforcement (mirrors `ury_order._enforce_on_account`).

    Enforces till `allow_partial_payment`, named non-default customer (`CREDIT-001`),
    `require_credit_access`, Customer read permission, `FOR UPDATE` customer lock,
    credit status (`CREDIT-002`/`005`/`006`), positive credit limit (`CREDIT-003`),
    and projected exposure excluding `orig.name` (avoiding double-count when `orig`
    was already Unpaid) with consumed `on_account_over_limit` PIN when over limit
    (`CREDIT-004` + `[POS-AUTH-REQUIRED]`).
    """
    from ury.brand import coded_message
    from ury.ury_pos.credit import (
        balance,
        credit_approval_key,
        credit_limit,
        default_accounts,
        enforce_credit_status,
        require_credit_access,
    )
    from ury.ury_pos.offline_tenders import currency_precision

    fr = _f()
    if profile_doc is None or cint(_field(profile_doc, "allow_partial_payment", 0)) != 1:
        fr.throw(_tr("Not permitted to charge accounts on this till."), fr.PermissionError)

    customer = _field(orig, "customer")
    company = _field(orig, "company") or _field(profile_doc, "company")
    if not customer or not _field(profile_doc, "customer") or customer in default_accounts(profile_doc):
        fr.throw(coded_message("CREDIT-001", _tr("Select a named customer account.")), fr.ValidationError)

    require_credit_access(profile_doc)
    if not fr.has_permission("Customer", "read", doc=customer):
        fr.throw(_tr("Not permitted to use this account."), fr.PermissionError)

    locked_rows = fr.db.sql(
        "SELECT name, disabled FROM `tabCustomer` WHERE name=%s FOR UPDATE",
        (customer,),
    )
    customer_disabled = (
        locked_rows[0][1]
        if locked_rows
        else fr.db.get_value("Customer", customer, "disabled")
    )
    enforce_credit_status(customer, company, customer_disabled)

    limit = credit_limit(customer, company)
    if limit <= 0:
        fr.throw(
            coded_message("CREDIT-003", _tr("This customer has no positive credit limit for the company.")),
            fr.ValidationError,
        )

    acct_currency, conv_rate = _account_currency_and_rate(orig, profile_doc, fr)
    if conv_rate <= 0:
        fr.throw(_tr("Missing invoice conversion rate."), fr.ValidationError)

    proposed = float(expected_total) * float(conv_rate)
    # Excluding `orig.name` prevents double-counting when `orig` is already an unconsolidated
    # Unpaid/Partly Paid check whose AR will be offset by the reversal return.
    projected = balance(customer, company, orig.name, current=True) + proposed

    claim_prec = currency_precision(acct_currency)
    base_prec = _pos_invoice_field_precision(orig, "base_grand_total")
    eff_prec = max(base_prec if base_prec is not None else claim_prec, claim_prec)

    over_limit = flt(projected, eff_prec) > flt(limit, eff_prec)
    approval_key = None
    if over_limit:
        approval_key = credit_approval_key(customer, proposed, limit, projected, claim_prec)
        rounded_proposed, rounded_limit, rounded_projected = approval_key[1:]
        if not on_account_approval:
            fr.throw(
                coded_message("CREDIT-004", _tr("The charge exceeds the available credit."))
                + " [POS-AUTH-REQUIRED]",
                fr.ValidationError,
            )
        ov = _override_module()
        if ov is None:
            _refuse(CODE_AUTH_REQUIRED, "Manager approval service is unavailable.", fr.PermissionError)
        credit_claim = {
            "customer": customer,
            "company": company,
            "proposed": rounded_proposed,
            "projected": rounded_projected,
            "limit": rounded_limit,
            "currency": acct_currency,
            "reason": (on_account_reason or "").strip(),
        }
        approval_excess = max(0.0, rounded_projected - rounded_limit)
        if not consume_token:
            ov.validate_token(
                on_account_approval,
                "on_account_over_limit",
                profile_doc.name,
                orig.name,
                credit_claim,
                approval_amount=approval_excess,
            )
            return {
                "customer": customer,
                "company": company,
                "proposed": rounded_proposed,
                "projected": rounded_projected,
                "limit": rounded_limit,
                "currency": acct_currency,
                "over_limit": True,
                "approval_key": approval_key,
            }
        consumed = ov.consume(
            on_account_approval,
            "on_account_over_limit",
            profile_doc.name,
            orig.name,
            credit_claim,
            approval_amount=approval_excess,
        )
        approver_name = (
            consumed.get("approver") if isinstance(consumed, dict) else getattr(consumed, "approver", None)
        )
        approved_reason = (
            (
                (consumed.get("claim") or {}).get("reason")
                if isinstance(consumed, dict)
                else (getattr(consumed, "claim", None) or {}).get("reason")
            )
            or (on_account_reason or "").strip()
        )
        if _has_field("POS Invoice", "custom_override_approver") or hasattr(rep, "custom_override_approver"):
            rep.custom_override_approver = approver_name
        if _has_field("POS Invoice", "custom_override_reason") or hasattr(rep, "custom_override_reason"):
            rep.custom_override_reason = str(approved_reason)[:200]
        if getattr(rep, "flags", None) is not None:
            rep.flags.pos_verified_on_account_override = approval_key

    if consume_token and getattr(rep, "flags", None) is not None:
        rep.flags.pos_verified_on_account_checked = True

    return {
        "customer": customer,
        "company": company,
        "proposed": float(flt(proposed, claim_prec)),
        "projected": float(flt(projected, claim_prec)),
        "limit": float(flt(limit, claim_prec)),
        "currency": acct_currency,
        "over_limit": over_limit,
        "approval_key": approval_key,
    }


@_default_frappe.whitelist()
def adjust_closed_check(
    invoice_id: str,
    payments: Any = None,
    reason: Any = None,
    note: Any = None,
    tip_amount: Any = None,
    credit_and_rebill: int = 0,
    approval_token: str | None = None,
    items: Any = None,
    offline_captured: int = 0,
    *,
    room_number: str | None = None,
    room_charge_stay: str | None = None,
    room_charge_approval: str | None = None,
    room_charge_reason: str | None = None,
    reference_no: str | None = None,
    reference_date: str | None = None,
    on_account: int = 0,
    on_account_approval: str | None = None,
    on_account_reason: str | None = None,
) -> dict[str, Any]:
    """Adjust tender/tip ONLY on a same-day open-shift closed check (Simphony Opt 67)."""
    from ury.ury_pos.fx import validate_payment_reference
    from ury.ury_pos.tender_policy import payment_mode_requirements

    fr = _f()
    if cint(offline_captured) == 1:
        _refuse(CODE_OFFLINE_NOT_ALLOWED, "Closed checks cannot be adjusted offline.", fr.ValidationError)
    if items is not None:
        _refuse(
            CODE_ADJUST_ITEMS_FORBIDDEN,
            "Items cannot be changed in Adjust Closed Check. Use Reopen Check instead.",
            fr.ValidationError,
        )

    # Step 1: base validation (same outlet, closed, not return/merged/consolidated, open shift/business day, unreturned, fiscal)
    orig = fr.get_doc("POS Invoice", invoice_id, for_update=True)
    ctx = _validate_reopen_or_adjust_context(orig, credit_and_rebill=cint(credit_and_rebill))
    is_fiscal = bool(ctx["is_fiscal"])
    active_business_day = ctx.get("business_date")

    profile_name = _safe_profile_name(_field(orig, "pos_profile"))
    profile_doc = fr.get_doc("POS Profile", profile_name) if profile_name and fr.db.exists("POS Profile", profile_name) else None
    currency = _field(orig, "currency") or "UGX"
    precision = _currency_precision(currency, doc=orig)
    is_on_account_target = cint(on_account) == 1

    orig_tip = _get_charged_tip(orig, profile_doc, precision)
    new_tip = _q(_dec(tip_amount), precision) if tip_amount is not None else orig_tip
    if new_tip < 0:
        _refuse(CODE_ADJUST_TOTAL_MISMATCH, "Tip amount cannot be negative.", fr.ValidationError)

    orig_grand = _q(_dec(_field(orig, "rounded_total") or _field(orig, "grand_total") or 0), precision)
    orig_pre_tip_total = max(Decimal("0"), orig_grand - orig_tip)
    expected_pay_total = orig_pre_tip_total + new_tip

    normalized_payments: list[dict[str, Any]] = []
    validated_ref: dict[str, Any] = {"reference_no": "", "reference_date": None}
    is_rc_target = False

    if is_on_account_target:
        # Step 2 (On Account): fail closed if mixed with any non-zero paid tender.
        parsed_pay = [] if payments is None else _parse_json_arg(payments)
        if not isinstance(parsed_pay, list):
            _refuse(CODE_ADJUST_TOTAL_MISMATCH, "Provide a valid payment list.", fr.ValidationError)
        for p in parsed_pay:
            if not isinstance(p, dict):
                _refuse(CODE_ADJUST_TOTAL_MISMATCH, "Each payment row must be an object.", fr.ValidationError)
            amt = _q(_dec(p.get("amount", 0)), precision)
            if abs(amt) > Decimal("1e-9"):
                _refuse(
                    CODE_ADJUST_USE_REOPEN,
                    "Partial payments with On Account can't be used in Adjust tender / tip. Use Reopen check.",
                    fr.ValidationError,
                )
    else:
        # Step 2 (Paid tender): normalize payments; more than one row -> POS-ADJUST-USE-REOPEN
        parsed_pay = _parse_json_arg(payments)
        if not isinstance(parsed_pay, list) or not parsed_pay:
            _refuse(CODE_ADJUST_TOTAL_MISMATCH, "Provide at least one replacement payment method.", fr.ValidationError)
        if len(parsed_pay) > 1:
            _refuse(
                CODE_ADJUST_USE_REOPEN,
                "Split payments can't be used in Adjust tender / tip. Use Reopen check.",
                fr.ValidationError,
            )

        profile_modes = (
            {_field(p, "mode_of_payment") for p in (_field(profile_doc, "payments") or []) if _field(p, "mode_of_payment")}
            if profile_doc is not None
            else set()
        )
        pay_sum = Decimal("0")
        for p in parsed_pay:
            mop = p.get("mode_of_payment") if isinstance(p, dict) else None
            amt = _q(_dec(p.get("amount", 0) if isinstance(p, dict) else 0), precision)
            if not isinstance(mop, str) or not mop.strip() or amt <= 0:
                _refuse(CODE_ADJUST_TOTAL_MISMATCH, "Each payment row needs a valid payment method and positive amount.", fr.ValidationError)
            mop = mop.strip()
            if profile_modes and mop not in profile_modes:
                _refuse(CODE_RETURN_DIFFERENT_TENDER, f"Payment method '{mop}' is not enabled on this till.", fr.ValidationError)
            pay_sum += amt
            normalized_payments.append({"mode_of_payment": mop, "amount": float(amt)})

        single_mode = normalized_payments[0]["mode_of_payment"]
        first_raw_row = parsed_pay[0] if isinstance(parsed_pay[0], dict) else {}

        # Step 3: classify mode via tender_policy; refuse reopen_only before any write
        mode_req = payment_mode_requirements(profile_doc, single_mode, _frappe=fr)
        if mode_req["kind"] == "reopen_only":
            _refuse(
                CODE_ADJUST_USE_REOPEN,
                "{0} can't be used in Adjust tender / tip. Use Reopen check to settle with {0}.",
                fr.ValidationError,
                single_mode,
            )

        # Step 4: reference validation before any write
        eff_ref_no = reference_no if reference_no is not None else first_raw_row.get("reference_no")
        eff_ref_date = reference_date if reference_date is not None else first_raw_row.get("reference_date")
        validated_ref = {
            "reference_no": str(eff_ref_no or "").strip(),
            "reference_date": str(eff_ref_date).strip() if eff_ref_date else None,
        }
        if mode_req["kind"] == "reference" or validated_ref["reference_no"]:
            validated_ref = validate_payment_reference(
                single_mode,
                reference_no=eff_ref_no,
                reference_date=eff_ref_date,
                _frappe=fr,
            )

        # Step 5: total check (pre-tip + new tip)
        if abs(pay_sum - expected_pay_total) > Decimal("1e-9"):
            _refuse(
                CODE_ADJUST_TOTAL_MISMATCH,
                f"Adjusted payments ({pay_sum}) must equal check total plus tip ({expected_pay_total}).",
                fr.ValidationError,
            )
        is_rc_target = mode_req["kind"] == "room_charge"

    # Step 6: reason & manager override (bind room_number/stay for Room Charge; bind on_account/customer for On Account)
    reason_info = resolve_pos_reason("adjust_closed_check", profile_name, reason, note=note)
    eff_room: str | None = None
    eff_stay: str | None = None
    if is_rc_target:
        eff_room = (room_number or "").strip() or None
        eff_stay = (room_charge_stay or "").strip() or None
        if _is_room_charge_invoice(orig):
            orig_room = str(_field(orig, "room_number") or "").strip() or None
            orig_stay = str(_field(orig, "custom_room_charge_stay") or "").strip() or None
            if not eff_room:
                eff_room = orig_room
                eff_stay = eff_stay or orig_stay
            elif orig_room and eff_room == orig_room and not eff_stay:
                eff_stay = orig_stay

    claim = {
        "original_invoice": orig.name,
        "payments": sorted(normalized_payments, key=lambda x: x["mode_of_payment"]),
        "tip_amount": float(new_tip),
        "credit_and_rebill": 1 if (is_fiscal and cint(credit_and_rebill) == 1) else 0,
        "reason": reason_info["code"],
        "note": reason_info["note"],
    }
    if is_rc_target:
        claim["room_number"] = eff_room or ""
        claim["room_charge_stay"] = eff_stay or ""
    if is_on_account_target:
        claim["on_account"] = 1
        claim["customer"] = _field(orig, "customer") or ""

    orig_table = _field(orig, "restaurant_table")
    before_snapshot = {
        "invoice": orig.name,
        "grand_total": float(orig_grand),
        "tip_amount": float(orig_tip),
        "custom_charged_tip": float(orig_tip),
        "payments": [
            {"mode_of_payment": p["mode_of_payment"], "amount": float(p["amount"])}
            for p in _net_original_payments(orig, precision)
        ],
        "original_table": orig_table,
        "status": _field(orig, "status"),
    }

    # Step 7: build replacement check IN MEMORY (nothing inserted yet)
    session_user = getattr(getattr(fr, "session", None), "user", None) or ""
    rep = fr.new_doc("POS Invoice")
    rep.is_return = 0
    rep.company = _field(orig, "company")
    rep.branch = _field(orig, "branch")
    rep.pos_profile = profile_name
    rep.customer = _field(orig, "customer")
    rep.customer_name = _field(orig, "customer_name") or _field(orig, "customer")
    rep.order_type = _field(orig, "order_type") or "Dine In"
    rep.currency = currency
    rep.selling_price_list = _field(orig, "selling_price_list")
    _copy_currency_rate_fields(orig, rep)
    _copy_outlet_series_and_restaurant(orig, rep, pos_profile_doc=profile_doc)
    rep.posting_date = _today_date()
    rep.posting_time = _now_time()
    rep.set_posting_time = 0
    if active_business_day and _has_field("POS Invoice", "custom_business_date"):
        rep.custom_business_date = active_business_day
    rep.update_stock = cint(_field(orig, "update_stock", 0))
    rep.invoice_printed = 1
    rep.restaurant_table = _replacement_table(orig, room_charge=is_rc_target, room=eff_room)
    rep.waiter = _field(orig, "waiter") or session_user
    rep.cashier = session_user
    if _has_field("POS Invoice", "custom_reopened_from"):
        rep.custom_reopened_from = orig.name
    if is_rc_target and eff_room:
        rep.room_number = eff_room
    if is_rc_target and eff_stay:
        rep.custom_room_charge_stay = eff_stay

    verified_priv_child_rates = _clone_check_lines_and_taxes(orig, rep, pos_profile_doc=profile_doc)

    # Wire adjusted tips through #145's real charged-tip model (`custom_charged_tip` +
    # `custom_tip_server` + Tips Payable `Sales Taxes and Charges` `Actual` row).
    tips_account = _tips_payable_account(rep, profile_doc)
    if _has_field("POS Invoice", "custom_charged_tip"):
        rep.custom_charged_tip = float(new_tip)
    if _has_field("POS Invoice", "custom_tip_server"):
        rep.custom_tip_server = (
            (_field(orig, "custom_tip_server") or _field(orig, "waiter") or session_user)
            if new_tip > 0
            else None
        )
    if new_tip > 0 and tips_account:
        rep.append("taxes", {
            "charge_type": "Actual",
            "account_head": tips_account,
            "description": _tr("Charged Tip"),
            "tax_amount": float(new_tip),
            "cost_center": (_field(profile_doc, "cost_center") if profile_doc else None) or _field(orig, "cost_center"),
            "included_in_print_rate": 0,
        })

    if is_on_account_target:
        # Native ERPNext v16 / URY On Account representation: keep one 0-amount payment row
        # so `validate_mode_of_payment()` passes; `clear_unallocated_mode_of_payments()` strips
        # it on submit leaving `paid_amount = 0`, `outstanding_amount = grand_total`, `status = "Unpaid"`.
        zero_mop = _default_zero_payment_mode(orig, profile_doc)
        if zero_mop:
            rep.append("payments", {"mode_of_payment": zero_mop, "amount": 0.0})
    else:
        for prow in normalized_payments:
            pay_payload: dict[str, Any] = {
                "mode_of_payment": prow["mode_of_payment"],
                "amount": float(prow["amount"]),
            }
            if validated_ref.get("reference_no"):
                pay_payload["reference_no"] = validated_ref["reference_no"]
            if validated_ref.get("reference_date"):
                pay_payload["reference_date"] = validated_ref["reference_date"]
            rep.append("payments", pay_payload)

    # Step 8a: non-consuming Room Charge / On Account preflight BEFORE consuming any approval token
    verified_rc: dict[str, Any] | None = None
    if is_rc_target:
        verified_rc = _preflight_room_charge(
            orig,
            rep,
            profile_doc,
            room_number=eff_room,
            room_charge_stay=eff_stay,
            room_charge_approval=room_charge_approval,
            room_charge_reason=room_charge_reason,
            consume_token=False,
        )
    elif is_on_account_target:
        _preflight_on_account(
            orig,
            rep,
            profile_doc,
            expected_total=expected_pay_total,
            on_account_approval=on_account_approval,
            on_account_reason=on_account_reason,
            consume_token=False,
        )

    # Step 8b: consume adjust_closed_check approval, then consume over-limit token if needed
    approver = require_pos_override(
        "adjust_closed_check",
        profile_name,
        "POS Invoice",
        orig.name,
        claim,
        approval_token=approval_token,
        amount=company_approval_amount(orig, expected_pay_total, fr),
    )

    room_target = None
    if is_rc_target:
        if not getattr(getattr(rep, "flags", None), "pos_verified_room_charge", False):
            verified_rc = _preflight_room_charge(
                orig,
                rep,
                profile_doc,
                room_number=eff_room,
                room_charge_stay=eff_stay,
                room_charge_approval=room_charge_approval,
                room_charge_reason=room_charge_reason,
                consume_token=True,
            )
        verified_rc = verified_rc or {}
        final_room = (verified_rc.get("room_number") or eff_room or "").strip() or None
        final_stay = (verified_rc.get("reservation") or _field(rep, "custom_room_charge_stay") or eff_stay or "").strip() or None
        if final_room:
            rep.room_number = final_room
        if final_stay:
            rep.custom_room_charge_stay = final_stay
        rep.restaurant_table = _replacement_table(orig, room_charge=True, room=final_room)
        room_target = {"room_number": final_room, "stay": final_stay}
    elif is_on_account_target:
        _preflight_on_account(
            orig,
            rep,
            profile_doc,
            expected_total=expected_pay_total,
            on_account_approval=on_account_approval,
            on_account_reason=on_account_reason,
            consume_token=True,
        )

    # Steps 9-11: insert replacement DRAFT first (Before Validate fences), then reversal return, then submit replacement
    prev_reopen_copy = getattr(fr.flags, "ury_reopen_adjust_copy", False)
    prev_server_override = getattr(fr.flags, "pos_server_override_fields", False)
    prev_verified_rates = getattr(getattr(rep, "flags", None), "ury_verified_privileged_child_rates", None)
    fr.flags.ury_reopen_adjust_copy = True
    if is_rc_target or is_on_account_target:
        fr.flags.pos_server_override_fields = True
    if verified_priv_child_rates and getattr(rep, "flags", None) is not None:
        rep.flags.ury_verified_privileged_child_rates = verified_priv_child_rates
    try:
        rep.insert(ignore_permissions=True)
        rev = _build_full_reversal_return(
            orig,
            reason_info,
            approver,
            is_fiscal,
            pos_profile_doc=profile_doc,
            privilege="adjust_closed_check",
            approval_token=approval_token,
            business_date=active_business_day,
        )
        rep.submit()
    finally:
        if getattr(rep, "flags", None) is not None:
            rep.flags.ury_verified_privileged_child_rates = prev_verified_rates
        fr.flags.pos_server_override_fields = prev_server_override
        fr.flags.ury_reopen_adjust_copy = prev_reopen_copy

    # Step 12: audit snapshot
    after_snapshot = {
        "reversal_return": rev.name,
        "replacement_invoice": rep.name,
        "grand_total": float(expected_pay_total),
        "tip_amount": float(new_tip),
        "custom_charged_tip": float(new_tip),
        "payments": normalized_payments,
        "on_account": bool(is_on_account_target),
        "original_table": orig_table,
        "room_target": room_target,
        "status": _field(rep, "status") or ("Unpaid" if is_on_account_target else "Paid"),
        "credit_and_rebill": bool(is_fiscal and cint(credit_and_rebill) == 1),
    }
    _record_before_after_audit(orig, rep, "Adjust Closed Check", before_snapshot, after_snapshot, approver, reason_info)

    return {
        "action": "adjust_closed_check",
        "original_invoice": orig.name,
        "reversal_return": rev.name,
        "replacement_invoice": rep.name,
        "before": before_snapshot,
        "after": after_snapshot,
        "approver": approver,
        "reason": reason_info["code"],
        "credit_and_rebill": bool(is_fiscal and cint(credit_and_rebill) == 1),
    }


@_default_frappe.whitelist()
def reopen_closed_check(
    invoice_id: str,
    reason: Any,
    note: Any = None,
    credit_and_rebill: int = 0,
    approval_token: str | None = None,
    offline_captured: int = 0,
) -> dict[str, Any]:
    """Reopen a same-day open-shift closed check into an editable Draft (Simphony Opt 68 / SAP FP17)."""
    fr = _f()
    if cint(offline_captured) == 1:
        _refuse(CODE_OFFLINE_NOT_ALLOWED, "Closed checks cannot be reopened offline.", fr.ValidationError)

    orig = fr.get_doc("POS Invoice", invoice_id, for_update=True)
    ctx = _validate_reopen_or_adjust_context(orig, credit_and_rebill=cint(credit_and_rebill))
    is_fiscal = bool(ctx["is_fiscal"])
    active_business_day = ctx.get("business_date")

    profile_name = _safe_profile_name(_field(orig, "pos_profile"))
    profile_doc = fr.get_doc("POS Profile", profile_name) if profile_name and fr.db.exists("POS Profile", profile_name) else None
    currency = _field(orig, "currency") or "UGX"
    precision = _currency_precision(currency, doc=orig)
    orig_grand = _q(_dec(_field(orig, "rounded_total") or _field(orig, "grand_total") or 0), precision)

    reason_info = resolve_pos_reason("reopen_check", profile_name, reason, note=note)
    claim = {
        "original_invoice": orig.name,
        "grand_total": float(orig_grand),
        "credit_and_rebill": 1 if (is_fiscal and cint(credit_and_rebill) == 1) else 0,
        "reason": reason_info["code"],
        "note": reason_info["note"],
    }
    approver = require_pos_override(
        "reopen_check",
        profile_name,
        "POS Invoice",
        orig.name,
        claim,
        approval_token=approval_token,
        amount=company_approval_amount(orig, orig_grand, fr),
    )

    before_snapshot = {
        "invoice": orig.name,
        "grand_total": float(orig_grand),
        "payments": [
            {"mode_of_payment": p["mode_of_payment"], "amount": float(p["amount"])}
            for p in _net_original_payments(orig, precision)
        ],
        "restaurant_table": _field(orig, "restaurant_table"),
        "status": _field(orig, "status"),
    }

    rev = _build_full_reversal_return(
        orig,
        reason_info,
        approver,
        is_fiscal,
        pos_profile_doc=profile_doc,
        approval_token=approval_token,
        business_date=active_business_day,
    )

    # Restore original table ONLY if it exists and is currently free; never collide with another guest!
    orig_table = _field(orig, "restaurant_table")
    restored_table = None
    table_restored = False
    if isinstance(orig_table, str) and orig_table.strip() and fr.db.exists("URY Table", orig_table):
        is_occupied = cint(fr.db.get_value("URY Table", orig_table, "occupied") or 0) == 1
        if not is_occupied:
            set_table_seating(fr, orig_table, "occupied", 1, update_modified=False)
            restored_table = orig_table
            table_restored = True

    session_user = getattr(getattr(fr, "session", None), "user", None) or ""
    reopened = fr.new_doc("POS Invoice")
    reopened.is_return = 0
    reopened.company = _field(orig, "company")
    reopened.branch = _field(orig, "branch")
    reopened.pos_profile = profile_name
    reopened.customer = _field(orig, "customer")
    reopened.customer_name = _field(orig, "customer_name") or _field(orig, "customer")
    reopened.order_type = _field(orig, "order_type") or "Dine In"
    reopened.currency = currency
    reopened.selling_price_list = _field(orig, "selling_price_list")
    _copy_currency_rate_fields(orig, reopened)
    _copy_outlet_series_and_restaurant(orig, reopened, pos_profile_doc=profile_doc)
    reopened.posting_date = _today_date()
    reopened.posting_time = _now_time()
    reopened.set_posting_time = 0
    if active_business_day and _has_field("POS Invoice", "custom_business_date"):
        reopened.custom_business_date = active_business_day
    reopened.update_stock = cint(_field(orig, "update_stock", 0))
    reopened.invoice_printed = 0
    reopened.restaurant_table = restored_table
    reopened.waiter = _field(orig, "waiter") or session_user
    reopened.cashier = session_user
    reopened.payments = []
    default_mop = _default_zero_payment_mode(orig, profile_doc)
    if default_mop:
        # ERPNext v16 requires at least one payment row on POS Invoice drafts (zero-amount unpaid).
        reopened.append("payments", {"mode_of_payment": default_mop, "amount": 0.0})
    if _has_field("POS Invoice", "custom_reopened_from"):
        reopened.custom_reopened_from = orig.name
    if _has_field("POS Invoice", "custom_charged_tip"):
        reopened.custom_charged_tip = 0.0
    if _has_field("POS Invoice", "custom_tip_server"):
        reopened.custom_tip_server = None

    verified_priv_child_rates = _clone_check_lines_and_taxes(orig, reopened, pos_profile_doc=profile_doc)
    prev_reopen_copy = getattr(fr.flags, "ury_reopen_adjust_copy", False)
    prev_verified_rates = getattr(getattr(reopened, "flags", None), "ury_verified_privileged_child_rates", None)
    fr.flags.ury_reopen_adjust_copy = True
    if verified_priv_child_rates and getattr(reopened, "flags", None) is not None:
        reopened.flags.ury_verified_privileged_child_rates = verified_priv_child_rates
    try:
        reopened.insert(ignore_permissions=True)
    finally:
        if getattr(reopened, "flags", None) is not None:
            reopened.flags.ury_verified_privileged_child_rates = prev_verified_rates
        fr.flags.ury_reopen_adjust_copy = prev_reopen_copy

    after_snapshot = {
        "reversal_return": rev.name,
        "reopened_invoice": reopened.name,
        "docstatus": 0,
        "restaurant_table": restored_table,
        "table_restored": table_restored,
        "payments": [],
        "credit_and_rebill": bool(is_fiscal and cint(credit_and_rebill) == 1),
    }
    _record_before_after_audit(orig, reopened, "Reopen Closed Check", before_snapshot, after_snapshot, approver, reason_info)

    return {
        "action": "reopen_closed_check",
        "original_invoice": orig.name,
        "reversal_return": rev.name,
        "reopened_invoice": reopened.name,
        "table_restored": table_restored,
        "restaurant_table": restored_table,
        "before": before_snapshot,
        "after": after_snapshot,
        "approver": approver,
        "reason": reason_info["code"],
        "credit_and_rebill": bool(is_fiscal and cint(credit_and_rebill) == 1),
    }
