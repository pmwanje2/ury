import json
from decimal import Decimal
from collections import defaultdict
from uuid import uuid4

import frappe
from frappe import _
from frappe.utils import cint, flt, get_datetime

from ury.ury.api.kitchen_ticket_history import (
    bound_item, matches_release, outstanding_releases, owned_ticket_filters, round_ledger, submitted_tickets, take_releases, ticket_ownership,
)
from ury.brand import coded_message

from ury.ury.api.ury_bundle_resolver import parse_bundle_overrides
from ury.ury.api.ury_kot_routing import resolve_production_units
from ury.ury.api.ury_production_context import resolve_production_context
from ury.ury.api.ury_production_validation import DIRECT_RETAIL
# Reuse the reservation service's stable per-line key derivation instead of
# inventing a second concept. `_line_ref` prefers an explicit client-supplied
# identifier (reservation_line_key/name/etc.); `_line_context` falls back to
# comment/course/etc.; `_line_key` combines either with an occurrence counter
# so two lines of the same item_code never collapse into one key. See
# sa-architecture-closure: cancellation/KOT-delta matching previously used
# bare item_code, so the same item on two lines (different comments,
# courses, or a plain duplicate) could have the wrong line cancelled.
from ury.ury.api.ury_order_reservation_service import _line_context, _line_key, _line_ref


def resolve_line_course(item, item_code, menu):
    course = item.get("custom_course")
    if not course:
        return frappe.db.get_value("URY Menu Item", {"item": item_code, "parent": menu}, "course")
    if not isinstance(course, str):
        frappe.throw(_("Select an enabled menu course."))
    enabled_course = frappe.db.get_value(
        "URY Menu Course", course, ["name", "disabled"], as_dict=True,
    )
    if not enabled_course or cint(enabled_course.disabled):
        frappe.throw(_("Select an enabled menu course."))
    return enabled_course.name


def _modifier_summary_for_kot_item(item):
    if item.get("modifier_summary"):
        return item.get("modifier_summary")
    if cint(item.get("custom_is_modifier")) == 1:
        prefix = (item.get("custom_modifier_prefix") or "").strip()
        extra = (item.get("comments") or "").strip()
        parts = [p for p in (prefix, extra) if p]
        return " · ".join(parts)
    raw = item.get("custom_modifiers_json")
    if raw:
        try:
            mods = json.loads(raw) if isinstance(raw, str) else list(raw)
            parts = []
            for m in mods:
                if not isinstance(m, dict):
                    continue
                prefix = (m.get("prefix") or "").strip()
                label = (m.get("label") or m.get("option_code") or "").strip()
                text = f"{prefix} {label}".strip() if prefix else label
                if text:
                    parts.append(text)
            if parts:
                return " · ".join(parts)
        except (TypeError, ValueError):
            pass
    return (item.get("comments") or "").strip()


# Load JSON data or return as is if it's already a Python dictionary
def load_json(data):
    if isinstance(data, str):
        return json.loads(data)
    return data


# Create a list of order items from a list of input items
def create_order_items(items):
    order_items = []
    for item in items:
        order_item = {
            "item_code": item.get("item", item.get("item_code")),
            "qty": item["qty"],
            "item_name": item["item_name"],
            "comments": item.get("comment", item.get("comments", "")),
            # Preserve the stable per-line key when the caller has already
            # computed one (see _line_keyed_items below) so it survives the
            # trip through KOT item creation instead of being dropped.
            "reservation_line_key": item.get("reservation_line_key"),
            "raw_line_key": item.get("raw_line_key"),
            "custom_parent_line_key": item.get("custom_parent_line_key") or None,
            "custom_course": item.get("custom_course"),
            "custom_seat_no": cint(item.get("custom_seat_no")),
            "custom_line_role": item.get("custom_line_role") or "Standard",
            "custom_is_modifier": cint(item.get("custom_is_modifier")),
            "custom_modifier_prefix": item.get("custom_modifier_prefix") or "",
            "custom_modifiers_json": item.get("custom_modifiers_json") or "",
            "custom_bundle_overrides_json": item.get("custom_bundle_overrides_json") or "",
            "custom_inherit_parent_routing": cint(item.get("custom_inherit_parent_routing", 1)),
            "modifier_summary": item.get("modifier_summary") or "",
        }
        order_items.append(order_item)
    return order_items


def _line_keyed_items(items):
    """Group raw order-item dicts (as sent by the POS client, or the
    past_item snapshot built by sync_order) by a stable per-line key instead
    of collapsing same-item lines by item_code.

    Returns an ordered dict: line_key -> {item_code, item_name, qty
    (aggregated), comments, reservation_line_key, ...}. Ordering follows first
    appearance so callers can diff two calls (previous vs current) made on
    lists that are otherwise in the same relative order.
    """
    seen = defaultdict(int)
    result = {}
    for row in items or []:
        item_code = row.get("item") or row.get("item_code")
        if not item_code:
            continue
        base_context = _line_ref(row) or json.dumps(
            _line_context(row), sort_keys=True, default=str
        )
        occurrence_base = "{0}:{1}".format(item_code, base_context)
        seen[occurrence_base] += 1
        key = _line_key(item_code, row, seen[occurrence_base])
        if key not in result:
            result[key] = {
                "reservation_line_key": key,
                "raw_line_key": row.get("reservation_line_key") or row.get("raw_line_key"),
                "item_code": item_code,
                "item_name": row.get("item_name"),
                "qty": 0,
                "comments": row.get("comment", row.get("comments", "")),
                "custom_parent_line_key": row.get("custom_parent_line_key") or None,
                "custom_course": row.get("custom_course"),
                "custom_seat_no": cint(row.get("custom_seat_no") or row.get("seat_no")),
                "custom_line_role": row.get("custom_line_role") or "Standard",
                "custom_is_modifier": cint(row.get("custom_is_modifier")),
                "custom_modifier_prefix": row.get("custom_modifier_prefix") or "",
                "custom_modifiers_json": row.get("custom_modifiers_json") or "",
                "custom_bundle_overrides_json": row.get("custom_bundle_overrides_json") or "",
                "custom_inherit_parent_routing": cint(row.get("custom_inherit_parent_routing", 1)),
            }
        result[key]["qty"] = flt(result[key]["qty"]) + flt(row.get("qty"))
    return result


# Create a KOT (Kitchen Order Ticket) document
def create_kot_doc(
    invoice_id,
    customer,
    restaurant_table,
    items,
    kot_type,
    comments,
    pos_profile_id,
    kot_naming_series,
    production,
    validation_dedup_key=None,
    offline_printed=0,
    ignore_permissions=False,
    release_group=None,
):
    pos_invoice = frappe.get_doc("POS Invoice", invoice_id)
    order_number = pos_invoice.custom_ury_order_number
    is_aggregator = 0
    if pos_invoice.order_type == "Aggregators":
        is_aggregator = 1
    kot_doc = frappe.get_doc(
        {
            "doctype": "URY KOT",
            "invoice": invoice_id,
            "restaurant_table": restaurant_table,
            "custom_merged_tables": pos_invoice.get("custom_merged_tables"),
            "customer_name": customer,
            "custom_guest_label": pos_invoice.get("custom_guest_label") or None,
            "pos_profile": pos_profile_id,
            "comments": comments,
            "type": kot_type,
            "release_group": release_group,
            "naming_series": kot_naming_series,
            "production": production,
            "aggregator_id":pos_invoice.custom_aggregator_id,
            "is_aggregator":is_aggregator,
            "order_no":order_number
        }
    )
    if validation_dedup_key:
        # Populates the same "<invoice>::<production>" key the scheduler's
        # create_kot() fallback (ury_kot_validation.py) writes for its own
        # first-KOT-for-this-invoice+production case. Both writers now
        # compete on the same unique index, so a real check-then-insert race
        # between the live path and the scheduler tick is caught at the DB
        # level instead of silently duplicating. Only the first ("New
        # Order") KOT for an invoice+production carries this key -- later,
        # legitimate KOTs for the same invoice+production (Order Modified,
        # etc.) must not collide with it, so callers only pass this for that
        # first-KOT case.
        kot_doc.validation_dedup_key = validation_dedup_key
    # Printed at the station while the link was down: the kitchen already has it.
    if cint(offline_printed) == 1:
        kot_doc.ury_offline_printed = 1
    if restaurant_table:
        room = frappe.db.get_value("URY Table", restaurant_table, "restaurant_room")
        restaurant = frappe.db.get_value("URY Table", restaurant_table, "restaurant")
        menu = frappe.db.get_value("Menu for Room", {"room": room,"parent":restaurant}, "menu")

    else:
        # No-table orders (Takeaway/Delivery/Aggregators/QR-pickup) have no
        # session-branch-independent context of their own -- the invoice
        # being ticketed is the only reliable source of branch. Using
        # getBranch() here derives the menu from the ACTING USER's session
        # branch instead of the invoice's own branch, which is wrong
        # whenever those differ (e.g. a billing/back-office user operating
        # across branches). Same bug class as PR #373 bug #1
        # (_resolve_or_create_pos_invoice not setting invoice.branch).
        menu = frappe.db.get_value("URY Restaurant", {"branch": pos_invoice.branch}, "active_menu")

    saved_lines = {
        row.get("reservation_line_key") or row.get("name"): row for row in (pos_invoice.get("items") or [])
    }
    for item, summary in zip(items, _station_summaries(items), strict=True):
        source = saved_lines.get(item.get("custom_parent_line_key") or _extract_raw_line_key(item))
        if source and not item.get("custom_parent_line_key") and source.get("item_code") != item["item_code"]:
            source = None
        saved_course = source and source.get("custom_course")
        default_course = frappe.db.get_value("URY Menu Item", {"item": item["item_code"], "parent": menu}, "course")
        course = item.get("custom_course") or saved_course or default_course
        if course and course not in (saved_course, default_course):
            course = resolve_line_course(item, item["item_code"], menu)
        seat = cint(item.get("custom_seat_no") or (source and source.get("custom_seat_no")))
        kot_doc.append(
            "kot_items",
            {
                "item": item["item_code"],
                "item_name": item["item_name"],
                "quantity": item["qty"],
                "comments": item["comments"],
                "course": course,
                "seat_no": seat,
                "reservation_line_key": item.get("reservation_line_key"),
                "parent_line_key": item.get("custom_parent_line_key") or None,
                "is_modifier": cint(item.get("custom_is_modifier")),
                "modifier_summary": summary,
            },
        )
    if ignore_permissions:
        kot_doc.insert(ignore_permissions=True)
    else:
        kot_doc.insert()
    kot_doc.submit()

    # N4: additive, non-blocking Work Order creation for MADE_TO_ORDER
    # items on this KOT. Never allowed to block/fail KOT creation itself --
    # `create_work_orders_for_kot` already isolates and swallows per-item
    # failures internally, but this call is wrapped defensively as well so a
    # completely unexpected error in that module can never propagate into
    # the live KOT-creation path.
    try:
        from ury.ury.api.ury_mto_work_order_service import create_work_orders_for_kot

        create_work_orders_for_kot(kot_doc.name)
    except Exception:
        frappe.log_error(
            title="ury_kot_generate.create_kot_doc: MTO Work Order creation failed",
            message=frappe.get_traceback(),
        )

    if cint(offline_printed) == 1:
        from ury.ury.api.ury_fulfilment_posting_service import _service_mutation
        from ury.ury.api.ury_kot_display import record_kot_served

        # A station-fired ticket takes the normal READY -> Served path. The cashier
        # holds no kitchen role, so the system records it; the till opt-in is the gate.
        with _service_mutation():
            record_kot_served(kot_doc.name, get_datetime(kot_doc.creation))

    return kot_doc.name

# Function to get all production item groups for a given branch
def get_all_production_item_groups(branch):
    productions = frappe.db.get_all(
        "URY Production Unit", filters={"branch": branch}, fields=["name"]
    )
    if productions:
        all_production_item_groups = set()
        for production in productions:
            productionItemGroupslist = frappe.get_all(
                "URY Production Item Groups",
                fields=["item_group"],
                filters={
                    "parent": production.name,
                    "parenttype": "URY Production Unit",
                },
                order_by="idx",
            )
            productionItemGroups = [
                item_group.item_group for item_group in productionItemGroupslist
            ]
            all_production_item_groups.update(productionItemGroups)
        return all_production_item_groups


def _extract_raw_line_key(item):
    raw = item.get("raw_line_key") or item.get("reservation_line_key") or ""
    if raw.startswith("ref:") and ":" in raw[4:]:
        return raw.split(":", 2)[2]
    return raw


def _station_summaries(rows):
    parents = {_extract_raw_line_key(row) for row in rows if not row.get("custom_parent_line_key")}
    summaries = []
    for row in rows:
        summary = _modifier_summary_for_kot_item(row)
        name = row.get("parent_dish_name")
        if name and row.get("custom_parent_line_key") not in parents:
            context = _("for {0}").format(name)
            summary = " · ".join(filter(None, (summary, context)))
        summaries.append(summary)
    return summaries


def _resolve_units_for_item_code(item_code, pos_profile, pos_invoice, pos_profile_id=None, room=None):
    production_config = resolve_production_context(
        item_code, pos_profile.branch, company=pos_invoice.company
    )
    production_policy = production_config.production_policy if production_config else None
    return resolve_production_units(
        item_code=item_code,
        company=pos_invoice.company,
        branch=pos_profile.branch,
        production_policy=production_policy,
        pos_profile=pos_profile_id or pos_profile.name,
        order_type=pos_invoice.get("order_type"),
        room=room,
    )


def _route_items_with_modifiers_and_combos(
    kot_items, pos_profile, pos_invoice, *, history_only=False, pos_profile_id=None, room=None
):
    """Route items to production units applying:
    - Simphony Opt 22: modifiers with `custom_inherit_parent_routing=1` inherit their parent's
      station(s) and appear immediately beneath their parent row.
    - G4 Combos: expand `custom_bundle_overrides_json` onto KOTs, routing `inherit_parent_routing=0`
      choices (e.g. Beverage -> Bar) to their own station, and skip billing-only `Combo Upcharge` rows.
    """
    parent_units_by_key = {}
    station_buckets = {}  # station -> list of (parent_order_key, item_dict)

    def _add_to_station(station, item_dict, attach_under_parent_key=None):
        bucket = station_buckets.setdefault(station, [])
        if attach_under_parent_key:
            # Insert right after the parent (and any previously attached children of that parent)
            insert_idx = None
            for idx, (owner_key, _row) in enumerate(bucket):
                if owner_key == attach_under_parent_key:
                    insert_idx = idx + 1
            if insert_idx is not None:
                bucket.insert(insert_idx, (attach_under_parent_key, item_dict))
                return
        owner = attach_under_parent_key or _extract_raw_line_key(item_dict) or item_dict.get("reservation_line_key") or ""
        bucket.append((owner, item_dict))

    # Pre-index saved invoice items in case a later round adds/cancels a modifier whose parent was sent earlier
    parent_names = {}
    saved_parent_item_by_key = {}
    for inv_row in pos_invoice.get("items") or []:
        if not cint(inv_row.get("custom_is_modifier")):
            k = inv_row.get("reservation_line_key") or inv_row.get("name")
            if k:
                saved_parent_item_by_key[k] = inv_row.get("item_code")
                parent_names[k] = inv_row.get("item_name") or inv_row.get("item_code")

    def units_for_item(code):
        if history_only:
            return [None]
        return _resolve_units_for_item_code(code, pos_profile, pos_invoice, pos_profile_id=pos_profile_id, room=room)

    child_items = []
    for item in kot_items:
        if cint(item.get("custom_is_modifier")) == 1:
            child_items.append(item)
            continue

        item_code = item["item_code"]
        resolved_units = units_for_item(item_code)
        raw_key = _extract_raw_line_key(item)
        parent_names[raw_key] = item.get("item_name") or item_code
        if raw_key:
            parent_units_by_key[raw_key] = list(resolved_units)
        if item.get("reservation_line_key"):
            parent_units_by_key[item["reservation_line_key"]] = list(resolved_units)

        for production_unit in resolved_units:
            _add_to_station(production_unit, item)

        # G4 Combo expansion: route chosen components for BOTH forward and cancel KOTs so
        # every station that received swapped components (e.g. Hot Kitchen + Bar) also receives
        # matching cancel KOTs when the parent combo is reduced or cancelled.
        raw_overrides = item.get("custom_bundle_overrides_json")
        if raw_overrides:
            overrides = parse_bundle_overrides(raw_overrides)
            for ov in overrides:
                chosen_code = ov["chosen_item"]
                comp_name = (
                    frappe.db.get_value("Item", chosen_code, "item_name")
                    or ov.get("label")
                    or chosen_code
                )
                unit_qty = flt(ov.get("qty") or 1)
                comp_qty = unit_qty * flt(item.get("qty") or 1)
                comp_row = {
                    "item_code": chosen_code,
                    "item_name": comp_name,
                    "parent_dish_name": item.get("item_name") or item_code,
                    "qty": comp_qty,
                    "combo_unit_qty": unit_qty,
                    "comments": ov.get("group") or "",
                    "reservation_line_key": f"{raw_key}::combo::{chosen_code}" if raw_key else None,
                    "custom_parent_line_key": raw_key or item.get("reservation_line_key"),
                    "custom_course": item.get("custom_course"),
                    "custom_seat_no": item.get("custom_seat_no"),
                    "custom_line_role": "Combo Component",
                    "custom_is_modifier": 1,
                    "custom_modifier_prefix": "",
                    "custom_inherit_parent_routing": cint(ov.get("inherit_parent_routing", 1)),
                    "modifier_summary": ov.get("label") or comp_name,
                }
                if cint(ov.get("inherit_parent_routing", 1)) == 1 and resolved_units:
                    comp_units = list(resolved_units)
                else:
                    comp_units = units_for_item(chosen_code) or list(resolved_units)
                for unit in comp_units:
                    _add_to_station(unit, comp_row, attach_under_parent_key=raw_key)

    # Route linked child modifiers (Simphony Opt 22)
    for child in child_items:
        # Non-stock Combo Upcharge fee SKUs are billing rows only; physical components routed above.
        if child.get("custom_line_role") == "Combo Upcharge":
            continue

        parent_key = child.get("custom_parent_line_key") or ""
        child["parent_dish_name"] = parent_names.get(parent_key)
        inherit = cint(child.get("custom_inherit_parent_routing", 1)) == 1
        target_units = None

        if inherit and parent_key:
            if parent_key in parent_units_by_key:
                target_units = parent_units_by_key[parent_key]
            elif parent_key in saved_parent_item_by_key:
                target_units = units_for_item(saved_parent_item_by_key[parent_key])
                parent_units_by_key[parent_key] = list(target_units)

        if target_units is None:
            target_units = units_for_item(child["item_code"])

        for unit in target_units:
            _add_to_station(unit, child, attach_under_parent_key=parent_key or None)

    return {
        station: [row for _owner, row in entries]
        for station, entries in station_buckets.items()
    }


# Process items to create KOT documents
def process_items_for_kot(
    invoice_id,
    customer,
    restaurant_table,
    items,
    comments,
    pos_profile_id,
    kot_naming_series,
    kot_type,
    offline_printed=0,
    ignore_permissions=False,
    require_routing=False,
):
    kot_items = create_order_items(items)
    pos_profile = frappe.get_doc("POS Profile", pos_profile_id)
    pos_invoice = frappe.get_doc("POS Invoice", invoice_id)

    created_kot_names = []

    if not require_routing and not frappe.db.get_all(
        "URY Production Unit", filters={"branch": pos_profile.branch}, fields=["name"]
    ):
        from ury.ury.api.ury_kot_routing import ROUTING_NOT_CONFIGURED, RoutingError

        item = next((row for row in kot_items if row.get("custom_line_role") != "Combo Upcharge"), {})
        code = item.get("item_code")
        raise RoutingError(
            ROUTING_NOT_CONFIGURED,
            _("Configure a kitchen station for POS Profile {0}.").format(pos_profile.name),
            item_code=code,
            no_branch_stations=True,
            item_name=item.get("item_name"),
            item_group=frappe.db.get_value("Item", code, "item_group") if code else None,
            branch=pos_profile.branch,
        )

    # Build a map of production unit -> items using Opt 22 parent inheritance + combo split
    # while forwarding pos_profile, order_type, and room for G27 routing overrides & failover.
    room = (
        frappe.db.get_value("URY Table", restaurant_table, "restaurant_room")
        if restaurant_table
        else None
    )
    production_items_map = _route_items_with_modifiers_and_combos(
        kot_items,
        pos_profile,
        pos_invoice,
        pos_profile_id=pos_profile_id,
        room=room,
    )

    # Compare by row identity so two instances of the same dish cannot
    # conceal a missing route for an independently routed modifier.
    routed_rows = {id(row) for rows in production_items_map.values() for row in rows}
    for item in kot_items:
        if item.get("custom_line_role") == "Combo Upcharge" or id(item) in routed_rows:
            continue
        if require_routing:
            context = resolve_production_context(item["item_code"], pos_profile.branch, company=pos_invoice.company)
            if context and context.production_policy == DIRECT_RETAIL:
                continue
            frappe.throw(_("No active kitchen station is configured for {0}.").format(
                item["item_name"] or item["item_code"]
            ))
        item_group = frappe.db.get_value("Item", item["item_code"], "item_group")
        frappe.msgprint(
            f"Item group '{item_group}' for item '{item['item_code']}' is not in any production."
        )

    if production_items_map and not kot_naming_series:
        frappe.throw(_("Configure a kitchen ticket naming series for this outlet."))

    # All station copies of this kitchen send represent the same logical quantity.
    release_group = uuid4().hex
    for production_unit, production_items in production_items_map.items():
        filters = {"invoice": invoice_id, "docstatus": 1, "production": production_unit}
        # Held release owns the invoice lock and must also read current KOTs
        # if another transaction created the first one while it waited.
        invoice_exist = (
            frappe.db.get_value("URY KOT", filters, "name", for_update=True)
            if require_routing else frappe.db.exists("URY KOT", filters)
        )
        # This is the same "no KOT exists yet for this invoice+production" case
        # the scheduler's create_kot() fallback guards against with validation_dedup_key --
        # only tag the first ("New Order") KOT here, never the subsequent legitimate ones
        # (Order Modified etc.), so later KOTs for the same invoice+production are not
        # rejected by the unique index.
        validation_dedup_key = None
        current_kot_type = kot_type
        already_issued_here = invoice_exist
        if ticket_ownership(pos_invoice):
            invoice_exist = any(frappe.db.get_value(
                "URY KOT", dict(scope, docstatus=1, production=production_unit), "name", for_update=require_routing,
            ) for scope in owned_ticket_filters(pos_invoice))
        if invoice_exist:
            current_kot_type = "Order Modified"
        elif not already_issued_here:
            validation_dedup_key = "{0}::{1}".format(invoice_id, production_unit)

        kot_name = create_kot_doc(
            invoice_id,
            customer,
            restaurant_table,
            production_items,
            current_kot_type,
            comments,
            pos_profile_id,
            kot_naming_series,
            production_unit,
            validation_dedup_key=validation_dedup_key,
            release_group=release_group,
            offline_printed=offline_printed,
            ignore_permissions=ignore_permissions,
        )
        created_kot_names.append(kot_name)

    return created_kot_names


# Process items to create a cancel KOT document
def process_items_for_cancel_kot(
    invoice_id,
    customer,
    restaurant_table,
    items,
    comments,
    pos_profile_id,
    cancel_kot_naming_series,
    kot_type,
    invoiceItems,
    void_reason_code=None,
    ignore_permissions=False,
):

    kot_items = create_order_items(items)
    pos_profile = frappe.get_doc("POS Profile", pos_profile_id)
    pos_invoice = frappe.get_doc("POS Invoice", invoice_id)

    created_kot_names = []

    effective_table = restaurant_table or pos_invoice.get("restaurant_table")
    room = (
        frappe.db.get_value("URY Table", effective_table, "restaurant_room")
        if effective_table
        else None
    )
    # Expand modifiers and combo components, then debit the actual issuing stations.
    tickets = submitted_tickets(frappe, pos_invoice)
    production_items_map = _route_items_with_modifiers_and_combos(
        kot_items, pos_profile, pos_invoice, history_only=bool(tickets), pos_profile_id=pos_profile_id, room=room,
    )
    if tickets:
        batches = _issued_cancel_batches(tickets, production_items_map.get(None, []), invoiceItems,
                                        round_ledger(pos_invoice)[1])
    else:
        # Imported checks may predate recorded KOT history.
        batches = {(station, pos_profile_id, None): rows for station, rows in production_items_map.items()}
    for (production_unit, issuing_profile, original), production_items in batches.items():
        kot_name = create_cancel_kot_doc(
            invoice_id,
            restaurant_table,
            production_items,
            kot_type,
            customer,
            comments,
            issuing_profile or pos_profile_id,
            cancel_kot_naming_series,
            invoiceItems,
            production_unit,
            void_reason_code=void_reason_code,
            ignore_permissions=ignore_permissions,
            original_kot=original,
        )
        created_kot_names.append(kot_name)

    return created_kot_names


def _release_debits(matches, tickets, qty, line_qty):
    """Debit a send once and notify every receiving station. Keep original row keys for KDS."""
    groups = {}
    previous_profile = legacy_group = None
    for release in matches:
        ticket = tickets[release[0]]
        group = ticket.get("release_group")
        if group:
            legacy_group = None
        else:
            # Old tickets lack a send id. Across a profile change the sends are
            # necessarily distinct. Within a run, infer copies only if qty proves it.
            if legacy_group is None or previous_profile != ticket.pos_profile:
                legacy_group = ticket.name
            group = legacy_group
        previous_profile = ticket.pos_profile
        stations = groups.setdefault((bool(ticket.get("release_group")), group), {})
        stations.setdefault(ticket.production, []).append(release)

    plans = []
    minimum = maximum = 0
    for (recorded, _), stations in groups.items():
        totals = [sum(r[2] for r in station) for station in stations.values()]
        low, high = max(totals), sum(totals)
        if recorded:
            if min(totals) != low:
                frappe.throw(_("Cannot determine which issued kitchen units to cancel."))
            high = low
        minimum += low
        maximum += high
        plans.append((stations, low, high, min(totals) == low))

    def debit(rows, demand):
        for release in reversed(rows):
            amount = min(demand, release[2])
            if amount:
                release[2] -= amount
                demand -= amount
                yield release, amount
            if not demand:
                break

    if minimum != maximum and line_qty not in (minimum, maximum):
        if qty == line_qty and maximum >= qty >= minimum:
            yield from debit(matches, maximum)
            return
        frappe.throw(_("Cannot determine which issued kitchen units to cancel."))
    for stations, low, high, equal_copies in reversed(plans):
        if low != high and line_qty == maximum:
            # Single-station rounds recorded before send ids existed.
            rounds = {id(r) for station in stations.values() for r in station}
            demand = min(high, qty)
            yield from debit([r for r in matches if id(r) in rounds], demand)
        else:
            demand = min(low, qty)
            if not equal_copies and demand < low:
                frappe.throw(_("Cannot determine which issued kitchen units to cancel."))
            for station in stations.values():
                yield from debit(station, demand)
        qty -= demand
        if not qty:
            return
    frappe.throw(_("Cancellation exceeds the outstanding issued kitchen quantity."))


def _issued_cancel_batches(tickets, items, invoice_items, bindings=None):
    """Route each debit to its original station, profile and immutable issued item."""
    releases = outstanding_releases(tickets)
    by_name = {ticket.name: ticket for ticket in tickets}
    bindings = bindings or {}
    quantities = {row.get("reservation_line_key"): Decimal(str(row["qty"])) for row in invoice_items}
    batches = defaultdict(list)
    for row in items:
        key = row.get("reservation_line_key")
        args = (row["item_code"], key, row.get("comments"))
        placement = dict(course=row.get("custom_course"), seat=cint(row.get("custom_seat_no")))
        qty = abs(Decimal(str(row["qty"])))
        line_qty = quantities.get(key, qty)
        if row.get("custom_line_role") == "Combo Component":
            parent = row.get("custom_parent_line_key")
            line_qty = next((Decimal(str(item["qty"])) * Decimal(str(row.get("combo_unit_qty") or 1))
                             for item in invoice_items if _extract_raw_line_key(item) == parent), qty)
        matched = [r for r in releases if matches_release(
            bound_item(r[1], bindings.get(r[0], {})), *args, **placement
        )]
        if not matched:
            continue  # Billing-only and unrouted items have no kitchen release to cancel.
        for (name, issued, _), amount in _release_debits([r for r in matched if r[2] > 0], by_name, qty, line_qty):
            ticket = by_name[name]
            batches[ticket.production, ticket.pos_profile, name].append(dict(
                row, qty=-float(amount), issued_key=issued.get("reservation_line_key"),
                issued_parent=issued.get("parent_line_key"),
            ))
    return batches


def consume_kot_releases(releases, item, key, note, qty, originals=None, *, course=None, seat=0):
    """Apply a cancellation to the newest matching release rows first."""
    return [name for name, _ in take_releases(
        releases, item, key, note, qty, originals, course=course, seat=seat,
    )]



# Create a cancel KOT document
def create_cancel_kot_doc(
    invoice_id,
    restaurant_table,
    cancel_items,
    kot_type,
    customer,
    comments,
    pos_profile_id,
    cancel_kot_naming_series,
    invoiceItems,
    production,
    void_reason_code=None,
    ignore_permissions=False,
    original_kot=None,
):
    pos_invoice = frappe.get_doc("POS Invoice", invoice_id)
    order_number = pos_invoice.custom_ury_order_number  
    is_aggregator = 0
    if pos_invoice.order_type == "Aggregators":
        is_aggregator = 1
    if original_kot is None:
        if ticket_ownership(pos_invoice):
            history = [ticket for ticket in submitted_tickets(frappe, pos_invoice) if ticket.production == production]
        else:
            names = frappe.db.get_list(
                "URY KOT", filters={"invoice": invoice_id, "production": production, "docstatus": 1,
                                    "type": ("in", ("New Order", "Order Modified", "Duplicate",
                                                    "Cancelled", "Partially cancelled"))},
                fields=["name"], order_by="creation asc, name asc", limit_page_length=0,
            )
            history = (frappe.get_doc("URY KOT", entry.name) for entry in names)
        releases = outstanding_releases(history)
        bindings = round_ledger(pos_invoice)[1]
        for release in releases:
            release[1] = bound_item(release[1], bindings.get(release[0], {}))
        original_kots = []
        for row in cancel_items:
            original_kots.extend(consume_kot_releases(
                releases, row["item_code"], row.get("reservation_line_key"), row.get("comments"),
                abs(Decimal(str(row["qty"]))), course=row.get("custom_course"), seat=cint(row.get("custom_seat_no")),
            ))
        original_kot = ",".join(dict.fromkeys(original_kots))
    kot_cancel_doc = frappe.get_doc(
        {
            "doctype": "URY KOT",
            "naming_series": cancel_kot_naming_series,
            "original_kot": original_kot,
            "restaurant_table": restaurant_table,
            "customer_name": customer,
            "custom_guest_label": pos_invoice.get("custom_guest_label") or None,
            "type": kot_type,
            "invoice": invoice_id,
            "pos_profile": pos_profile_id,
            # KOT comments are a Data field. The audit event retains the full reason.
            "comments": comments[:140] if comments else comments,
            "production": production,
            "is_aggregator":is_aggregator,
            "order_no":order_number
        }
    )
    if void_reason_code:
        try:
            if frappe.get_meta("URY KOT").has_field("custom_void_reason_code"):
                kot_cancel_doc.custom_void_reason_code = void_reason_code[:140]
        except Exception:
            pass

    if restaurant_table:
        room = frappe.db.get_value("URY Table", restaurant_table, "restaurant_room")
        restaurant = frappe.db.get_value("URY Table", restaurant_table, "restaurant")
        menu = frappe.db.get_value("Menu for Room", {"room": room,"parent":restaurant}, "menu")

    else:
        # No-table cancel KOTs must derive branch from the invoice being
        # cancelled, not from the acting user's session (getBranch()) --
        # same bug class as PR #373 bug #1 and the create_kot_doc() fix
        # above. Using the session branch picks the wrong branch's active
        # menu (and therefore the wrong course grouping) whenever the
        # cancelling user's session branch differs from the invoice's own
        # branch.
        menu = frappe.db.get_value("URY Restaurant", {"branch": pos_invoice.branch}, "active_menu")
    for cancelItem, summary in zip(cancel_items, _station_summaries(cancel_items), strict=True):
        course = cancelItem.get("custom_course") or frappe.db.get_value(
            "URY Menu Item", {"item": cancelItem["item_code"], "parent": menu}, "course",
        )
        cancel_line_key = cancelItem.get("reservation_line_key")
        # Resolve the single invoice line this cancellation belongs to.
        # Matching by reservation_line_key when available prevents this
        # from appending a cancel row (and picking up the wrong quantity)
        # for EVERY invoice line that shares the same item_code -- the
        # previous behaviour had no `break`, so two lines of the same item
        # produced duplicate/incorrect cancel entries.
        matched_item = None
        if cancel_line_key:
            for item in invoiceItems:
                if item.get("reservation_line_key") == cancel_line_key:
                    matched_item = item
                    break
        if matched_item is None:
            for item in invoiceItems:
                if (cancelItem["item_code"] == item["item_code"]
                        and (cancelItem.get("comments") or "") == (item.get("comments") or "")
                        and not (cancel_line_key and item.get("reservation_line_key"))):
                    matched_item = item
                    break
        if matched_item is None and cancelItem.get("custom_line_role") == "Combo Component":
            parent_key = cancelItem.get("custom_parent_line_key")
            parent_match = None
            if parent_key:
                for item in invoiceItems:
                    if (
                        item.get("reservation_line_key") == parent_key
                        or _extract_raw_line_key(item) == parent_key
                    ):
                        parent_match = item
                        break
            unit_qty = flt(cancelItem.get("combo_unit_qty") or 1)
            orig_qty = (
                flt(parent_match["qty"]) * unit_qty
                if parent_match is not None
                else abs(flt(cancelItem["qty"]))
            )
            matched_item = {"qty": orig_qty}
        if matched_item is None:
            continue
        kot_cancel_doc.append(
            "kot_items",
            {
                "item": cancelItem["item_code"],
                "item_name": cancelItem["item_name"],
                "cancelled_qty": abs(flt(cancelItem["qty"])),
                "quantity": matched_item["qty"],
                "comments": cancelItem["comments"],
                "course": course,
                "reservation_line_key": cancelItem.get("issued_key", cancel_line_key),
                "parent_line_key": cancelItem.get("issued_parent", cancelItem.get("custom_parent_line_key")) or None,
                "seat_no": cint(cancelItem.get("custom_seat_no")),
                "is_modifier": cint(cancelItem.get("custom_is_modifier")),
                "modifier_summary": summary,
            },
        )

    if ignore_permissions:
        kot_cancel_doc.flags.ignore_permissions = True
        kot_cancel_doc.insert(ignore_permissions=True)
    else:
        kot_cancel_doc.insert()
    kot_cancel_doc.submit()
    return kot_cancel_doc.name


# Whitelisted function to handle KOT entry
@frappe.whitelist()
def kot_execute(
    invoice_id,
    customer,
    restaurant_table=None,
    current_items=[],
    previous_items=[],
    comments=None,
    offline_printed=0,
    cancel_reason=None,
    void_reason_code=None,
):
    return _execute_kot(invoice_id, customer, restaurant_table, current_items, previous_items,
                        comments, offline_printed, desk=True, cancel_reason=cancel_reason,
                        void_reason_code=void_reason_code)


def _execute_kot(invoice_id, customer, restaurant_table=None, current_items=None, previous_items=None,
                 comments=None, offline_printed=0, *, desk=False, cancel_reason=None, void_reason_code=None,
                 ignore_permissions=False, require_routing=False):
    from frappe import _

    pos_invoice = frappe.get_doc("POS Invoice", invoice_id)
    if not ignore_permissions and not frappe.has_permission("POS Invoice", "write", doc=pos_invoice):
        frappe.throw(_("Not permitted to execute KOT for this invoice"), frappe.PermissionError)
    if cint(offline_printed) == 1:
        from ury.ury.doctype.ury_order.ury_order import require_offline_capture

        require_offline_capture(pos_invoice.pos_profile)

    current_items = load_json(current_items)
    previous_items = load_json(previous_items)

    if desk:
        previous_items = [row for row in previous_items or [] if not cint(row.get("ury_held"))]
        saved = pos_invoice.get("items") or []
        if any(
            row.get("reservation_line_key")
            or cint(row.get("ury_held"))
            or cint(row.get("custom_is_modifier"))
            or row.get("custom_modifiers_json")
            or row.get("custom_bundle_overrides_json")
            for row in saved
        ):
            by_name = {row.name: row for row in saved}
            current_items = [
                dict(
                    item_code=row.item_code,
                    item_name=row.item_name,
                    qty=row.qty,
                    comments=row.get("comment") or "",
                    reservation_line_key=row.get("reservation_line_key") or row.name,
                    custom_parent_line_key=row.get("custom_parent_line_key") or None,
                    custom_course=row.get("custom_course"),
                    custom_seat_no=cint(row.get("custom_seat_no")),
                    custom_line_role=row.get("custom_line_role") or "Standard",
                    custom_is_modifier=cint(row.get("custom_is_modifier")),
                    custom_modifier_prefix=row.get("custom_modifier_prefix") or "",
                    custom_modifiers_json=row.get("custom_modifiers_json") or "",
                    custom_bundle_overrides_json=row.get("custom_bundle_overrides_json") or "",
                    custom_inherit_parent_routing=cint(row.get("custom_inherit_parent_routing", 1)),
                )
                for row in saved
                if not cint(row.get("ury_held"))
            ]
            baseline = []
            for row in previous_items:
                child = by_name.get(row.get("name"))
                if child and cint(child.get("ury_held")):
                    continue
                key = child.get("reservation_line_key") if child else None
                merged = dict(row, reservation_line_key=key or _line_ref(row))
                if child:
                    for fld, default in (
                        ("custom_parent_line_key", None),
                        ("custom_course", None),
                        ("custom_seat_no", 0),
                        ("custom_line_role", "Standard"),
                        ("custom_is_modifier", 0),
                        ("custom_modifier_prefix", ""),
                        ("custom_modifiers_json", ""),
                        ("custom_bundle_overrides_json", ""),
                        ("custom_inherit_parent_routing", 1),
                    ):
                        if fld not in merged or merged[fld] in (None, ""):
                            val = child.get(fld)
                            merged[fld] = default if val is None else val
                baseline.append(merged)
            previous_items = baseline

    # Diff current vs previous items PER STABLE LINE (see _line_keyed_items),
    # not per item_code. Two lines of the same item_code (different
    # comments/courses, or a plain duplicate) are now tracked as distinct
    # lines, so a qty change/removal on one line can never be attributed to
    # the other. See sa-architecture-closure.
    current_lines = _line_keyed_items(current_items)
    previous_lines = _line_keyed_items(previous_items)

    positive_qty_items = []
    negative_qty_items = []

    for key, cur in current_lines.items():
        prev = previous_lines.get(key)
        if prev and cur.get("raw_line_key") and (
            (cur.get("custom_course") and cur.get("custom_course") != prev.get("custom_course"))
            or cur.get("custom_seat_no") != prev.get("custom_seat_no")
        ):
            frappe.throw(coded_message(
                "KOT-PLACEMENT-LOCKED",
                _("Seat and course cannot be changed after an item has been sent to the kitchen."),
            ))
        prev_qty = flt(prev["qty"]) if prev and prev["comments"] == cur["comments"] else 0
        # Round to the site precision so float subtraction residue (for
        # example 0.30000000000000004 - 0.3) is not read as a quantity change.
        delta = flt(
            flt(cur["qty"]) - prev_qty,
            frappe.get_precision("URY KOT Items", "quantity"),
        )
        if delta == 0:
            continue
        item = dict(cur)
        item["qty"] = delta
        if delta > 0:
            positive_qty_items.append(item)
        else:
            negative_qty_items.append(item)

    removed_item = []
    for key, prev in previous_lines.items():
        if flt(prev["qty"]) <= 0:
            continue
        if key in current_lines and current_lines[key]["comments"] == prev["comments"]:
            continue
        item = dict(prev)
        item["qty"] = -flt(prev["qty"])
        removed_item.append(item)

    pos_profile_id = pos_invoice.pos_profile
    pos_profile = frappe.get_doc("POS Profile", pos_profile_id)
    kot_naming_series = pos_profile.custom_kot_naming_series
    cancel_kot_naming_series = ("CNCL-" + kot_naming_series) if kot_naming_series else None
    if not kot_naming_series and (not require_routing or negative_qty_items or removed_item):
        frappe.throw(_("Configure a kitchen ticket naming series for this outlet."))

    from ury.ury.api.ury_waiter_print import print_combined_waiter_order_slip

    total_cancel_items = negative_qty_items + removed_item
    created_kot_names = []

    if positive_qty_items:
        created_kot_names.extend(
            process_items_for_kot(
                invoice_id,
                customer,
                restaurant_table,
                positive_qty_items,
                comments,
                pos_profile_id,
                kot_naming_series,
                "New Order",
                offline_printed=offline_printed,
                ignore_permissions=ignore_permissions,
                require_routing=require_routing,
            )
        )
    if total_cancel_items:
        created_cancel_kots = process_items_for_cancel_kot(
            invoice_id,
            customer,
            restaurant_table,
            total_cancel_items,
            cancel_reason or comments,
            pos_profile_id,
            cancel_kot_naming_series,
            "Partially cancelled",
            list(previous_lines.values()),
            void_reason_code=void_reason_code,
            ignore_permissions=ignore_permissions,
        )
        created_kot_names.extend(created_cancel_kots)
    else:
        created_cancel_kots = []

    if created_kot_names and cint(offline_printed) != 1:
        print_combined_waiter_order_slip(invoice_id, created_kot_names, restaurant_table)

    return created_cancel_kots


# Compare two arrays and return the items that are different
def compare_two_array(array_1, array_2):
    finalarray = []
    for index, x in enumerate(array_1):
        a = list(
            filter(
                lambda y: y["item_code"] == x["item_code"] and (y.get("comments") or "") == (x.get("comments") or "") and flt(y["qty"]) == flt(x["qty"]),
                array_2,
            )
        )
        if len(a) == 0:
            b = list(filter(lambda z: z["item_code"] == x["item_code"] and (z.get("comments") or "") == (x.get("comments") or ""), array_2))
            for qtb in b:
                x["qty"] = flt(x["qty"]) - flt(qtb["qty"])
            finalarray.append(x)
    return finalarray


# Get the items that have been removed from the second array compared to the first array
def get_removed_items(array_1, array_2):
    removed_objects = [
        obj
        for obj in array_1
        if (obj["item_code"], obj.get("comments") or "")
        not in [(x["item_code"], x.get("comments") or "") for x in array_2]
    ]
    return removed_objects
