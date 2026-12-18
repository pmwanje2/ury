"""Cashier tender backed by SiteOps F1's room-tender pricing and Kamra allowance rows."""

import inspect
import json
import math
from collections import defaultdict, deque
from decimal import Decimal, InvalidOperation

try:
    from frappe import _
except ImportError:  # Site-less unit tests
    def _(message):
        return message


TENDER = "Package Allowance"
PREVIEW = "hospitality_packages.preview_allowance"
SPLIT = "Package Allowance - POS Room Charge Split"
_ALLOWANCE_RECEIPT_FIELDS = (
    "custom_package_allowance_ref",
    "custom_package_allowance_applied",
    "custom_package_overage_amount",
    "custom_package_allowance_mode",
    "custom_package_allowance_allocations",
    "custom_package_allowance_policy",
    "custom_package_allowance_refs",
    "custom_package_allowance_currency",
)


def _throw(message):
    try:
        import frappe
    except ImportError:
        raise ValueError(message)
    frappe.throw(message)


def _package_allowance_row(doc):
    """Return the active package allowance receipt row (v2 companion child table or v1 legacy header).

    Mirrors SiteOps's HSP-PKG-DETAIL contract: fail closed when the companion child table
    contains multiple rows or mixes v2 companion rows with retired v1 header fields.
    """
    rows = doc.get("custom_package_allowance_detail") or []
    if not isinstance(rows, (list, tuple)):
        rows = []
    if len(rows) > 1:
        _throw(_("HSP-PKG-DETAIL: POS Invoice must have at most one package allowance detail row."))
    legacy = any(doc.get(field) for field in _ALLOWANCE_RECEIPT_FIELDS)
    if rows and legacy:
        _throw(_("HSP-PKG-DETAIL: Mixed header and companion package allowance receipts are not allowed."))
    if rows:
        return rows[0]
    return doc if legacy else {}


def is_package_allowance_tender(mode_of_payment) -> bool:
    """True when `mode_of_payment` is the virtual Package Allowance tender."""
    return isinstance(mode_of_payment, str) and mode_of_payment.strip().casefold() == TENDER.casefold()


def validate_absorption(*, requested, covered, remaining, total, paid, allowance_ref):
    if not allowance_ref or remaining <= 0:
        raise ValueError(_("No eligible package allowance for this check."))
    if requested < covered:
        raise ValueError(_("The hotel applies more allowance to the Room Charge portion. Use Cash or Card for the excess."))
    if requested <= 0 or requested > covered:
        raise ValueError(_("Package allowance changed. Check the room again and split the excess."))
    if paid < total:
        raise ValueError(_("Use a split tender for the excess balance."))


def bridge_mode(profile, modes, *, framework=None):
    mode = next((m for m in modes if m.lower() in ("room charge", "folio charge")), None)
    if not mode or not profile.get("custom_room_lookup_method"):
        return None

    import frappe

    db = (framework or frappe).db
    if not db.exists("Server Script", {"script_type": "API", "api_method": PREVIEW, "disabled": 0}):
        return None
    events = ((SPLIT, "Before Validate"), ("Package Allowance - POS Consumption Post", "After Submit"),
              ("Package Allowance - POS Consumption Reverse", "After Cancel"))
    for name, event in events:
        if not db.exists("Server Script", {"name": name, "script_type": "DocType Event", "disabled": 0,
                                          "reference_doctype": "POS Invoice", "doctype_event": event}):
            return None
    return mode


def _package_mode(profile):
    from ury.ury_pos.room_charge import profile_room_charge_modes

    return bridge_mode(profile, profile_room_charge_modes(profile))


def configured_mode(profile):
    import frappe

    mode = _package_mode(profile)
    if not mode:
        frappe.throw(_("Package allowance is unavailable on this till."))
    return mode


def _allowance_quote(doc, reservation=None):
    import frappe
    from ury.ury_pos.business_date import property_business_date, service_day
    from ury.ury_pos.room_charge import _resolve_verifier

    day = property_business_date(doc.pos_profile)
    if not day or str(day) != service_day(doc):
        if reservation:
            return reservation, {"status": "unavailable"}
        frappe.throw(_("The check must use the current hotel business date for Package Allowance."))
    ref = _package_allowance_row(doc).get("custom_package_allowance_ref")
    stay = frappe.db.get_value("Reservation Package Allowance", ref, "reservation") if ref else reservation
    if not stay:
        return None, {}
    if reservation and stay != reservation:
        frappe.throw(_("Select a checked-in guest room."))
    preview_stay = _resolve_verifier(PREVIEW)
    try:
        quote = preview_stay(reservation=stay, business_date=str(day), company=doc.company, outlet=doc.pos_profile)
    except frappe.ValidationError:
        # The hotel verified posting separately. A rejected entitlement can
        # disable the package while the guest still pays by Room Charge.
        if reservation:
            return stay, {"status": "unavailable"}
        raise
    if (ref and not quote.get("meal_plan")) or (quote.get("meal_plan") and quote.get("currency") != doc.currency):
        if reservation:
            return stay, {"status": "unavailable"}
        frappe.throw(_("No eligible package allowance in the check currency."))
    return stay, quote


def allowance_balance(doc):
    stay, quote = _allowance_quote(doc)
    return stay, quote.get("remaining_allowance", 0)


def _proposed_amount(value, default):
    import frappe

    if value is None:
        return default
    try:
        amount = float(value)
    except (TypeError, ValueError):
        amount = -1
    if not math.isfinite(amount) or amount < 0:
        frappe.throw(_("Enter a valid payment amount."))
    return amount


def _open_check(invoice):
    import frappe

    from ury.ury_pos.api import _authorize_pos_profile_access

    doc = frappe.get_doc("POS Invoice", invoice)
    doc.check_permission("read")
    profile = frappe.get_doc("POS Profile", doc.pos_profile)
    _authorize_pos_profile_access(profile)
    if doc.docstatus or doc.get("is_return"):
        frappe.throw(_("Select an open sale for Package Allowance."))
    return doc, profile


def _room_match(profile, room, *, amount=None, currency=None, reservation=None):
    import frappe

    from ury.ury_pos.room_charge import _resolve_verifier

    room = room.strip()
    params = {"pos_profile": profile.name, "room": room}
    surname = amount is not None and not reservation and len(room) >= 2 and all(
        char.isalpha() or char in " '-" for char in room
    )
    verifier = _resolve_verifier(profile.custom_room_lookup_method, room_number="" if surname else room)
    if amount is not None:
        parameters = inspect.signature(verifier).parameters
        accepts_kwargs = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in parameters.values())
        if reservation and (accepts_kwargs or "reservation" in parameters):
            params = {"pos_profile": profile.name, "reservation": reservation}
            if "room" in parameters:
                params["room"] = room
        elif surname and (accepts_kwargs or "surname" in parameters):
            params = {"pos_profile": profile.name, "surname": room}
        credit = {"amount": amount, "currency": currency}
        params.update({k: v for k, v in credit.items() if accepts_kwargs or k in parameters})
    match = verifier(**params)
    if amount is not None and isinstance(match, dict) and isinstance(match.get("matches"), list) and match["matches"]:
        candidates = match["matches"]
        if reservation:
            candidates = [row for row in candidates if row.get("reservation") == reservation]
        if len(candidates) == 1:
            match = candidates[0]
        elif len(candidates) > 1 and not reservation:
            return {"matches": candidates, "posting_allowed": False}
        else:
            frappe.throw(_("Select a checked-in guest room."))
    if reservation and (not isinstance(match, dict) or match.get("reservation") != reservation
                        or match.get("room_number") != room):
        frappe.throw(_("Select a checked-in guest room."))
    if amount is not None and isinstance(match, dict) and not match.get("room_number"):
        if match.get("ok") is False or match.get("posting_allowed") is False or match.get("no_post"):
            match = {**match, "room_number": room, "posting_allowed": False}
    if not isinstance(match, dict) or not match.get("room_number"):
        frappe.throw(_("Select a checked-in guest room."))
    return match


def _price(doc, profile, mode, match):
    import frappe

    doc.room_number = match["room_number"]
    doc.custom_room_charge_stay = match.get("reservation")
    # Price the saved check in memory with F1's item, outlet, tax and stay rules.
    # No draft mutation or consumption occurs during a cashier lookup.
    doc.load_doc_before_save()
    tip = doc.get("custom_charged_tip") or 0
    if tip:
        # F1 distributes every tax row over items. Price the saved meal without the gratuity.
        doc.set("taxes", [row for row in doc.get("taxes") or []
                          if row.account_head != profile.custom_tips_payable_account])
        doc.grand_total -= tip
        doc.custom_charged_tip = 0
    doc.set("payments", [{"mode_of_payment": mode, "amount": doc.grand_total}])
    script = frappe.get_doc("Server Script", SPLIT)
    if script.disabled:
        frappe.throw(_("Package allowance pricing is unavailable."))
    script.execute_doc(doc)


def preview(invoice, room):
    import frappe

    doc, profile = _open_check(invoice)
    match = _room_match(profile, room)
    if match.get("ok") is False:
        frappe.throw(_("Select a checked-in guest room."))
    if match.get("no_post") or (match.get("posting_allowed") is False and not match.get("override_required")):
        frappe.throw(_("Room posting is unavailable for this stay."))
    _price(doc, profile, configured_mode(profile), match)
    stay, remaining = allowance_balance(doc)
    return {
        "reservation": stay, "room_number": doc.room_number, "guest_name": match.get("guest_name"),
        "remaining_allowance": remaining,
        "covered_amount": _package_allowance_row(doc).get("custom_package_allowance_applied") or 0,
    }


def _line_reasons(doc, remaining):
    from frappe.utils import flt

    policy = _package_allowance_row(doc).get("custom_package_allowance_policy")
    if isinstance(policy, str):
        try:
            policy = json.loads(policy)
        except ValueError:
            return []
    lines = policy.get("line_reasons") if isinstance(policy, dict) else None
    if not isinstance(lines, list):
        return []
    # Tips are tax rows. Only merchandise from the priced invoice belongs here.
    names = defaultdict(deque)
    for row in doc.get("items") or []:
        code = row.get("item_code")
        if code:
            names[code].append(row.get("item_name") or code)

    result = []
    precision = doc.precision("grand_total")
    for line in lines:
        code = line.get("item") if isinstance(line, dict) else None
        if not isinstance(code, str) or not names.get(code):
            continue
        reason = line.get("reason")
        covered = 0
        if reason == "ELIGIBLE":
            covered = min(remaining, max(0, flt(line.get("covered"), precision)))
            remaining = flt(remaining - covered, precision)
            if not covered:
                reason = "NO_BALANCE"
        result.append({**line, "item_name": names[code].popleft(), "covered": covered, "reason": reason})
    return result


def room_context(invoice, room, room_charge_amount=None, tip=None, reservation=None):
    doc, profile = _open_check(invoice)
    total = doc.get("rounded_total") or doc.grand_total
    saved_tip = doc.get("custom_charged_tip") or 0
    meal_total = total - saved_tip
    proposed_tip = _proposed_amount(tip, saved_tip)
    proposed_total = meal_total + proposed_tip
    verified_amount = _proposed_amount(room_charge_amount, proposed_total)
    match = _room_match(profile, room, amount=verified_amount, currency=doc.currency, reservation=reservation)
    if "room_number" not in match:
        return match
    received = sum(
        row.get("amount") or 0 for row in doc.get("payments") or []
        if str(row.get("custom_tender_received")) == "1"
    )
    outstanding = max(0, proposed_total - received)
    unpaid_meal = max(0, meal_total - received)
    no_post = str(match.get("no_post") or "").strip().lower() not in ("", "0", "false", "no")
    override = match.get("override_required") not in (None, "", 0, "0", False)
    allowed = (
        not no_post and not override
        and match.get("ok") not in (False, "0", "false")
        and match.get("posting_allowed") not in (False, "0", "false")
    )
    covered, remaining, lines = 0, 0, []
    quote = {}
    status = "unavailable"
    mode = _package_mode(profile) if allowed and match.get("reservation") else None
    if mode:
        _price(doc, profile, mode, match)
        _, quote = _allowance_quote(doc, match["reservation"])
        remaining = quote.get("remaining_allowance") or 0
        status = quote.get("status")
        if status not in ("available", "used", "future", "room_only", "unavailable"):
            from ury.ury_pos.business_date import service_day

            if quote.get("valid_from") and str(quote["valid_from"]) > service_day(doc):
                status = "future"
            elif not quote.get("meal_plan"):
                status = "room_only"
            else:
                status = "available" if remaining > 0 else "used"
        if status == "available":
            covered = max(0, min(_package_allowance_row(doc).get("custom_package_allowance_applied") or 0, doc.grand_total, unpaid_meal))
        lines = _line_reasons(doc, covered)
    return {
        **{key: match[key] for key in ("currency", "charge_amount", "available", "reason", "reason_code") if key in match},
        "room_number": match["room_number"], "guest_name": match.get("guest_name"),
        "reservation": match.get("reservation"), "departure": match.get("departure"),
        "posting_allowed": allowed, "no_post": no_post, "override_required": override,
        "credit_limit": match.get("credit_limit", match.get("limit")) or 0, "balance": match.get("balance") or 0,
        "package": {"label": quote.get("meal_plan") or "", "status": status, "remaining_today": remaining,
                    "currency": doc.currency, "valid_until": quote.get("valid_until"), "valid_from": quote.get("valid_from")},
        "lines": lines, "covered_amount": covered, "balance_due": outstanding - covered, "tip_excluded": proposed_tip,
        "verified_amount": verified_amount,
    }


def prepare(doc, profile, payments, *, submit=True):
    """Translate the virtual tender into the clearing mode recognized by F1."""
    import frappe

    package = [row for row in payments if is_package_allowance_tender(row.get("mode_of_payment"))]
    if not package:
        if doc.get("custom_requested_package_allowance"):
            doc.custom_requested_package_allowance = 0
        return payments
    if not submit:
        frappe.throw(_("Package Allowance requires submission in the same payment transaction."))
    mode = configured_mode(profile)
    if doc.get("is_return") or doc.get("custom_merged_pos_invoice"):
        frappe.throw(_("Apply Package Allowance to an individual sale."))
    try:
        amounts = [Decimal(str(row.get("amount"))) for row in package]
        if not all(amount.is_finite() and amount > 0 for amount in amounts):
            raise ValueError
        requested = sum(amounts)
    except (ValueError, InvalidOperation):
        frappe.throw(_("Enter a positive Package Allowance amount."))
    from frappe.utils import flt

    # F1 signs one room payment, including any guest-paid excess or tip. Keep
    # its reference fields while retaining only the meal portion as requested.
    room_row = None
    room_total = requested
    prepared = []
    for row in payments:
        tender = row.get("mode_of_payment")
        if not is_package_allowance_tender(tender) and tender != mode:
            prepared.append(row)
            continue
        if room_row is None:
            room_row = {"mode_of_payment": mode}
            prepared.append(room_row)
        if tender == mode:
            try:
                amount = Decimal(str(row.get("amount")))
                if not amount.is_finite() or amount < 0:
                    raise ValueError
            except (InvalidOperation, ValueError):
                frappe.throw(_("Enter a valid Room Charge amount."))
            room_total += amount
            for field in ("reference_no", "reference_date", "clearance_date"):
                if row.get(field):
                    if field in room_row and room_row[field] != row[field]:
                        frappe.throw(_("Room Charge references must match to combine the payment."))
                    room_row[field] = row[field]
            if row.get("custom_tender_amount") or row.get("custom_tender_currency") not in (None, "", doc.currency):
                frappe.throw(_("Package Allowance must be combined with Room Charge in the check currency."))
    room_row["amount"] = flt(room_total, doc.precision("grand_total"))
    doc.custom_requested_package_allowance = requested
    return prepared


def validate(doc):
    """F1 Before Validate priced the actual tender. Its After Submit owns consumption."""
    import frappe
    from frappe.utils import flt

    if any(is_package_allowance_tender(row.get("mode_of_payment")) for row in doc.get("payments") or []):
        frappe.throw(_("Use POS settlement to verify the Package Allowance tender."))
    requested = doc.get("custom_requested_package_allowance")
    if not requested or doc.docstatus != 1:
        return
    profile = frappe.get_cached_doc("POS Profile", doc.pos_profile)
    configured_mode(profile)
    remaining = allowance_balance(doc)[1]
    receipt = _package_allowance_row(doc)
    digits = doc.precision("grand_total")
    requested = flt(requested, digits)
    tip = flt(doc.get("custom_charged_tip"), digits)
    if tip:
        # The hotel's signed allocation is also the source of the clearing journal.
        # Reject a split that would clear any gratuity against the meal entitlement.
        raw_policy = receipt.get("custom_package_allowance_policy")
        if isinstance(raw_policy, dict):
            policy = raw_policy
        else:
            try:
                parsed = json.loads(raw_policy or "{}")
            except (TypeError, ValueError):
                parsed = {}
            policy = parsed if isinstance(parsed, dict) else {}
        tip_account = profile.get("custom_tips_payable_account")
        if (not tip_account or "tax_breakdown" not in policy
                or requested > flt(doc.grand_total - tip, digits)
                or any(row["account_head"] == tip_account and flt(row["tax_amount"], digits)
                       for row in policy["tax_breakdown"])):
            frappe.throw(_("The hotel included a tip in the meal allowance. Settle the gratuity separately."))
    try:
        validate_absorption(
            requested=requested, remaining=remaining,
            covered=flt(receipt.get("custom_package_allowance_applied"), digits),
            total=flt(doc.get("rounded_total") or doc.grand_total, digits),
            paid=flt(sum(flt(row.amount) for row in doc.payments), digits),
            allowance_ref=receipt.get("custom_package_allowance_ref"),
        )
    except ValueError as exc:
        frappe.throw(str(exc))
