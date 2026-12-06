"""Kitchen routing completeness at setup time, independent of station health."""

from collections import defaultdict
from html import escape

import frappe
from frappe.utils import cint

from ury.brand import coded_message
from ury.ury.api.ury_kot_routing import (
    PRODUCTION_UNIT_DISABLED,
    ROUTING_NOT_CONFIGURED,
    RoutingError,
    resolve_configured_units,
    valid_item_group_bounds,
)


def live_menu_items(branch):
    """Return unique active item codes on the branch's own and operational menus."""
    from ury.ury.api.ury_availability import _branch_menu_items

    codes = {row["item"] for row in _branch_menu_items(branch)}
    menus = frappe.get_all("URY Menu", filters={"branch": branch, "enabled": 1}, pluck="name")
    if menus:
        codes.update(frappe.get_all("URY Menu Item", filters={
            "parent": ["in", menus], "parenttype": "URY Menu", "disabled": 0,
        }, pluck="item"))
    return sorted(codes)


def routing_status(branch, item_codes):
    """Return one configuration diagnostic per kitchen item, omitting direct retail."""
    company = frappe.db.get_value("Branch", branch, "company")
    result = []
    for code in sorted(set(item_codes)):
        row = dict(item_code=code, item_group=frappe.db.get_value("Item", code, "item_group"),
                   routed=False, tier=None, matched_group=None, units=[], reason_code=None)
        try:
            units, tier, group = resolve_configured_units(code, company, branch, skip_direct_retail=True)
            row.update(tier=tier, matched_group=group, units=units)
            if tier == "direct_retail":
                continue
            for unit in units:
                state = frappe.db.get_value("URY Production Unit", unit, [
                    "enabled", "branch", "custom_failover_production_unit",
                ], as_dict=True)
                if not state or state["branch"] != branch:
                    raise RoutingError(ROUTING_NOT_CONFIGURED)
                if not cint(state["enabled"]) and not state.get("custom_failover_production_unit"):
                    raise RoutingError(PRODUCTION_UNIT_DISABLED)
            row["routed"] = bool(units)
        except RoutingError as exc:
            row["reason_code"] = exc.reason_code
        result.append(row)
    return result


def guard_mode():
    if any(frappe.flags.get(flag) for flag in ("in_install", "in_migrate", "in_patch")):
        return "Warn"
    value = frappe.db.get_single_value("URY Production Settings", "unrouted_menu_item_guard")
    return "Warn" if value == "Warn" else "Block"


def enforce(branch, item_codes, *, warn_only=False):
    if not item_codes:
        return
    gaps = defaultdict(list)
    for row in routing_status(branch, item_codes):
        if not row["routed"]:
            gaps[row["item_group"] or "(no group)"].append(row["item_code"])
    if gaps:
        lines = []
        for group, items in sorted(gaps.items()):
            detail = ", ".join(escape(i) for i in items[:10])
            if len(items) > 10:
                detail += f" +{len(items) - 10} more"
            lines.append(f"{escape(group)}: {detail}")
        message = coded_message("MENU-ITEM-NO-STATION", f"Missing kitchen routing in {escape(branch or '(no branch)')}. "
                                + "<br>".join(lines) + ". Map the group or item to an enabled production unit.")
        if warn_only or guard_mode() == "Warn":
            frappe.msgprint(message, indicator="orange")
        else:
            frappe.throw(message)


def validate_menu(doc):
    if not doc.enabled or getattr(doc.flags, "skip_kitchen_routing_check", False):
        return
    old = doc.get_doc_before_save()
    previous = set()
    if old and old.enabled and old.branch == doc.branch:
        previous = {(r.name, r.item) for r in old.items if not r.disabled}
    changed, unchanged = set(), set()
    for row in doc.items:
        if not row.disabled:
            target = unchanged if (row.name, row.item) in previous else changed
            target.add(row.item)
    branches = {doc.branch}
    if old and getattr(doc, "name", None):
        branches.update(_serving_branches(doc.name, enabled=doc.enabled))
    for branch in sorted(branches):
        enforce(branch, changed)
        enforce(branch, unchanged - changed, warn_only=True)


def _serving_branches(menu, *, enabled=None):
    """Include branches that select another branch's menu for live service."""
    # During validate, use the pending menu state (including re-enabling a menu).
    if enabled is None:
        enabled = frappe.db.get_value("URY Menu", menu, "enabled")
    if not cint(enabled):
        return set()
    branches = set(frappe.get_all("URY Restaurant", filters={"active_menu": menu}, pluck="branch"))
    periods = frappe.get_all("URY Restaurant Serving Period", filters={
        "menu": menu, "parenttype": "URY Restaurant", "enabled": 1,
    }, pluck="parent")
    if periods:
        branches.update(frappe.get_all("URY Restaurant", filters={"name": ["in", periods]}, pluck="branch"))
    for table, flag in (("Menu for Room", "room_wise_menu"), ("Order Type Menu", "order_type_wise_menu")):
        parents = frappe.get_all(table, filters={"menu": menu, "parenttype": "URY Restaurant"}, pluck="parent")
        if parents:
            branches.update(frappe.get_all("URY Restaurant", filters={
                "name": ["in", parents], flag: 1,
            }, pluck="branch"))
    return branches - {None, ""}


def check_branch_coverage(branch):
    enforce(branch, live_menu_items(branch))


def stash_station(doc):
    old = doc.get_doc_before_save()
    doc.flags.routing_items = {}
    if not old:
        return
    removed = {r.item_group for r in old.item_groups} - {r.item_group for r in doc.item_groups}
    disabled = (not doc.enabled and not getattr(doc, "custom_failover_production_unit", None)
                and (old.enabled or getattr(old, "custom_failover_production_unit", None)))
    if removed or old.branch != doc.branch or disabled:
        rows = routing_status(old.branch, live_menu_items(old.branch))
        doc.flags.routing_items[old.branch] = [r["item_code"] for r in rows if r["routed"] and doc.name in r["units"]]


def _stash_live(doc, candidates):
    if not candidates:
        return
    for branch in frappe.get_all("Branch", pluck="name"):
        affected = candidates.intersection(live_menu_items(branch))
        if affected:
            doc.flags.routing_items[branch] = affected


def stash_item(doc, method=None):
    doc.flags.routing_items = {}
    old = doc.get_doc_before_save()
    if old and old.item_group != doc.item_group:
        _stash_live(doc, {doc.name})


def stash_item_group(doc, method=None):
    doc.flags.routing_items = {}
    old = doc.get_doc_before_save()
    if old and old.parent_item_group != doc.parent_item_group:
        groups = [doc.name]
        lft, rgt = getattr(old, "lft", None), getattr(old, "rgt", None)
        if valid_item_group_bounds(lft, rgt):
            groups = frappe.get_all("Item Group", filters={"lft": [">=", lft], "rgt": ["<=", rgt]}, pluck="name")
        items = frappe.get_all("Item", filters={"item_group": ["in", groups]}, pluck="name")
        _stash_live(doc, set(items))


def check_stashed(doc, method=None):
    for branch, codes in (getattr(doc.flags, "routing_items", None) or {}).items():
        enforce(branch, codes)
