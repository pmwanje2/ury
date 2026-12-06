# Copyright (c) 2026, Tridz Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt
#
# Customer-safe ordering API (QR web / kiosk / table tablet).
#
# This module is the trust boundary between anonymous customers/devices and
# the existing staff-facing POS domain. Every whitelisted function here is
# `allow_guest=True` and must derive branch/table/profile/permission purely
# from a server-issued, verified token (`session` or a QR `token`) — never
# from client-supplied branch/table/profile values.
#
# Internally it reuses the Phase 1 domain extractions rather than
# reimplementing menu resolution, pricing, or invoice lookup:
#   - resolve_restaurant_menu()        (ury/ury_pos/api.py)
#   - price_items_for_invoice()        (ury/ury/doctype/ury_order/ury_order.py)
#   - _resolve_or_create_pos_invoice() (ury/ury/doctype/ury_order/ury_order.py)
#   - kot_execute()                    (ury/ury/api/ury_kot_generate.py)
#
# Privileged internal reads/writes (loading/saving a POS Invoice, creating a
# service request) run under a brief `frappe.set_user("Administrator")`
# elevation *after* the caller's session/table token has already been
# verified — the token check is the real authorization boundary, not the
# Frappe user session. Elevation is always narrow and wrapped in try/finally.

import base64
import calendar
import functools
import hashlib
import hmac
import json
import math
from datetime import timedelta
from functools import wraps
from uuid import uuid4

import frappe
from ury.brand import coded_message
from frappe import _
from frappe.rate_limiter import rate_limit
from frappe.utils import add_to_date, cint, flt, now_datetime

from ury.ury_pos.api import resolve_restaurant_menu
from ury.ury.doctype.ury_order.ury_order import (
    _resolve_or_create_pos_invoice,
    _ensure_invoice_reservation_ref,
    _kitchen_snapshot,
    get_menu_name,
    get_restaurant_and_menu_name,
    invoice_pricing_date,
    price_items_for_invoice,
)
from ury.ury.api.item_price import item_price_release_states, price_valid_on
from ury.ury.api.ury_availability import _batch_availability, _catalog_gate, apply_count_delta
from ury.ury.api.ury_kot_generate import _execute_kot as kot_execute
from ury.ury.api.ury_order_reservation_service import reconcile_order_reservations
from ury.ury.api.ury_stock_policy import get_branch_stock_policy

SESSION_TOKEN_BYTES_HASH_LEN = 64  # frappe.generate_hash(length=..)
MAX_ITEMS_PER_REQUEST = 50
MAX_COMMENT_LEN = 140  # Data fields: POS Invoice Item.comment and URY KOT Items.comments.
# last_activity is rewritten at most once a minute (or per half idle timeout, if shorter).
SESSION_ACTIVITY_GRANULARITY = timedelta(seconds=60)
SESSION_SLIDE_SAVEPOINT = "ury_guest_session_slide"


class URYGuestSessionInvalid(frappe.PermissionError):
    """Stable refusal id (exc_type) for every unusable guest session token: one sentence, so
    an expired real token cannot be told apart from an unknown one."""


# ---------------------------------------------------------------------------
# Elevation helper
# ---------------------------------------------------------------------------

class _elevated:
    """Context manager: run a narrow block as Administrator, then restore
    the caller's original (Guest) user. Never widen what happens inside."""

    def __enter__(self):
        self._previous_user = frappe.session.user
        frappe.set_user("Administrator")
        return self

    def __exit__(self, exc_type, exc, tb):
        frappe.set_user(self._previous_user)
        return False


# ---------------------------------------------------------------------------
# Stateless QR token (table / pickup) — signed, not stored per-table
# ---------------------------------------------------------------------------

def _get_profile_secret(profile_name, refuse=None):
    """`refuse` lets a guest-facing reader deny a missing profile or secret the
    same way as a bad signature, so the refusal does not reveal profile names."""
    secret = frappe.db.get_value("URY Self Ordering Profile", profile_name, "qr_signing_secret")
    if not secret:
        if refuse:
            refuse()
        frappe.throw(_("Self ordering is not configured for this restaurant"), frappe.ValidationError)
    return secret


def _sign(payload, secret):
    return hmac.new(secret.encode(), payload.encode(), hashlib.sha256).hexdigest()


@frappe.whitelist()
def generate_qr_token(profile, table=None):
    """Staff-only: mint an opaque QR token for a table (or a pickup token
    when table is None) belonging to `profile`. Called from the desk / a
    future QR-management UI — never called by customers."""

    if not frappe.has_permission("URY Self Ordering Profile", "write", frappe.get_doc("URY Self Ordering Profile", profile)):
        frappe.throw(_("Not permitted"), frappe.PermissionError)

    if table:
        if not frappe.db.exists("URY Table", table):
            frappe.throw(_("Invalid table"), frappe.ValidationError)
        table_branch = frappe.db.get_value("URY Table", table, "branch")
        profile_branch = frappe.db.get_value("URY Self Ordering Profile", profile, "branch")
        if table_branch != profile_branch:
            frappe.throw(_("Table does not belong to this restaurant"), frappe.ValidationError)

    secret = _get_profile_secret(profile)
    payload = f"{profile}|{table or 'PICKUP'}"
    signature = _sign(payload, secret)
    raw = f"{payload}|{signature}"
    return base64.urlsafe_b64encode(raw.encode()).decode().rstrip("=")


def _verify_qr_token(token):
    try:
        padded = token + "=" * (-len(token) % 4)
        raw = base64.urlsafe_b64decode(padded.encode()).decode()
        profile, table, signature = raw.rsplit("|", 2)
    except Exception:
        frappe.throw(_("Invalid ordering link"), frappe.PermissionError)

    secret = _get_profile_secret(profile)
    expected = _sign(f"{profile}|{table}", secret)
    if not hmac.compare_digest(expected, signature):
        frappe.throw(_("Invalid ordering link"), frappe.PermissionError)

    profile_doc = frappe.get_doc("URY Self Ordering Profile", profile)
    if not profile_doc.enabled:
        frappe.throw(_("Ordering is currently unavailable for this restaurant"), frappe.ValidationError)

    if table == "PICKUP":
        if not profile_doc.enable_qr_pickup_ordering:
            frappe.throw(_("Pickup ordering is not enabled"), frappe.ValidationError)
        return profile_doc, None, "QR Pickup"

    if not profile_doc.enable_qr_table_ordering:
        frappe.throw(_("Table ordering is not enabled"), frappe.ValidationError)
    if not frappe.db.exists("URY Table", table):
        frappe.throw(_("Invalid table"), frappe.ValidationError)
    # Same branch-membership check the device (kiosk/tablet) path enforces
    # in assign_device_table() -- a QR token must not be honored for a table
    # that doesn't belong to the token's own ordering profile's branch.
    table_branch = frappe.db.get_value("URY Table", table, "branch")
    if table_branch != profile_doc.branch:
        frappe.throw(_("Invalid table"), frappe.ValidationError)
    return profile_doc, table, "QR Table"


# ---------------------------------------------------------------------------
# Device authentication (kiosk / table tablet)
# ---------------------------------------------------------------------------

def _hash_credential(raw_credential):
    return hashlib.sha256(raw_credential.encode()).hexdigest()


@frappe.whitelist()
def enroll_device(device):
    """Staff-only: (re)issue a device credential for a provisioned
    URY Ordering Device. The raw credential is shown once and must be
    stored securely on the device; only its hash is persisted."""

    doc = frappe.get_doc("URY Ordering Device", device)
    if not frappe.has_permission("URY Ordering Device", "write", doc):
        frappe.throw(_("Not permitted"), frappe.PermissionError)

    raw_credential = frappe.generate_hash(length=40)
    with _elevated():
        frappe.db.set_value("URY Ordering Device", device, "credential_hash", _hash_credential(raw_credential))
    return {"device_id": doc.device_id, "credential": raw_credential}


def _resolve_device(device_id, credential):
    credential_hash = _hash_credential(credential)
    device_name = frappe.db.get_value(
        "URY Ordering Device",
        {"device_id": device_id, "credential_hash": credential_hash, "enabled": 1},
        "name",
    )
    if not device_name:
        frappe.throw(_("Device not recognized"), frappe.PermissionError)

    device = frappe.get_doc("URY Ordering Device", device_name)
    profile = frappe.get_doc("URY Self Ordering Profile", device.ordering_profile)
    if not profile.enabled or not profile.enable_kiosk_ordering:
        frappe.throw(_("Kiosk ordering is currently unavailable"), frappe.ValidationError)

    table = device.fixed_table if device.table_mode == "Fixed" else None
    source = "Table Tablet" if device.device_type == "Table Tablet" else "Kiosk"

    with _elevated():
        frappe.db.set_value("URY Ordering Device", device.name, "last_seen", now_datetime())

    return profile, table, source, device.name, device.layout


# ---------------------------------------------------------------------------
# Ordering session lifecycle
# ---------------------------------------------------------------------------

def _open_session(profile, source, table, device=None):
    raw_session_token = frappe.generate_hash(length=SESSION_TOKEN_BYTES_HASH_LEN)
    token_hash = hashlib.sha256(raw_session_token.encode()).hexdigest()
    timeout_minutes = profile.session_idle_timeout_minutes or 30

    with _elevated():
        session = frappe.get_doc({
            "doctype": "URY Ordering Session",
            "ordering_profile": profile.name,
            "source": source,
            "device": device,
            "table": table,
            "token_hash": token_hash,
            "status": "Active",
            "opened_at": now_datetime(),
            "expires_at": add_to_date(now_datetime(), minutes=timeout_minutes),
            "last_activity": now_datetime(),
        })
        session.insert(ignore_permissions=True)
        # Explicit commit rather than relying on Frappe's implicit
        # end-of-request commit. Found live: a client that immediately
        # uses the returned session token in its very next request (the
        # real customer flow -- bootstrap then menu fetch, back-to-back
        # with no human-scale delay) could get "session expired or
        # invalid" because that next request's own transaction didn't yet
        # see this insert. Manual sequential curl calls (with real-world
        # latency between them) never showed this; an atomic
        # bootstrap-then-fetch promise chain in the browser reproduced it
        # reliably. This session is the customer's ONLY handle on their
        # ordering context — every subsequent call depends on it existing
        # the instant it's returned, so it must be durably committed
        # before the response is, not just eventually consistent.
        frappe.db.commit()

    return raw_session_token, session


def _log_skipped_slide(error, session_name):
    # App log only: a busy floor would flood Error Log.
    frappe.logger("ury").warning(
        "guest session slide skipped: %s on URY Ordering Session %s", type(error).__name__, session_name
    )


def _refuse_session():
    frappe.throw(_("Ordering session expired or invalid. Please rescan the QR code."), URYGuestSessionInvalid)


def _resolve_session(session_token, *, refresh_activity=True):
    if not session_token:
        frappe.throw(_("Missing ordering session"), frappe.PermissionError)
    if not isinstance(session_token, str) or len(session_token) > 512:
        _refuse_session()

    token_hash = hashlib.sha256(session_token.encode()).hexdigest()
    session_name = frappe.db.get_value(
        "URY Ordering Session",
        {"token_hash": token_hash, "status": "Active"},
        "name",
    )
    if not session_name:
        _refuse_session()

    with _elevated():
        session = frappe.get_doc("URY Ordering Session", session_name)
        # Native table-QR only: switching the ordering profile off ends every
        # live guest session, and a session without an expiry is never valid.
        if not frappe.db.get_value("URY Self Ordering Profile", session.ordering_profile, "enabled"):
            _refuse_session()
        # No write: the refusal rolls the request back, so marking the row Expired never
        # persisted, and its FOR UPDATE re-read raised 1020 against a concurrent order.
        if not session.expires_at or session.expires_at < now_datetime():
            _refuse_session()
        if not refresh_activity:
            return session

        # Sliding idle expiry without a full save: save() re-reads the row FOR
        # UPDATE, and concurrent guest reads then fail with QueryDeadlockError
        # (ER_CHECKREAD under MariaDB innodb_snapshot_isolation).
        now = now_datetime()
        idle_minutes = frappe.db.get_value(
            "URY Self Ordering Profile", session.ordering_profile, "session_idle_timeout_minutes"
        ) or 30
        skip_window = min(SESSION_ACTIVITY_GRANULARITY, timedelta(minutes=idle_minutes) / 2)
        if session.last_activity and now - session.last_activity < skip_window:
            return session
        values = {"last_activity": now, "expires_at": add_to_date(now, minutes=idle_minutes)}
        frappe.db.savepoint(SESSION_SLIDE_SAVEPOINT)
        try:
            frappe.db.set_value("URY Ordering Session", session.name, values, update_modified=False)
        except frappe.QueryDeadlockError as error:
            # MariaDB has already aborted the whole transaction (1020/1213), so the
            # savepoint is gone. Every caller resolves the session before any write.
            frappe.db.rollback()
            _log_skipped_slide(error, session.name)
            return session
        except frappe.QueryTimeoutError as error:
            # 1205 rolls back only the statement; the savepoint survives.
            frappe.db.rollback(save_point=SESSION_SLIDE_SAVEPOINT)
            _log_skipped_slide(error, session.name)
            return session
        frappe.db.release_savepoint(SESSION_SLIDE_SAVEPOINT)
        session.update(values)

    return session


def _guest_retry():
    frappe.throw(_("URY_GUEST_RETRY: Another request is finishing. Please try again."), frappe.ValidationError)


# ---------------------------------------------------------------------------
# Bootstrap
# ---------------------------------------------------------------------------

def _tip_prompt(profile):
    from ury.ury.api.guest_tip import tip_presets
    from ury.ury_pos.approval_currency import currency_precision

    if getattr(profile, "enable_guest_tips", 0) not in (1, "1"):
        return None
    from ury.ury.hooks.ury_pos_tender import profile_accepts_guest_tips
    if not profile_accepts_guest_tips(profile.pos_profile):
        return None
    currency = frappe.db.get_value("POS Profile", profile.pos_profile, "currency")
    if not currency:
        company = frappe.db.get_value("Branch", profile.branch, "company")
        currency = frappe.db.get_value("Company", company, "default_currency")
    return {"currency": currency, "precision": currency_precision(currency, frappe.db),
            "presets": tip_presets(profile.guest_tip_presets)}


def _ordering_context_response(raw_session_token, source, profile, table, layout):
    """Shared response shape for every bootstrap-style entry point
    (get_ordering_context, assign_device_table) — never raw branch/table
    names the client didn't already have a right to see."""
    return {
        "session": raw_session_token,
        "source": source,
        "restaurant": profile.restaurant,
        # Compatibility field. Availability now derives scope from the
        # ordering profile's branch on the server, not this client context.
        "company": frappe.db.get_value("Branch", profile.branch, "company"),
        "table": table,
        # The table's URY Room (area), so a room reads "In-Room Dining · Room 103".
        "area": frappe.db.get_value("URY Table", table, "restaurant_room") if table else None,
        # "Mobile" for QR sessions (no device involved); otherwise the
        # provisioned URY Ordering Device's configured layout (Tablet /
        # Landscape Kiosk / Portrait Kiosk) — the frontend layout shell
        # selector uses this, never a client-guessed value.
        "layout": layout,
        "capabilities": {
            **({"tip_prompt": prompt} if (prompt := _tip_prompt(profile)) else {}),
            "product_detail_enabled": bool(profile.enable_product_detail_page),
            "show_item_images": bool(profile.show_item_images),
            "show_item_descriptions": bool(profile.show_item_descriptions),
            "item_notes_enabled": bool(profile.enable_item_notes),
            "request_bill_enabled": bool(profile.enable_request_bill) and bool(table),
            "customer_payment_enabled": bool(profile.enable_customer_payment),
            "payment_link_enabled": bool(profile.enable_payment_link),
            "pay_at_counter_enabled": bool(profile.enable_pay_at_counter),
            "add_to_running_table_enabled": bool(profile.allow_add_to_running_table),
            "feedback_enabled": bool(cint(getattr(profile, "enable_feedback", 0)))
            and bool(getattr(profile, "feedback_template", None))
            and frappe.get_meta("Quality Feedback").has_field(FEEDBACK_BILL_FIELD),
        },
        # Surfaced so the frontend's idle-reset timer (Phase 3) reads the
        # real per-profile value instead of hardcoding one — same field
        # _open_session()/_resolve_session() already use server-side to
        # expire the session itself, so the two can't drift.
        "session_idle_timeout_minutes": profile.session_idle_timeout_minutes or 30,
    }


@frappe.whitelist(allow_guest=True)
def get_ordering_context(token=None, device_id=None, device_credential=None):
    """Entry point for every customer-facing surface. Resolves a QR token
    or a device credential into a fresh ordering session and returns only
    customer-safe channel configuration — never raw branch/table names the
    client didn't already have a right to see."""

    layout = "Mobile"
    if token:
        profile, table, source = _verify_qr_token(token)
        device_name = None
    elif device_id and device_credential:
        profile, table, source, device_name, layout = _resolve_device(device_id, device_credential)
    else:
        frappe.throw(_("Missing ordering token or device credentials"), frappe.PermissionError)

    raw_session_token, session = _open_session(profile, source, table, device_name)

    return _ordering_context_response(raw_session_token, source, profile, table, layout)


@frappe.whitelist(allow_guest=True)
def assign_device_table(device_id, device_credential, staff_pin, table):
    """Bind a shared/portable tablet (`table_mode = "Selectable"`) to a
    table for the duration of a session. Used by `PortableTabletAssignment`
    when staff hand the tablet to a table — the tablet has no fixed table
    of its own, so a staff member authorizes the binding with a shared PIN
    rather than a full desk login on a customer-facing device.

    MVP note: `staff_pin` is one shared PIN per ordering profile (see
    `URY Self Ordering Profile.staff_pin`), not per-staff-member. A natural
    next iteration would link PINs to individual `Employee` records for
    per-staff attribution/audit — out of scope for this pass.
    """
    profile, existing_table, source, device_name, layout = _resolve_device(device_id, device_credential)

    table_mode = frappe.db.get_value("URY Ordering Device", device_name, "table_mode")
    if table_mode != "Selectable":
        frappe.throw(_("This device is not configured for table selection"), frappe.ValidationError)

    configured_pin = frappe.db.get_value("URY Self Ordering Profile", profile.name, "staff_pin")
    # Shared-secret equality check, not a password hash — acceptable for
    # this MVP (see class/module docstring conventions elsewhere in this
    # file for the same "don't over-engineer" bar). hmac.compare_digest
    # avoids trivial short-circuit timing leaks at negligible cost.
    if not configured_pin or not hmac.compare_digest(str(configured_pin), str(staff_pin or "")):
        frappe.throw(_("Incorrect staff PIN"), frappe.PermissionError)

    if not frappe.db.exists("URY Table", table):
        frappe.throw(_("Invalid table"), frappe.ValidationError)
    table_branch = frappe.db.get_value("URY Table", table, "branch")
    if table_branch != profile.branch:
        frappe.throw(_("Invalid table"), frappe.ValidationError)

    raw_session_token, session = _open_session(profile, source, table, device_name)

    return _ordering_context_response(raw_session_token, source, profile, table, layout)


# ---------------------------------------------------------------------------
# Menu / product (customer-safe DTOs)
# ---------------------------------------------------------------------------

def _customer_menu_with_availability(session):
    """Resolve both views from the verified session's branch, never its restaurant name."""
    branch = frappe.db.get_value("URY Self Ordering Profile", session.ordering_profile, "branch")
    menu = resolve_restaurant_menu(
        branch=branch, room=None, order_type="Dine In" if session.table else "Take Away", cashier=False,
    )
    company = frappe.db.get_value("Branch", branch, "company")
    policy = get_branch_stock_policy(branch, company)
    entries = _batch_availability([row["item"] for row in menu["items"]], branch, company, policy)
    guest_fields = ("item_code", "sellable", "available_qty", "reason_code")
    availability = {code: {field: row[field] for field in guest_fields} for code, row in entries.items()}
    return {**menu, "availability": availability}


@frappe.whitelist(allow_guest=True, methods=["POST"])
def get_customer_menu(session):
    session = _resolve_session(session)
    with _elevated():
        return _customer_menu_with_availability(session)


@frappe.whitelist(allow_guest=True, methods=["POST"])
def get_customer_menu_availability(session):
    session = _resolve_session(session, refresh_activity=False)
    _limit_guest_session("get_customer_menu_availability", session.name, (20, 60), namespace="availability")
    with _elevated():
        return _customer_menu_with_availability(session)["availability"]


@frappe.whitelist(allow_guest=True, methods=["POST"])
def get_customer_product(session, item_code):
    session = _resolve_session(session)
    profile = frappe.get_doc("URY Self Ordering Profile", session.ordering_profile)

    with _elevated():
        order_type = "Dine In" if session.table else "Take Away"
        branch = frappe.db.get_value("URY Self Ordering Profile", session.ordering_profile, "branch")
        menu = resolve_restaurant_menu(branch=branch, room=None, order_type=order_type, cashier=False)

        # U12: a guest session must only be able to fetch metadata for an
        # Item that's actually on its active menu -- not any arbitrary Item
        # in the system.
        menu_row = next((row for row in menu.get("items", []) if row.get("item") == item_code), None)
        if not menu_row:
            frappe.throw(_("Item not found"), frappe.DoesNotExistError)

        item = frappe.db.get_value(
            "Item", item_code,
            ["item_code", "item_name", "description", "image"],
            as_dict=True,
        )
        if not item:
            frappe.throw(_("Item not found"), frappe.DoesNotExistError)

        # Both `POS Item Variants` and `Item Add On` are child-table doctypes
        # whose only field is a Link to another Item (the variant/add-on is
        # itself a priced Item) — see ury/ury/doctype/{pos_item_variants,
        # item_add_on}/*.json. Resolve each linked item's own price rather
        # than trusting any client-supplied amount.
        price_list, customer = _guest_pricing(session, profile)
        variants = _linked_item_options("POS Item Variants", item_code, price_list, customer)
        addons = _linked_item_options("Item Add On", item_code, price_list, customer)

    return {
        "item_code": item.item_code,
        "item_name": item.item_name,
        "description": item.description if profile.show_item_descriptions else None,
        "image": item.image if profile.show_item_images else None,
        "modifier_groups": menu_row.get("modifier_groups") or [],
        "has_required_modifiers": bool(menu_row.get("has_required_modifiers")),
        "prompt_on_add": bool(menu_row.get("prompt_on_add")),
        "variants": variants,
        "addons": addons,
    }


def _guest_pricing(session, profile):
    """The price list and customer add_customer_items bills this guest with, read without creating anything.

    After the first order they are the guest invoice's own. Before it, the menu price list that
    _resolve_or_create_pos_invoice sets on a new guest invoice (the table's room-wise menu with a table, the
    order-type menu of the profile branch without one), and the profile's default customer that
    add_customer_items sets on it.
    """
    if session.invoice:
        invoice = frappe.get_doc("POS Invoice", session.invoice)
        return invoice.selling_price_list, invoice.customer or profile.default_customer
    if session.table:
        menu = get_restaurant_and_menu_name(session.table)[1]
    else:
        menu = get_menu_name("Take Away", branch=profile.branch)
    return frappe.db.get_value("Price List", {"restaurant_menu": menu, "enabled": 1}), profile.default_customer


def _linked_item_options(child_doctype, parent_item_code, invoice_price_list, customer=None):
    if not frappe.db.exists("DocType", child_doctype):
        return []

    rows = frappe.get_all(
        child_doctype,
        filters={"parenttype": "Item", "parent": parent_item_code},
        fields=["item"],
    )

    # The rate billing would charge today (price_items_for_invoice): one price determination for every channel.
    release_field, released = item_price_release_states() if invoice_price_list else (None, None)
    today = frappe.utils.getdate()
    options = []
    for row in rows:
        linked = frappe.db.get_value("Item", row.item, ["item_code", "item_name", "image"], as_dict=True)
        if not linked:
            continue
        price = None
        if invoice_price_list:
            item_price = price_valid_on(
                linked.item_code, invoice_price_list, today, release_field, released, customer=customer,
            )
            price = item_price.price_list_rate if item_price else None
        options.append({
            "item_code": linked.item_code,
            "item_name": linked.item_name,
            "image": linked.image,
            "rate": price,
        })
    return options


# ---------------------------------------------------------------------------
# Current order / append-only mutation
# ---------------------------------------------------------------------------

def _sanitize_invoice_for_customer(invoice):
    return {
        "invoice": invoice.name,
        "table": invoice.restaurant_table,
        "order_type": invoice.order_type,
        # No table-specific bill to hand a pickup customer, so the invoice
        # name itself doubles as their pickup reference — reusing the
        # existing invoice identity rather than minting a new field/value.
        "pickup_code": invoice.name,
        "items": [
            {
                "item_code": row.item_code,
                "item_name": (
                    frappe.db.get_value("Item", row.item_code, "item_name") or row.item_name or row.item_code
                    if not row.item_name or row.item_name == row.item_code
                    else row.item_name
                ),
                "qty": row.qty,
                # The native line comment has no guest provenance: it may
                # contain internal kitchen/staff instructions. Keep it on the
                # invoice/KOT, never in guest reads or append responses.
                "comment": None,
                "rate": row.rate,
                "amount": row.amount,
            }
            for row in invoice.items
        ],
        "grand_total": invoice.grand_total,
        "billed": bool(invoice.invoice_printed),
    }


@frappe.whitelist(allow_guest=True, methods=["POST"])
def get_customer_order(session):
    session = _resolve_session(session)
    if not session.invoice:
        return {"invoice": None, "pickup_code": None, "items": [], "grand_total": 0, "billed": False}

    with _elevated():
        invoice = frappe.get_doc("POS Invoice", session.invoice)

    return _sanitize_invoice_for_customer(invoice)


@frappe.whitelist(allow_guest=True)
def add_customer_items(session, items, tip=None):
    """Append-only customer order mutation. `items` is a list of
    {"item": <item_code>, "qty": <number>, "comment": <optional str>} —
    same shape sync_order()/price_items_for_invoice() already expect.

    Never trusts client-supplied price/tax/discount/warehouse/cost-center —
    price_items_for_invoice() re-derives price server-side from Item Price,
    exactly as it does for staff orders.
    """
    session = _resolve_session(session)
    profile = frappe.get_doc("URY Self Ordering Profile", session.ordering_profile)

    if not profile.enabled:
        frappe.throw(_("Ordering is currently unavailable"), frappe.ValidationError)
    if session.invoice and not profile.allow_add_to_running_table:
        frappe.throw(_("Adding further items to this order is not allowed"), frappe.ValidationError)

    # session.invoice is only set after THIS session has placed an order —
    # it's None on a session's very first call even when the table already
    # has an open invoice from staff (POS/Captain) or an earlier customer
    # session. Without this check, allow_add_to_running_table=False could
    # be silently bypassed by a customer's first request attaching to (and
    # mutating pos_profile/order_source on) an order they didn't start.
    if session.table and not session.invoice and not profile.allow_add_to_running_table:
        with _elevated():
            existing_invoice = frappe.get_all(
                "POS Invoice",
                filters={"docstatus": 0, "invoice_printed": 0},
                or_filters={
                    "restaurant_table": session.table,
                    "custom_merged_tables": ["like", f"%{session.table}%"],
                },
                limit=1,
            )
        if existing_invoice:
            frappe.throw(
                _("This table already has an order in progress. Please ask staff for assistance."),
                frappe.ValidationError,
            )

    if isinstance(items, str):
        items = json.loads(items)
    if not items or not isinstance(items, list):
        frappe.throw(_("No items provided"), frappe.ValidationError)
    if len(items) > MAX_ITEMS_PER_REQUEST:
        frappe.throw(_("Too many items in a single request"), frappe.ValidationError)

    with _elevated():
        menu_rows = {
            m.get("item"): m
            for m in resolve_restaurant_menu(
                branch=profile.branch,
                room=None,
                order_type="Dine In" if session.table else "Take Away",
                cashier=False,
            )["items"]
        }

    clean_items = []
    for raw in items:
        item_code = raw.get("item")
        qty = raw.get("qty")
        comment = (raw.get("comment") or "")[:MAX_COMMENT_LEN]

        if not item_code or item_code not in menu_rows:
            frappe.throw(_("Item {0} is not available on this menu").format(item_code), frappe.ValidationError)
        if not _catalog_gate(item_code):
            frappe.throw(_("This item is currently unavailable and cannot be added to the order."), frappe.ValidationError)
        try:
            qty = float(qty)
        except (TypeError, ValueError):
            qty = 0
        if not math.isfinite(qty) or qty <= 0:
            frappe.throw(_("Invalid quantity for item {0}").format(item_code), frappe.ValidationError)

        # The check line, KOT and guest view name the dish as staff lines do; never the client's text.
        item_name = frappe.db.get_value("Item", item_code, "item_name")
        parent_key = uuid4().hex
        clean_items.append({"item": item_code, "item_name": item_name, "qty": qty, "comment": comment,
                            "reservation_line_key": parent_key,
                            **{key: raw[key] for key in ("custom_modifiers_json", "custom_bundle_overrides_json") if raw.get(key)}})
        groups = {g["name"]: g for g in menu_rows[item_code].get("modifier_groups") or []}
        children = raw.get("modifier_children") or []
        if not isinstance(children, list) or len(clean_items) + len(children) > MAX_ITEMS_PER_REQUEST:
            frappe.throw(_("Too many items in a single request"), frappe.ValidationError)
        for choice in children:
            group = groups.get(choice.get("custom_modifier_group")) if isinstance(choice, dict) else None
            option = next((o for o in group["options"] if o["option_code"] == choice.get("custom_modifier_option")), None) if group else None
            if not option or option["price_mode"] not in ("Menu Item Price", "Combo Upcharge"):
                frappe.throw(_("[POS-MODIFIER-NOT-ALLOWED] Invalid modifier selection."), frappe.ValidationError)
            code = (option.get("upcharge_item") if option["price_mode"] == "Combo Upcharge" else None) or option.get("item")
            clean_items.append({"item": code, "item_name": option["label"], "qty": qty * (option.get("qty") or 1),
                                "custom_parent_line_key": parent_key, "custom_is_modifier": 1,
                                "custom_modifier_group": group["name"], "custom_modifier_option": option["option_code"],
                                "custom_modifier_prefix": choice.get("custom_modifier_prefix"), "reservation_line_key": uuid4().hex})

    order_type = "Dine In" if session.table else "Take Away"

    with _elevated():
        invoice, invoice_name = _resolve_or_create_pos_invoice(
            table=session.table, invoiceNo=session.invoice, order_type=order_type, is_payment=None,
            check_permission=False, override_branch=profile.branch,
        )

        # _resolve_or_create_pos_invoice() never sets restaurant_table on a
        # brand-new invoice — sync_order() does that itself after the call
        # (its own caller-side responsibility, same pattern here). Missing
        # this meant the SECOND add_customer_items() call for the same
        # table couldn't find the first call's invoice by name at all:
        # _resolve_or_create_pos_invoice's table-path query AND-combines an
        # exact `name` match with an OR-group requiring restaurant_table (or
        # custom_merged_tables) to equal the table — with restaurant_table
        # still null, that OR-group is false and the whole query returns
        # nothing, so a second invoice got created instead of the running
        # order being updated. Confirmed live: two separate invoices for
        # the same table/session instead of one.
        if session.table and not invoice.restaurant_table:
            invoice.restaurant_table = session.table

        # Same gap for order_type on the pickup (no-table) path:
        # _resolve_or_create_pos_invoice() only derives order_type from the
        # table's is_take_away flag in the table branch — the non-table
        # branch leaves it untouched, expecting the caller to set it
        # (sync_order() does `if order_type: invoice.order_type =
        # order_type` itself). Confirmed live: a pickup order's invoice had
        # an empty order_type instead of "Take Away" before this.
        if not session.table:
            invoice.order_type = order_type

        if not invoice.customer:
            if not profile.default_customer:
                frappe.throw(_("Self ordering profile has no default customer configured"), frappe.ValidationError)
            invoice.customer = profile.default_customer

        invoice.pos_profile = profile.pos_profile
        if not invoice_name and not getattr(invoice, "no_of_pax", None):
            invoice.no_of_pax = 1
        invoice.custom_order_source = session.source
        invoice.custom_ordering_session = session.name
        if session.device:
            invoice.custom_ordering_device = session.device

        menu = frappe.db.get_value("URY Menu", {"branch": invoice.branch}, "name")
        modifier_prices = {}
        if any(menu_rows.get(line["item"], {}).get("modifier_groups") or line.get("custom_is_modifier")
               or line.get("custom_modifiers_json") or line.get("custom_bundle_overrides_json") for line in clean_items):
            from ury.ury.api.ury_modifiers import validate_and_normalize_order_items

            clean_items, modifier_prices = validate_and_normalize_order_items(
                clean_items, [], menu, invoice.selling_price_list, invoice.branch, invoice.company,
                posting_date=invoice_pricing_date(invoice), customer=invoice.customer, currency_precision=None,
            )
            for line in clean_items:
                if line.get("custom_is_modifier") and line["reservation_line_key"] not in modifier_prices:
                    frappe.throw(_("[POS-MODIFIER-NOT-ALLOWED] Invalid modifier selection."), frappe.ValidationError)
        past_kitchen = _kitchen_snapshot(invoice.items)
        past_item = [dict(item_code=row.item_code, qty=row.qty, comments=row.get("comment") or "",
                          reservation_line_key=row.get("reservation_line_key")) for row in invoice.items]
        apply_count_delta(invoice.branch, past_item, past_item + clean_items, invoice=invoice)

        # Mirror sync_order()'s reservation gate (ury_order.py ~L1644) so a
        # self-order cannot silently save/KOT an item whose production
        # config is PLAN_EXHAUSTED / FG_OUT_OF_STOCK / NOT_PRODUCED /
        # DEPARTMENT_DISABLED. `clean_items` already carries the same
        # {"item": ..., "qty": ...} shape sync_order() passes as
        # accepted_items, and `past_item` the same {"item_code": ...}
        # shape it passes as previous_items, so this call reuses the exact
        # same reconciliation/pre-flight path staff POS orders go through.
        # reconcile_order_reservations() raises a clean frappe.throw(...,
        # frappe.ValidationError) naming the item and reason on rejection
        # (see _check_line_availability / the rejections block in
        # ury_order_reservation_service.py) -- no raw traceback reaches the
        # customer, consistent with this module's other ValidationError
        # throws.
        _self_order_company = invoice.company or frappe.db.get_value("Branch", invoice.branch, "company")
        if get_branch_stock_policy(branch=invoice.branch, company=_self_order_company).reservation_control_enabled:
            reconcile_order_reservations(
                order_ref=_ensure_invoice_reservation_ref(invoice),
                previous_items=past_item,
                accepted_items=past_item + clean_items,
                branch=invoice.branch,
                company=_self_order_company,
                actor=frappe.session.user,
            )

        priced_items = price_items_for_invoice(
            clean_items, invoice.selling_price_list, profile.pos_profile, invoice.branch, menu,
            posting_date=invoice_pricing_date(invoice), customer=invoice.customer,
            **({"price_overrides": modifier_prices} if modifier_prices else {}),
        )
        if tip is not None:
            from decimal import Decimal
            from ury.ury.api.guest_tip import guest_tip_amount
            from ury.ury_pos.approval_currency import currency_precision

            prompt = _tip_prompt(profile)
            if not prompt:
                frappe.throw(_("Guest tipping is disabled."), frappe.ValidationError)
            subtotal = sum(Decimal(str(row["rate"])) * Decimal(str(row["qty"])) for row in priced_items)
            precision = currency_precision(invoice.currency or prompt["currency"], frappe.db)
            try:
                addition = guest_tip_amount(tip, subtotal, precision)
            except ValueError:
                frappe.throw(_("Enter a tip between zero and the order subtotal."), frappe.ValidationError)
            invoice.custom_charged_tip = float(Decimal(str(invoice.get("custom_charged_tip") or 0)) + addition)

        for item_dict in priced_items:
            invoice.append("items", item_dict)

        if invoice.invoice_created == 0:
            posprofile = frappe.get_doc("POS Profile", profile.pos_profile)
            default_mode = posprofile.payments[0].mode_of_payment if posprofile.payments else None
            if not default_mode:
                frappe.throw(_("POS Profile has no mode of payment configured"), frappe.ValidationError)
            invoice.append("payments", dict(mode_of_payment=default_mode, amount=0, custom_tender_received=0))
            invoice.invoice_created = 1

        try:
            invoice.save(ignore_permissions=True)
        except (frappe.QueryDeadlockError, frappe.QueryTimeoutError):
            _guest_retry()
        except Exception as e:
            frappe.throw(_("Error while placing order: {0}").format(e))

        if not session.invoice:
            session.invoice = invoice.name
            session.save(ignore_permissions=True)

        if invoice.invoice_printed == 0 and invoice.restaurant_table:
            frappe.db.set_value(
                "URY Table", invoice.restaurant_table,
                {"occupied": 1, "latest_invoice_time": invoice.creation},
            )

        message_count = len(getattr(frappe.local, "message_log", None) or [])
        try:
            # Pass the complete post-append state, preserving each note;
            # passing only the new rows would cancel existing dishes.
            kot_execute(invoice.name, invoice.customer, invoice.restaurant_table,
                        _kitchen_snapshot(invoice.items), past_kitchen, None)
        except Exception as e:
            # Same class of bug as sa-post-373-review-fixes Blocker 2 in
            # sync_order(): swallowing this exception let a QR self-order be
            # fully accepted (invoice saved, customer sees confirmation)
            # while the kitchen silently never received one or more items.
            # Log for diagnostics, then re-raise so the whole confirm
            # request -- including the invoice.save() above -- rolls back.
            frappe.log_error(f"Self-order KOT creation failed: {e}", "KOT Error")
            # Frappe also sends queued msgprint/throw messages in the response.
            message_log = getattr(frappe.local, "message_log", None)
            if message_log is not None:
                del message_log[message_count:]
            if getattr(e, "reason_code", None):
                from ury.ury.api.ury_kot_routing import routing_guest_message

                frappe.throw(routing_guest_message())
            frappe.throw(_("Failed to create kitchen order ticket(s) for this order. Please ask a member of staff."))

    return _sanitize_invoice_for_customer(invoice)


# ---------------------------------------------------------------------------
# Request bill
# ---------------------------------------------------------------------------
# Guest service-request refusal keys (append-only, ValidationError):
# GUEST-BILL-DISABLED, GUEST-ASSISTANCE-DISABLED, GUEST-NO-ACTIVE-ORDER.

@frappe.whitelist(allow_guest=True, methods=["POST"])
@rate_limit(limit=5, seconds=60)
def request_bill(session):
    session = _resolve_session(session)
    profile = frappe.get_doc("URY Self Ordering Profile", session.ordering_profile)

    if not profile.enable_request_bill:
        frappe.throw(coded_message("GUEST-BILL-DISABLED", _("Requesting the bill is not enabled")), frappe.ValidationError)
    if not session.table or not session.invoice:
        frappe.throw(coded_message("GUEST-NO-ACTIVE-ORDER", _("No active order for this table")), frappe.ValidationError)

    with _elevated():
        existing = frappe.db.exists(
            "URY Service Request",
            # Only an Open request suppresses a new one; after staff acknowledge, a new tap alerts again.
            {"table": session.table, "invoice": session.invoice, "request_type": "Bill", "status": "Open"},
        )
        if existing:
            return {"status": "Already Requested", "request": existing}

        req = frappe.get_doc({
            "doctype": "URY Service Request",
            "request_type": "Bill",
            "table": session.table,
            "invoice": session.invoice,
            "session": session.name,
            "status": "Open",
            "requested_at": now_datetime(),
        })
        req.insert(ignore_permissions=True)

    return {"status": "Requested", "request": req.name}


@frappe.whitelist(allow_guest=True, methods=["POST"])
@rate_limit(limit=5, seconds=60)
def request_assistance(session):
    session = _resolve_session(session)
    profile = frappe.get_doc("URY Self Ordering Profile", session.ordering_profile)

    if not profile.enable_request_bill:
        frappe.throw(coded_message("GUEST-ASSISTANCE-DISABLED", _("Requesting staff assistance is not enabled")), frappe.ValidationError)
    if not session.table or not session.invoice:
        frappe.throw(coded_message("GUEST-NO-ACTIVE-ORDER", _("No active order for this table")), frappe.ValidationError)

    with _elevated():
        existing = frappe.db.exists(
            "URY Service Request",
            # One Open call per table, whichever guest session or check raised it. An
            # Acknowledged call does not count: calling again must alert staff again.
            {"table": session.table, "request_type": "Assistance", "status": "Open"},
        )
        if existing:
            return {"status": "Already Requested", "request": existing}

        req = frappe.get_doc({
            "doctype": "URY Service Request",
            "request_type": "Assistance",
            "table": session.table,
            "invoice": session.invoice,
            "session": session.name,
            "status": "Open",
            "requested_at": now_datetime(),
        })
        req.insert(ignore_permissions=True)

    return {"status": "Requested", "request": req.name}


# ---------------------------------------------------------------------------
# Status
# ---------------------------------------------------------------------------

@frappe.whitelist(allow_guest=True, methods=["POST"])
def get_order_status(session):
    session = _resolve_session(session)
    result = {"session_status": session.status, "invoice": session.invoice}

    if session.invoice:
        with _elevated():
            invoice_fields = frappe.db.get_value(
                "POS Invoice", session.invoice, ["docstatus", "invoice_printed"], as_dict=True,
            )
            open_requests = frappe.get_all(
                "URY Service Request",
                filters={"invoice": session.invoice, "status": ["!=", "Resolved"]},
                fields=["name", "request_type", "status"],
            )
        result["billed"] = bool(invoice_fields and invoice_fields.invoice_printed)
        result["submitted"] = bool(invoice_fields and invoice_fields.docstatus == 1)
        result["open_requests"] = open_requests

    return result


# ---------------------------------------------------------------------------
# Payment (Phase 6)
#
# Reuses ERPNext's own Payment Request doctype/flow rather than building a
# parallel payments implementation — "POS Invoice" is already in its
# ALLOWED_DOCTYPES_FOR_PAYMENT_REQUEST list. A gateway-redirect checkout and
# a shareable/QR "payment link" are the SAME Payment Request underneath;
# they only differ in how the frontend presents payment_url (auto-redirect
# vs. copyable/QR link) — no need for two backend code paths.
#
# The gateway verifies payment; the Phone request becoming Paid does not
# submit the POS Invoice. The cashier settles through URY make_invoice,
# selecting the same gateway mode. No provider webhook logic belongs here.
# ---------------------------------------------------------------------------

_CLOSED_REQUEST_STATUSES = [
    "Paid",
    "Partially Paid",
    "Partially Refunded",
    "Cancelled",
    "Failed",
    "Expired",
    "Refunded",
]
_LIVE_PHONE_PAID_STATUSES = ["Paid", "Partially Paid", "Partially Refunded"]
# (requests, seconds) per ordering session; guests at one venue share an IP.
_PAYMENT_REQUEST_LIMIT = (10, 600)
_PAYMENT_STATUS_LIMIT = (60, 600)


def _limit_guest_session(endpoint, session_name, limit, *, namespace):
    """Charge the native limiter on the verified session ID, not its bearer token."""
    if not frappe.request:
        return
    original_form = frappe.local.form_dict
    try:
        # A guest-supplied budget key in the request is replaced, never trusted.
        frappe.local.form_dict = frappe._dict(original_form)
        key = f"_ury_{namespace}_budget"
        frappe.form_dict[key] = f"{namespace}:{session_name}"
        rate_limit(
            key=key, limit=limit[0], seconds=limit[1], ip_based=False,
            endpoint=f"ury.ury.api.self_ordering.{endpoint}",
        )(lambda: None)()
    finally:
        frappe.local.form_dict = original_form


def _retry_on_lock_conflict(fn):
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except (frappe.QueryDeadlockError, frappe.QueryTimeoutError):
            _guest_retry()

    return wrapper


def _payment_url(pr):
    """Ask the gateway for the checkout link (create path only) and keep it on
    the native Payment Request field, so a status poll never calls the gateway."""
    try:
        url = pr.get_payment_url()
    except Exception as e:
        # The Payment Request is real; only the gateway link is unavailable.
        frappe.log_error(f"Payment Request has no payment URL available: {e}", "Self-Order Payment")
        return None
    if url and url != pr.get("payment_url"):
        pr.db_set("payment_url", url, update_modified=False)
    return url


def _refuse_unconfigured_payment(pos_profile_name):
    frappe.log_error(
        title=coded_message("PAYMENT-NOT-CONFIGURED", "Guest phone payment is not configured"),
        message=(
            "Add a Phone mode of payment to this POS Profile whose account has a "
            "Phone Payment Gateway Account for the invoice company."
        ),
        reference_doctype="POS Profile",
        reference_name=pos_profile_name,
        # The refusal rolls the request back; a deferred log survives it.
        defer_insert=True,
    )
    frappe.throw(
        coded_message(
            "PAYMENT-NOT-CONFIGURED",
            _("Online payment isn't set up for this restaurant yet. Please pay at the counter."),
        ),
        frappe.ValidationError,
    )


def _phone_gateway(pos_profile_name, company):
    """The POS Profile's Phone mode whose account has a Phone Payment Gateway
    Account; a company default gateway only breaks ties."""
    pos_profile = frappe.get_cached_doc("POS Profile", pos_profile_name)
    gateway_account = mode_of_payment = payment_account = None
    for profile_payment in pos_profile.payments:
        row_mode = profile_payment.mode_of_payment
        if frappe.db.get_value("Mode of Payment", row_mode, "type") != "Phone":
            continue
        row_account = frappe.db.get_value(
            "Mode of Payment Account",
            {"parent": row_mode, "company": company},
            "default_account",
        )
        row_gateway = row_account and frappe.db.get_value(
            "Payment Gateway Account",
            {"company": company, "payment_account": row_account, "payment_channel": "Phone"},
            ["name", "payment_account", "is_default"],
            as_dict=True,
            order_by="is_default desc",
        )
        if row_gateway and (not gateway_account or (row_gateway.is_default and not gateway_account.is_default)):
            gateway_account, mode_of_payment, payment_account = row_gateway, row_mode, row_account
    return gateway_account, mode_of_payment, payment_account


@frappe.whitelist(allow_guest=True)
@_retry_on_lock_conflict
def create_payment_request(session):
    session = _resolve_session(session)
    _limit_guest_session("create_payment_request", session.name, _PAYMENT_REQUEST_LIMIT, namespace="payment")
    profile = frappe.get_doc("URY Self Ordering Profile", session.ordering_profile)

    if not (profile.enable_customer_payment or profile.enable_payment_link):
        frappe.throw(coded_message("PAYMENT-DISABLED", _("Online payment is not enabled")), frappe.ValidationError)
    if not session.invoice:
        frappe.throw(coded_message("PAYMENT-NO-ORDER", _("No active order for this session")), frappe.ValidationError)

    with _elevated():
        from erpnext.accounts.doctype.payment_request.payment_request import make_payment_request

        # Serialises a double tap on the check before any request is read or made.
        invoice = frappe.get_doc("POS Invoice", session.invoice, for_update=True)
        if invoice.docstatus == 1:
            frappe.throw(coded_message("PAYMENT-SETTLED", _("This order is already settled")), frappe.ValidationError)

        # ERPNext v16 get_amount() for a POS Invoice reads only the Phone
        # payment row whose account matches the gateway's payment account.
        gateway_account, mode_of_payment, payment_account = _phone_gateway(
            profile.pos_profile, invoice.company
        )
        if not mode_of_payment:
            _refuse_unconfigured_payment(profile.pos_profile)

        # ERPNext populates outstanding_amount only when submitting POS
        # invoices; an unpaid draft normally still has zero in that field.
        outstanding_amount = (
            invoice.get("outstanding_amount")
            or invoice.get("rounded_total")
            or invoice.get("grand_total")
        )

        request_filters = {
            "reference_doctype": "POS Invoice",
            "reference_name": invoice.name,
            "docstatus": 1,
        }
        paid_requests = frappe.get_all(
            "Payment Request",
            filters={
                **request_filters,
                "payment_channel": "Phone",
                "payment_request_type": "Inward",
                "company": invoice.company,
                "currency": invoice.currency,
                "status": ["in", _LIVE_PHONE_PAID_STATUSES],
            },
            fields=[
                "name",
                "currency",
                "grand_total",
                "outstanding_amount",
                "status",
                "payment_gateway_account",
                "mode_of_payment",
            ],
            order_by="creation desc",
        )
        paid_amount = flt(sum(max(0.0, flt(p.grand_total) - flt(p.outstanding_amount)) for p in paid_requests))
        remaining_amount = flt(flt(outstanding_amount) - paid_amount, invoice.precision("grand_total"))
        partially_paid_open = any(
            p.status == "Partially Paid" and flt(p.outstanding_amount) > 0 for p in paid_requests
        )
        requested_by_paid = flt(sum(flt(p.grand_total) for p in paid_requests))
        # Once a check has a confirmed Phone payment on a gateway, changing the
        # company/profile default gateway must never open a second gateway request.
        different_gateway = any(
            (
                p.get("payment_gateway_account")
                and p.get("payment_gateway_account") != gateway_account.name
            )
            or (p.get("mode_of_payment") and p.get("mode_of_payment") != mode_of_payment)
            for p in paid_requests
        )
        if paid_requests and (
            remaining_amount <= 0
            or different_gateway
            or (partially_paid_open and flt(outstanding_amount) <= requested_by_paid)
        ):
            return {
                "payment_request": paid_requests[0].name,
                "amount": paid_amount,
                "currency": paid_requests[0].currency,
                "payment_url": None,
                "status": paid_requests[0].status,
                "paid_amount": paid_amount,
                "remaining_amount": max(0, remaining_amount),
            }

        # Re-tap: return the request already open for this exact amount.
        existing = frappe.db.get_value(
            "Payment Request",
            {
                **request_filters,
                "payment_gateway_account": gateway_account.name,
                "grand_total": remaining_amount,
                "status": ["not in", _CLOSED_REQUEST_STATUSES],
            },
            "name",
            order_by="creation desc",
        )
        if existing:
            pr = frappe.get_doc("Payment Request", existing)
            return _payment_request_response(pr, _payment_url(pr), paid_amount, remaining_amount)

        # A stale unpaid guest link is replaced only if its checkout never
        # started (no Integration Request). Any checkout, even one marked
        # Failed, may still be paid at the provider, so keep its link; the
        # gateway app cancels requests that truly failed or expired, and the
        # next tap then creates a new one. Requests made elsewhere (e.g. a
        # cashier) are never cancelled here.
        busy = coded_message(
            "PAYMENT-IN-PROGRESS",
            _("A payment for this order is already in progress. Please ask staff for help."),
        )
        open_requests = frappe.get_all(
            "Payment Request",
            filters={**request_filters, "status": ["not in", _CLOSED_REQUEST_STATUSES]},
            fields=["name", "owner", "payment_gateway_account", "payment_channel", "payment_request_type"],
            order_by="creation desc",
        )
        for open_request in open_requests:
            # The guest path creates requests while elevated to Administrator.
            if (
                open_request.owner != "Administrator"
                or open_request.payment_gateway_account != gateway_account.name
                or open_request.payment_channel != "Phone"
                or open_request.payment_request_type != "Inward"
            ):
                frappe.throw(busy, frappe.ValidationError)
            checkout = set(frappe.get_all(
                "Integration Request",
                filters={"reference_doctype": "Payment Request", "reference_docname": open_request.name},
                pluck="status",
            ))
            if checkout & {"Authorized", "Completed"}:
                frappe.throw(busy, frappe.ValidationError)
            if checkout:
                pr = frappe.get_doc("Payment Request", open_request.name)
                return _payment_request_response(pr, _payment_url(pr), paid_amount, remaining_amount)
        for open_request in open_requests:
            pr = frappe.get_doc("Payment Request", open_request.name)
            pr.flags.ignore_permissions = True
            pr.cancel()

        phone_payment = next(
            (
                payment
                for payment in invoice.payments
                if payment.mode_of_payment == mode_of_payment
                and cint(payment.get("custom_tender_received")) != 1
            ),
            None,
        )
        if not phone_payment:
            phone_payment = invoice.append("payments", {})
        phone_payment.mode_of_payment = mode_of_payment
        phone_payment.account = payment_account
        phone_payment.type = "Phone"
        phone_payment.amount = remaining_amount
        # Provisional request row only — money is NOT received until the gateway confirms Paid.
        phone_payment.custom_tender_received = 0
        # ERPNext v16 get_amount() stops at the FIRST Phone row matching payment_account.
        # Keep this provisional row first so a grown check after a Paid PR requests the
        # remaining balance without altering earlier received rows.
        if len(invoice.payments) > 1 and invoice.payments[0] is not phone_payment:
            invoice.payments.remove(phone_payment)
            invoice.payments.insert(0, phone_payment)
            for idx, row in enumerate(invoice.payments, start=1):
                row.idx = idx
        invoice.save(ignore_permissions=True)

        # make_payment_request() derives its own amount from the reference
        # doc server-side (get_amount()); the client never supplies one.
        # Configuration is refused above, so any error here is real and is
        # not relabelled. No order_type: "Shopping Cart" would redirect the
        # JSON response in v16.
        pr = make_payment_request(
            dt="POS Invoice",
            dn=invoice.name,
            submit_doc=1,
            mute_email=1,
            payment_gateway_account=gateway_account.name,
            mode_of_payment=mode_of_payment,
            return_doc=1,
        )
        payment_url = _payment_url(pr)

    return _payment_request_response(pr, payment_url, paid_amount, remaining_amount)


def _payment_request_response(pr, payment_url, paid_amount, remaining_amount):
    return {
        "payment_request": pr.name,
        "amount": pr.grand_total,
        "currency": pr.currency,
        "payment_url": payment_url,
        "status": pr.status,
        "paid_amount": paid_amount,
        # The check balance; after growth it can exceed a kept request.
        "remaining_amount": max(0, remaining_amount),
    }


def _is_inward_phone_pos_payment_request(doc):
    return (
        doc.get("reference_doctype") == "POS Invoice"
        and bool(doc.get("reference_name"))
        and doc.get("payment_channel") == "Phone"
        and doc.get("payment_request_type") == "Inward"
    )


def _is_really_paid_phone_payment_request(doc):
    return (
        cint(doc.get("docstatus")) == 1
        and doc.get("status") in _LIVE_PHONE_PAID_STATUSES
        and (flt(doc.get("grand_total")) - flt(doc.get("outstanding_amount"))) > 0
    )


def _late_phone_refund_recipients():
    """Return enabled manager user ids to alert when a late phone payment requires refund."""
    role_users = frappe.get_all(
        "Has Role",
        filters={
            "role": ["in", ["URY Manager", "Accounts Manager", "System Manager"]],
            "parenttype": "User",
        },
        pluck="parent",
    )
    candidates = [u for u in (role_users or []) if u and u != "Guest"]
    if candidates:
        enabled = frappe.get_all(
            "User",
            filters={"name": ["in", list(dict.fromkeys(candidates))], "enabled": 1},
            pluck="name",
        )
        if enabled:
            return list(dict.fromkeys(enabled))
    return ["Administrator"]


def _alert_managers_late_phone_refund(doc, invoice, pe_name, paid_amount, reason):
    currency = doc.get("currency") or invoice.get("currency") or ""
    subject = _(
        "Refund required: late phone payment {0} ({1} {2}) after check {3}"
    ).format(doc.name, paid_amount, currency, invoice.name).strip()
    description = _(
        "Late phone payment of {0} {1} arrived on Payment Request {2} ({3}) for check {4}. "
        "The check was not altered; the receipt has been recorded as unapplied Payment Entry {5}. "
        "Please review and issue a refund to the guest."
    ).format(paid_amount, currency, doc.name, reason, invoice.name, pe_name)

    for user in _late_phone_refund_recipients():
        if not frappe.db.exists(
            "ToDo",
            {
                "reference_type": "Payment Entry",
                "reference_name": pe_name,
                "allocated_to": user,
                "status": "Open",
            },
        ):
            todo = frappe.new_doc("ToDo")
            todo.allocated_to = user
            todo.reference_type = "Payment Entry"
            todo.reference_name = pe_name
            todo.priority = "High"
            todo.status = "Open"
            todo.description = description
            todo.insert(ignore_permissions=True)

        if not frappe.db.exists(
            "Notification Log",
            {
                "document_type": "Payment Entry",
                "document_name": pe_name,
                "for_user": user,
            },
        ):
            note = frappe.new_doc("Notification Log")
            note.for_user = user
            note.type = "Alert"
            note.document_type = "Payment Entry"
            note.document_name = pe_name
            note.subject = subject
            note.source_doctype = "POS Invoice"
            note.source_name = invoice.name
            note.email_content = description
            note.insert(ignore_permissions=True)


def _posting_date():
    """Return today's date string without requiring `nowdate` at module import time."""
    nowdate_fn = getattr(getattr(frappe, "utils", None), "nowdate", None)
    if callable(nowdate_fn):
        return nowdate_fn()
    return now_datetime().date().isoformat()


def _record_unapplied_late_phone_receipt(doc, invoice, paid_amount, reason):
    """Record a late confirmed phone payment as an idempotent unapplied Payment Entry
    (advance receipt with empty references) and raise a manager refund alert, without
    mutating the already-settled or closed POS Invoice."""
    existing_pe = frappe.db.exists(
        "Payment Entry",
        {"reference_no": doc.name, "docstatus": ["!=", 2]},
    )
    if existing_pe:
        pe_name = existing_pe if isinstance(existing_pe, str) else doc.name
        _alert_managers_late_phone_refund(doc, invoice, pe_name, paid_amount, reason)
        return pe_name

    company = doc.get("company") or invoice.get("company")
    paid_from = invoice.get("debit_to")
    paid_to = doc.get("payment_account")
    paid_from_currency = (
        invoice.get("party_account_currency")
        or (paid_from and frappe.db.get_value("Account", paid_from, "account_currency"))
        or doc.get("currency")
        or invoice.get("currency")
    )
    paid_to_currency = (
        (paid_to and frappe.db.get_value("Account", paid_to, "account_currency"))
        or doc.get("currency")
        or invoice.get("currency")
    )

    posting_date = _posting_date()
    pe = frappe.new_doc("Payment Entry")
    pe.payment_type = "Receive"
    pe.posting_date = posting_date
    pe.company = company
    pe.mode_of_payment = doc.get("mode_of_payment")
    pe.party_type = "Customer"
    pe.party = doc.get("party") or invoice.get("customer")
    pe.party_name = doc.get("party_name") or invoice.get("customer_name")
    pe.paid_from = paid_from
    pe.paid_to = paid_to
    pe.paid_from_account_currency = paid_from_currency
    pe.paid_to_account_currency = paid_to_currency
    pe.paid_amount = paid_amount
    pe.received_amount = paid_amount
    pe.source_exchange_rate = 1
    pe.target_exchange_rate = 1
    pe.reference_no = doc.name
    pe.reference_date = posting_date
    if doc.get("cost_center") or invoice.get("cost_center"):
        pe.cost_center = doc.get("cost_center") or invoice.get("cost_center")
    if doc.get("project") or invoice.get("project"):
        pe.project = doc.get("project") or invoice.get("project")
    pe.remarks = _(
        "Unapplied late phone payment from Payment Request {0} ({1}) for check {2}. Refund required."
    ).format(doc.name, reason, invoice.name)
    if (
        paid_from_currency
        and paid_to_currency
        and paid_from_currency != paid_to_currency
        and callable(getattr(pe, "set_exchange_rate", None))
    ):
        pe.set_exchange_rate()
    pe.insert(ignore_permissions=True)
    pe.submit()

    _alert_managers_late_phone_refund(doc, invoice, pe.name, paid_amount, reason)
    return pe.name


def mark_phone_payment_received(doc, method=None, status=None):
    """Mark a draft POS Invoice's Phone payment row as received when its Payment Request
    reaches Paid/Partially Paid/Partially Refunded via a confirmed gateway callback
    (on_payment_authorized).

    Late callbacks that arrive after the check was already settled/closed, or after the
    Payment Request was cancelled, leave the check untouched and record an idempotent
    unapplied Payment Entry with a manager alert to refund so real money is never lost
    or double-settled.
    """
    if not _is_inward_phone_pos_payment_request(doc):
        return

    paid_amount = flt(doc.get("grand_total")) - flt(doc.get("outstanding_amount"))

    # Late authorization on a cancelled Payment Request: real money arrived, so never
    # attach it to the check (which may already have another PR or Cash), and never drop it.
    if (
        cint(doc.get("docstatus")) == 2
        and status in ("Authorized", "Completed")
        and doc.get("status") in _LIVE_PHONE_PAID_STATUSES
        and paid_amount > 0
    ):
        if not doc.get("mode_of_payment"):
            return
        with _elevated():
            invoice = frappe.get_doc("POS Invoice", doc.reference_name, for_update=True)
            _record_unapplied_late_phone_receipt(
                doc, invoice, paid_amount, reason="cancelled payment request"
            )
        return

    if not _is_really_paid_phone_payment_request(doc):
        if (
            cint(doc.get("docstatus")) == 2
            or doc.get("status") in ("Cancelled", "Failed", "Expired", "Refunded", "Partially Refunded")
            or status in ("Cancelled", "Failed", "Expired", "Refunded")
        ):
            clear_phone_payment_received(doc, method)
        return

    mode_of_payment = doc.get("mode_of_payment")
    if not mode_of_payment:
        return

    with _elevated():
        invoice = frappe.get_doc("POS Invoice", doc.reference_name, for_update=True)
        if cint(invoice.docstatus) != 0:
            _record_unapplied_late_phone_receipt(
                doc, invoice, paid_amount, reason="already settled or closed check"
            )
            return

        payments = invoice.payments or []
        other_received = sum(
            flt(p.get("amount"))
            for p in payments
            if cint(p.get("custom_tender_received")) == 1
            and (p.get("reference_no") or "").strip() != doc.name
        )
        if other_received > 0:
            raw_total = invoice.get("rounded_total") or invoice.get("grand_total")
            check_total = flt(raw_total) if isinstance(raw_total, (int, float)) else 0.0
            if check_total > 0 and other_received >= check_total:
                _record_unapplied_late_phone_receipt(
                    doc, invoice, paid_amount, reason="check already covered by received tenders"
                )
                return

        row = next(
            (
                p for p in payments
                if (p.get("reference_no") or "").strip() == doc.name
            ),
            None,
        )
        if row is None:
            row = next(
                (
                    p for p in payments
                    if p.get("mode_of_payment") == mode_of_payment
                    and not (p.get("reference_no") or "").strip()
                    and cint(p.get("custom_tender_received")) != 1
                ),
                None,
            )
        if row is None:
            row = invoice.append("payments", {})

        row.mode_of_payment = mode_of_payment
        if doc.get("payment_account"):
            row.account = doc.payment_account
        row.type = "Phone"
        row.amount = paid_amount
        row.reference_no = doc.name
        row.custom_tender_received = 1

        if callable(getattr(invoice, "set_paid_amount", None)):
            invoice.set_paid_amount()
        if callable(getattr(invoice, "set_outstanding_amount", None)):
            invoice.set_outstanding_amount()

        prev_flag = getattr(frappe.flags, "ury_server_tender_received", False)
        frappe.flags.ury_server_tender_received = True
        try:
            invoice.save(ignore_permissions=True)
        finally:
            frappe.flags.ury_server_tender_received = prev_flag


def clear_phone_payment_received(doc, method=None):
    """Clear custom_tender_received on a draft POS Invoice when its linked Phone Payment
    Request is cancelled, failed, expired, or refunded. Never clears a request that is
    genuinely Paid, Partially Paid, or Partially Refunded with live paid > 0."""
    if not _is_inward_phone_pos_payment_request(doc):
        return
    if _is_really_paid_phone_payment_request(doc):
        return

    with _elevated():
        invoice = frappe.get_doc("POS Invoice", doc.reference_name, for_update=True)
        if cint(invoice.docstatus) != 0:
            return

        changed = False
        for row in invoice.payments or []:
            if (row.get("reference_no") or "").strip() != doc.name:
                continue
            if cint(row.get("custom_tender_received")) == 1 or flt(row.get("amount")) > 0:
                row.custom_tender_received = 0
                row.amount = 0
                row.reference_no = ""
                changed = True

        if not changed:
            return

        if callable(getattr(invoice, "set_paid_amount", None)):
            invoice.set_paid_amount()
        if callable(getattr(invoice, "set_outstanding_amount", None)):
            invoice.set_outstanding_amount()

        prev_flag = getattr(frappe.flags, "ury_server_tender_received", False)
        frappe.flags.ury_server_tender_received = True
        try:
            invoice.save(ignore_permissions=True)
        finally:
            frappe.flags.ury_server_tender_received = prev_flag


def sync_phone_payment_received(doc, method=None):
    """Keep draft POS Invoice Phone payment state in sync on Payment Request updates after submit."""
    if not _is_inward_phone_pos_payment_request(doc):
        return
    if _is_really_paid_phone_payment_request(doc):
        mark_phone_payment_received(doc, method)
    elif cint(doc.get("docstatus")) == 2 or doc.get("status") in (
        "Cancelled",
        "Failed",
        "Expired",
        "Refunded",
        "Partially Refunded",
    ):
        clear_phone_payment_received(doc, method)


@frappe.whitelist(allow_guest=True, methods=["POST"])
def get_payment_status(session):
    session = _resolve_session(session)
    _limit_guest_session("get_payment_status", session.name, _PAYMENT_STATUS_LIMIT, namespace="payment")
    if not session.invoice:
        return {"status": None}

    with _elevated():
        pr = frappe.db.get_value(
            "Payment Request",
            {"reference_doctype": "POS Invoice", "reference_name": session.invoice},
            ["name", "status", "grand_total", "payment_url"],
            as_dict=True,
            order_by="creation desc",
        )
        # A poll is a read: it returns the link the create path stored.
        payment_url = pr.payment_url if pr and pr.status not in _CLOSED_REQUEST_STATUSES else None

    if not pr:
        return {"status": None}
    return {
        "payment_request": pr.name,
        "status": pr.status,
        "amount": pr.grand_total,
        "payment_url": payment_url,
    }


# ---------------------------------------------------------------------------
# Communication provider (Phase 6.5) — extensible, not hardcoded to any one
# channel. No messaging integration (WhatsApp/SMS/email) is installed in
# this app today, so the default provider only logs; a future installed
# app/plugin can register a real one instead of this module hardcoding it.
# ---------------------------------------------------------------------------

def _default_communication_provider(recipient, message):
    frappe.log_error(f"[self-ordering communication stub] to={recipient}: {message}", "Self-Order Notify")


_communication_provider = _default_communication_provider


def register_communication_provider(fn):
    """Install a real communication provider: fn(recipient: str, message: str) -> None.
    Call this from a future installed app's hooks.py (e.g. a WhatsApp
    integration) rather than editing this module directly."""
    global _communication_provider
    _communication_provider = fn


@frappe.whitelist(allow_guest=True)
def share_payment_link(session, recipient):
    """Send the current Payment Request's link to `recipient` (whatever
    format the active communication provider expects — a phone number for
    an SMS/WhatsApp provider, an email address for an email provider) via
    the registered provider. The default provider only logs — this is a
    genuine extension point (register_communication_provider), not a
    real send, since no messaging integration is installed in this app.
    `recipient` is customer-supplied input, not derived from the session,
    so validate it's at least non-empty before handing it to the provider.
    """
    session = _resolve_session(session)
    if not session.invoice:
        frappe.throw(_("No active order for this session"), frappe.ValidationError)
    profile = frappe.get_doc("URY Self Ordering Profile", session.ordering_profile)
    if not profile.enable_payment_link:
        frappe.throw(_("Payment links are not enabled"), frappe.ValidationError)
    if not recipient or not isinstance(recipient, str):
        frappe.throw(_("A valid recipient is required"), frappe.ValidationError)

    with _elevated():
        pr = frappe.db.get_value(
            "Payment Request",
            {"reference_doctype": "POS Invoice", "reference_name": session.invoice},
            ["name", "grand_total"],
            as_dict=True,
            order_by="creation desc",
        )
        if not pr:
            frappe.throw(_("No payment request found for this order — create one first"), frappe.ValidationError)

        pr_doc = frappe.get_doc("Payment Request", pr.name)
        try:
            payment_url = pr_doc.get_payment_url()
        except Exception:
            payment_url = None

    message = _(
        "Your order total is {0}. {1}"
    ).format(pr.grand_total, payment_url or _("A staff member will assist with payment shortly."))
    _communication_provider(recipient, message)

    return {"status": "Sent", "payment_request": pr.name}


# ---------------------------------------------------------------------------
# Guest feedback
#
# Native Quality Feedback.document_type is only User or Customer, so the bill
# is stored in the tenant field custom_pos_invoice. This module does not
# create that field and refuses with FEEDBACK-BILL-LINK-MISSING without it.
# A receipt link is minted with the profile QR secret while the bill is
# rendered; URY marks the bill printed only after rendering, so submit_feedback
# rechecks the live printed-or-paid state. Grants are purpose-scoped so a later
# bill grant can reuse the same secret without accepting a feedback QR.
#
# Refusal keys (append-only, emitted via coded_message): FEEDBACK-LINK-INVALID
# (PermissionError); FEEDBACK-DISABLED, FEEDBACK-TEMPLATE,
# FEEDBACK-BILL-LINK-MISSING, FEEDBACK-NOT-ELIGIBLE, FEEDBACK-RATINGS,
# FEEDBACK-RETRY (ValidationError); FEEDBACK-RATE-LIMITED
# (RateLimitExceededError).
# ---------------------------------------------------------------------------

FEEDBACK_BILL_FIELD = "custom_pos_invoice"
INVOICE_GRANT_LIFETIME_SECONDS = 7 * 24 * 60 * 60
_FEEDBACK_RATINGS = {"1", "2", "3", "4", "5"}


def _feedback_link_invalid():
    frappe.throw(coded_message("FEEDBACK-LINK-INVALID", _("Invalid feedback link")), frappe.PermissionError)


def _feedback_rate_limit_id(fn):
    """Give the native limiter's free-text refusal the stable feedback id."""
    @wraps(fn)
    def wrapper(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except frappe.RateLimitExceededError:
            frappe.clear_last_message()
            frappe.throw(
                coded_message("FEEDBACK-RATE-LIMITED", _("Too many attempts. Please try again later.")),
                frappe.RateLimitExceededError,
            )
    return wrapper


def _utc_epoch(moment):
    return calendar.timegm(moment.utctimetuple())


def mint_signed_invoice_grant(profile_name, invoice_name, purpose, expires_at):
    """Sign an invoice-scoped grant with the profile QR secret. Not guest-callable."""
    secret = _get_profile_secret(profile_name)
    expiry_ts = _utc_epoch(expires_at)
    payload = f"{profile_name}|{purpose}|{invoice_name}|{expiry_ts}"
    signature = _sign(payload, secret)
    raw = f"{payload}|{signature}"
    return base64.urlsafe_b64encode(raw.encode()).decode().rstrip("=")


def read_signed_invoice_grant(token, purpose):
    """Return (profile_name, invoice_name) or refuse. Purpose is part of the signature."""
    try:
        padded = token + "=" * (-len(token) % 4)
        raw = base64.urlsafe_b64decode(padded.encode()).decode()
        body, signature = raw.rsplit("|", 1)
        if len(signature) != 64 or any(character not in "0123456789abcdef" for character in signature):
            raise ValueError("Invalid signature")
        profile_name, token_purpose, invoice_name, expiry_text = body.rsplit("|", 3)
        expiry_ts = int(expiry_text)
    except Exception:
        _feedback_link_invalid()

    if not profile_name or not invoice_name or token_purpose != purpose:
        _feedback_link_invalid()

    secret = _get_profile_secret(profile_name, refuse=_feedback_link_invalid)
    expected = _sign(f"{profile_name}|{token_purpose}|{invoice_name}|{expiry_ts}", secret)
    if not hmac.compare_digest(expected, signature):
        _feedback_link_invalid()

    now_ts = _utc_epoch(now_datetime())
    if expiry_ts <= now_ts or expiry_ts > now_ts + INVOICE_GRANT_LIFETIME_SECONDS:
        _feedback_link_invalid()
    return profile_name, invoice_name


def feedback_receipt_link(invoice):
    """Opaque feedback grant for a print format. Empty when it must not be printed."""
    invoice_doc = frappe.get_doc("POS Invoice", invoice)
    invoice_doc.check_permission("print")
    if cint(getattr(invoice_doc, "docstatus", 0)) == 2 or cint(getattr(invoice_doc, "is_return", 0)) == 1:
        return ""
    if not invoice_doc.branch or not invoice_doc.pos_profile:
        return ""

    profiles = frappe.get_all(
        "URY Self Ordering Profile",
        filters={
            "branch": invoice_doc.branch,
            "pos_profile": invoice_doc.pos_profile,
            "enabled": 1,
            "enable_feedback": 1,
        },
        pluck="name",
    )
    if len(profiles) != 1:
        return ""
    if not getattr(frappe.get_doc("URY Self Ordering Profile", profiles[0]), "feedback_template", None):
        return ""

    expires_at = now_datetime() + timedelta(seconds=INVOICE_GRANT_LIFETIME_SECONDS)
    return mint_signed_invoice_grant(profiles[0], invoice_doc.name, "feedback", expires_at)


def feedback_receipt_qr(invoice, base_url):
    """Return a receipt QR for the opaque feedback grant, or nothing on failure.

    Never raises: native print allows read OR print, so a read-only printer
    must still get a receipt, just without the feedback QR.
    """
    try:
        token = feedback_receipt_link(invoice)
    except frappe.PermissionError:
        return ""
    except Exception:
        frappe.log_error(frappe.get_traceback(), "URY feedback receipt QR")
        return ""
    if not token:
        return ""
    try:
        from frappe.utils.print_format_generator import get_qr_code

        return get_qr_code(f"{base_url}#r={token}")
    except Exception:
        frappe.log_error(frappe.get_traceback(), "URY feedback receipt QR")
        return ""


def _invoice_accepts_feedback(invoice):
    if cint(getattr(invoice, "docstatus", 0)) == 2 or cint(getattr(invoice, "is_return", 0)) == 1:
        return False
    if cint(getattr(invoice, "invoice_printed", 0)) == 1:
        return True
    return cint(getattr(invoice, "docstatus", 0)) == 1 and flt(getattr(invoice, "outstanding_amount", 1)) <= 0


def _feedback_rating(value):
    if isinstance(value, bool) or isinstance(value, float):
        frappe.throw(coded_message("FEEDBACK-RATINGS"), frappe.ValidationError)
    if isinstance(value, int) and value in (1, 2, 3, 4, 5):
        return str(value)
    if isinstance(value, str) and value in _FEEDBACK_RATINGS:
        return value
    frappe.throw(coded_message("FEEDBACK-RATINGS"), frappe.ValidationError)


def _feedback_parameters(ratings, expected):
    if isinstance(ratings, str):
        try:
            ratings = json.loads(ratings)
        except Exception:
            frappe.throw(coded_message("FEEDBACK-RATINGS"), frappe.ValidationError)
    if not isinstance(ratings, list):
        frappe.throw(coded_message("FEEDBACK-RATINGS"), frappe.ValidationError)

    supplied = {}
    allowed = set(expected)
    for row in ratings:
        if not isinstance(row, dict) or set(row) != {"parameter", "rating"}:
            frappe.throw(coded_message("FEEDBACK-RATINGS"), frappe.ValidationError)
        parameter = row.get("parameter")
        if not isinstance(parameter, str) or parameter not in allowed or parameter in supplied:
            frappe.throw(coded_message("FEEDBACK-RATINGS"), frappe.ValidationError)
        supplied[parameter] = _feedback_rating(row.get("rating"))
    if set(supplied) != allowed:
        frappe.throw(coded_message("FEEDBACK-RATINGS"), frappe.ValidationError)
    return [{"parameter": parameter, "rating": supplied[parameter]} for parameter in expected]


def _limit_feedback_credential(kind, identity):
    """Charge the native limiter using verified scope, independently of IP."""
    if not frappe.request:
        return
    original_form = frappe.local.form_dict
    try:
        # A guest-supplied budget key in the request is replaced, never trusted.
        frappe.local.form_dict = frappe._dict(original_form)
        frappe.form_dict._ury_feedback_budget = f"feedback:{kind}:{_hash_credential(identity)}"
        rate_limit(
            key="_ury_feedback_budget", limit=5, seconds=600, ip_based=False,
            endpoint="ury.ury.api.self_ordering.feedback_credential",
        )(lambda: None)()
    finally:
        frappe.local.form_dict = original_form


def _feedback_bill(session, receipt_token):
    """Resolve (profile, invoice_name) from a verified credential. Shared by read and submit."""
    if session:
        resolved = _resolve_session(session)
        profile = frappe.get_doc("URY Self Ordering Profile", resolved.ordering_profile)
        invoice_name = resolved.invoice
        if not invoice_name:
            frappe.throw(coded_message("FEEDBACK-NOT-ELIGIBLE"), frappe.ValidationError)
        _limit_feedback_credential("session", resolved.name)
    elif receipt_token:
        profile_name, invoice_name = read_signed_invoice_grant(receipt_token, "feedback")
        profile = frappe.get_doc("URY Self Ordering Profile", profile_name)
        _limit_feedback_credential("receipt", json.dumps([profile_name, invoice_name]))
    else:
        _feedback_link_invalid()

    if not cint(getattr(profile, "enabled", 0)) or not cint(getattr(profile, "enable_feedback", 0)):
        frappe.throw(coded_message("FEEDBACK-DISABLED"), frappe.ValidationError)
    if not getattr(profile, "feedback_template", None):
        frappe.throw(coded_message("FEEDBACK-TEMPLATE"), frappe.ValidationError)
    if not frappe.get_meta("Quality Feedback").has_field(FEEDBACK_BILL_FIELD):
        frappe.throw(coded_message("FEEDBACK-BILL-LINK-MISSING"), frappe.ValidationError)
    return profile, invoice_name


def _feedback_bill_check(profile, invoice_doc):
    """Refuse another till's bill; return False when this bill cannot take feedback."""
    if invoice_doc.branch != profile.branch or invoice_doc.pos_profile != profile.pos_profile:
        _feedback_link_invalid()
    return _invoice_accepts_feedback(invoice_doc) and bool(getattr(invoice_doc, "customer", None))


@frappe.whitelist(allow_guest=True, methods=["POST"])
@_feedback_rate_limit_id
@rate_limit(limit=5, seconds=600)
def get_feedback_form(session=None, receipt_token=None):
    """Read the current guest feedback labels for one verified bill."""
    profile, invoice_name = _feedback_bill(session, receipt_token)

    with _elevated():
        invoice_doc = frappe.get_doc("POS Invoice", invoice_name)
        eligible = _feedback_bill_check(profile, invoice_doc)
        template_doc = frappe.get_doc("Quality Feedback Template", profile.feedback_template)
        parameters = [
            {"parameter": row.parameter, "label": _(row.parameter)}
            for row in template_doc.parameters
        ]
        if not eligible:
            return {"status": "not_eligible", "parameters": parameters}
        existing = frappe.db.get_value(
            "Quality Feedback", {FEEDBACK_BILL_FIELD: invoice_doc.name}, "name",
        )

    return {"status": "received" if existing else "open", "parameters": parameters}


@frappe.whitelist(allow_guest=True, methods=["POST"])
@_feedback_rate_limit_id
@rate_limit(limit=5, seconds=600)
def submit_feedback(session=None, receipt_token=None, ratings=None, invoice=None, template=None):
    """Store one Quality Feedback for this session bill, or for a signed receipt.

    `invoice` and `template` are accepted and discarded. The bill is the
    session invoice, or the invoice inside a feedback grant. Never a guest value.
    """
    del invoice, template
    profile, invoice_name = _feedback_bill(session, receipt_token)

    with _elevated():
        try:
            invoice_doc = frappe.get_doc("POS Invoice", invoice_name, for_update=True)
            if not _feedback_bill_check(profile, invoice_doc):
                frappe.throw(coded_message("FEEDBACK-NOT-ELIGIBLE"), frappe.ValidationError)

            # Current locking reads serialize the exact bill. MariaDB can
            # refuse a stale transaction snapshot rather than expose the winner.
            existing = frappe.db.get_value(
                "Quality Feedback", {FEEDBACK_BILL_FIELD: invoice_doc.name}, "name", for_update=True,
            )
        except (frappe.QueryDeadlockError, frappe.QueryTimeoutError):
            # Let the native request boundary roll back; never reset its
            # isolation, commit unrelated writes, or guess that feedback exists.
            frappe.throw(
                coded_message("FEEDBACK-RETRY", _("Another request is finishing. Please try again.")),
                frappe.ValidationError,
            )
        if existing:
            return {"status": "Already Received"}

        template_doc = frappe.get_doc("Quality Feedback Template", profile.feedback_template)
        parameters = _feedback_parameters(ratings, [row.parameter for row in template_doc.parameters])
        feedback = frappe.get_doc({
            "doctype": "Quality Feedback",
            "template": profile.feedback_template,
            "document_type": "Customer",
            "document_name": invoice_doc.customer,
            FEEDBACK_BILL_FIELD: invoice_doc.name,
            "parameters": parameters,
        })
        feedback.insert(ignore_permissions=True)

    return {"status": "Received"}
