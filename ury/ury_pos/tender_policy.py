"""Single source of truth for classifying POS payment modes in Adjust tender / tip.

Reuses the exact predicates enforced by submit hooks (`package_allowance`, `fx`,
`room_charge`, and Phone/STK mode detection) so `get_returnable_check` and
`adjust_closed_check` never drift from `before_submit` validation.
"""

from __future__ import annotations

import sys
from typing import Any


def _active_frappe(_frappe=None):
    if _frappe is not None:
        return _frappe
    return sys.modules.get("frappe")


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


def is_phone_payment_mode(
    mode_of_payment: str | None,
    *,
    row_type: str | None = None,
    mode_config: dict | None = None,
    _frappe=None,
) -> bool:
    """True when `mode_of_payment` is a Phone/STK mode requiring confirmed Payment Request."""
    if isinstance(row_type, str) and row_type.strip().lower() == "phone":
        return True
    if not isinstance(mode_of_payment, str) or not mode_of_payment.strip():
        return False
    mode = mode_of_payment.strip()
    if isinstance(mode_config, dict):
        cfg_type = mode_config.get("type")
        if isinstance(cfg_type, str) and cfg_type.strip():
            return cfg_type.strip().lower() == "phone"
    f = _active_frappe(_frappe)
    if f is None or getattr(f, "db", None) is None:
        return False
    try:
        mop_type = f.db.get_value("Mode of Payment", mode, "type")
    except Exception:
        return False
    return isinstance(mop_type, str) and mop_type.strip().lower() == "phone"


def _profile_home_currency(profile_doc, f) -> str | None:
    raw_curr = _field(profile_doc, "currency")
    if isinstance(raw_curr, str) and raw_curr.strip():
        return raw_curr.strip().upper()
    company = _field(profile_doc, "company")
    if isinstance(company, str) and company.strip() and f is not None and getattr(f, "db", None) is not None:
        try:
            comp_curr = f.db.get_value("Company", company.strip(), "default_currency")
            if isinstance(comp_curr, str) and comp_curr.strip():
                return comp_curr.strip().upper()
        except Exception:
            pass
    return None


def payment_mode_requirements(profile_doc, mode_of_payment: str, *, _frappe=None) -> dict[str, Any]:
    """Classify a POS Mode of Payment for Adjust tender / tip.

    Returns:
        {
            "mode": str,
            "kind": "cash" | "reference" | "room_charge" | "reopen_only",
            "reason": str | None,
            "currency": str | None,
        }
    Plus reference metadata (`reference_label`, `reference_placeholder`,
    `reference_pattern`, `reference_date_required`) when `kind == "reference"`.
    """
    from ury.ury_pos.fx import fx_tender_currency, get_mode_payment_config, reference_requirement
    from ury.ury_pos.package_allowance import is_package_allowance_tender
    from ury.ury_pos.room_charge import profile_room_charge_modes

    f = _active_frappe(_frappe)
    mode = (mode_of_payment or "").strip() if isinstance(mode_of_payment, str) else ""
    company = _field(profile_doc, "company")
    company = company.strip() if isinstance(company, str) and company.strip() else None
    home_currency = _profile_home_currency(profile_doc, f)

    cfg = get_mode_payment_config(mode, company=company, _frappe=f) if mode else {}

    # 1. Package Allowance virtual tender -> reopen_only (requires PaymentDialog pricing + split)
    if is_package_allowance_tender(mode):
        return {
            "mode": mode,
            "kind": "reopen_only",
            "reason": "package_allowance",
            "currency": home_currency,
        }

    # 2. FX tender (foreign currency != profile/company home currency) -> reopen_only
    fx_curr = fx_tender_currency(cfg, home_currency)
    if fx_curr:
        return {
            "mode": mode,
            "kind": "reopen_only",
            "reason": "fx_tender",
            "currency": fx_curr,
        }

    # 3. Phone / STK push -> reopen_only
    if is_phone_payment_mode(mode, mode_config=cfg, _frappe=f):
        return {
            "mode": mode,
            "kind": "reopen_only",
            "reason": "phone_payment",
            "currency": home_currency,
        }

    # 4. Room Charge (profile_room_charge_modes via Guest Ledger Clearing OR _is_room_charge_mode)
    from ury.ury_pos.void_return_reopen import _is_room_charge_mode

    rc_modes = set(profile_room_charge_modes(profile_doc, company, _frappe=f) or [])
    if mode in rc_modes or _is_room_charge_mode(mode, company=company):
        return {
            "mode": mode,
            "kind": "room_charge",
            "reason": None,
            "currency": home_currency,
        }

    # 5. Reference-required tender (G25)
    ref_req = reference_requirement(cfg)
    if ref_req["required"]:
        return {
            "mode": mode,
            "kind": "reference",
            "reason": None,
            "currency": home_currency,
            "reference_label": ref_req["label"],
            "reference_placeholder": ref_req["placeholder"],
            "reference_pattern": ref_req["pattern"],
            "reference_date_required": ref_req["date_required"],
        }

    # 6. Plain cash / no extra capture needed
    return {
        "mode": mode,
        "kind": "cash",
        "reason": None,
        "currency": home_currency,
    }
