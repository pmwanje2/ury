"""Cashier tender backed by SiteOps F1's room-tender pricing and Kamra allowance rows."""

import json
from decimal import Decimal, InvalidOperation

try:
    from frappe import _
except ImportError:  # Site-less unit tests
    def _(message):
        return message


TENDER = "Package Allowance"
PREVIEW = "hospitality_packages.preview_allowance"
SPLIT = "Package Allowance - POS Room Charge Split"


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


def configured_mode(profile):
    import frappe
    from ury.ury_pos.room_charge import profile_room_charge_modes

    mode = bridge_mode(profile, profile_room_charge_modes(profile))
    if not mode:
        frappe.throw(_("Package allowance is unavailable on this till."))
    return mode


def allowance_balance(doc):
    import frappe
    from ury.ury_pos.business_date import property_business_date
    from ury.ury_pos.room_charge import _resolve_verifier

    day = property_business_date(doc.pos_profile)
    if not day or str(day) != str(doc.posting_date):
        frappe.throw(_("The check must use the current hotel business date for Package Allowance."))
    ref = doc.get("custom_package_allowance_ref")
    if not ref:
        return None, 0
    stay = frappe.db.get_value("Reservation Package Allowance", ref, "reservation")
    quote = _resolve_verifier(PREVIEW)(
        reservation=stay, business_date=str(day), company=doc.company, outlet=doc.pos_profile
    )
    if not quote.get("meal_plan") or quote.get("currency") != doc.currency:
        frappe.throw(_("No eligible package allowance in the check currency."))
    return stay, quote["remaining_allowance"]


def preview(invoice, room):
    import frappe
    from ury.ury_pos.api import _authorize_pos_profile_access
    from ury.ury_pos.room_charge import _resolve_verifier

    doc = frappe.get_doc("POS Invoice", invoice)
    doc.check_permission("read")
    profile = frappe.get_doc("POS Profile", doc.pos_profile)
    _authorize_pos_profile_access(profile)
    if doc.docstatus or doc.get("is_return"):
        frappe.throw(_("Select an open sale for Package Allowance."))
    mode = configured_mode(profile)
    room = room.strip()
    match = _resolve_verifier(profile.custom_room_lookup_method, room_number=room)(
        pos_profile=profile.name, room=room
    )
    if not isinstance(match, dict) or not match.get("room_number") or match.get("ok") is False:
        frappe.throw(_("Select a checked-in guest room."))
    if match.get("no_post") or (match.get("posting_allowed") is False and not match.get("override_required")):
        frappe.throw(_("Room posting is unavailable for this stay."))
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
    stay, remaining = allowance_balance(doc)
    return {
        "reservation": stay, "room_number": doc.room_number, "guest_name": match.get("guest_name"),
        "remaining_allowance": remaining,
        "covered_amount": doc.get("custom_package_allowance_applied") or 0,
    }


def prepare(doc, profile, payments, *, submit=True):
    """Translate the virtual tender into the clearing mode recognized by F1."""
    import frappe

    package = [row for row in payments if row.get("mode_of_payment") == TENDER]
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
        if tender not in (TENDER, mode):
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

    if any(row.get("mode_of_payment") == TENDER for row in doc.get("payments") or []):
        frappe.throw(_("Use POS settlement to verify the Package Allowance tender."))
    requested = doc.get("custom_requested_package_allowance")
    if not requested or doc.docstatus != 1:
        return
    profile = frappe.get_cached_doc("POS Profile", doc.pos_profile)
    configured_mode(profile)
    remaining = allowance_balance(doc)[1]
    digits = doc.precision("grand_total")
    requested = flt(requested, digits)
    tip = flt(doc.get("custom_charged_tip"), digits)
    if tip:
        # The hotel's signed allocation is also the source of the clearing journal.
        # Reject a split that would clear any gratuity against the meal entitlement.
        policy = json.loads(doc.get("custom_package_allowance_policy") or "{}")
        tip_account = profile.get("custom_tips_payable_account")
        if (not tip_account or "tax_breakdown" not in policy
                or requested > flt(doc.grand_total - tip, digits)
                or any(row["account_head"] == tip_account and flt(row["tax_amount"], digits)
                       for row in policy["tax_breakdown"])):
            frappe.throw(_("The hotel included a tip in the meal allowance. Settle the gratuity separately."))
    try:
        validate_absorption(
            requested=requested, remaining=remaining,
            covered=flt(doc.get("custom_package_allowance_applied"), digits),
            total=flt(doc.get("rounded_total") or doc.grand_total, digits),
            paid=flt(sum(flt(row.amount) for row in doc.payments), digits),
            allowance_ref=doc.get("custom_package_allowance_ref"),
        )
    except ValueError as exc:
        frappe.throw(str(exc))
