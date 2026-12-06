"""Kitchen routing completeness at setup time, independent of station health."""

from collections import defaultdict
from contextlib import closing
from html import escape

import frappe
from frappe.utils import cint

from ury.brand import coded_message
from ury.ury.api.ury_kot_routing import (
    MAX_FAILOVER_HOPS,
    PRODUCTION_UNIT_DISABLED,
    ROUTING_AMBIGUOUS,
    ROUTING_FAILOVER_BRANCH_MISMATCH,
    ROUTING_FAILOVER_CYCLE,
    ROUTING_FAILOVER_EXHAUSTED,
    ROUTING_NOT_CONFIGURED,
    ROUTING_OVERRIDE_DOCTYPE,
    RoutingError,
    resolve_configured_units,
    valid_item_group_bounds,
)

_OVERRIDE_FIELDS = ("order_type", "room", "pos_profile")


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


def _configured_station_path(unit, branch, states):
    """Follow disabled stations only. Heartbeat and manual failover are runtime decisions."""
    path = set()
    while unit:
        if unit in path:
            raise RoutingError(ROUTING_FAILOVER_CYCLE)
        if len(path) > MAX_FAILOVER_HOPS:
            raise RoutingError(ROUTING_FAILOVER_EXHAUSTED)
        path.add(unit)
        if unit not in states:
            fields = ["enabled", "branch", "custom_failover_production_unit"]
            if frappe.get_meta("URY Production Unit").has_field("custom_backup_production_unit"):
                fields.append("custom_backup_production_unit")
            states[unit] = frappe.db.get_value("URY Production Unit", unit, fields, as_dict=True)
        state = states[unit]
        if not state:
            raise RoutingError(ROUTING_NOT_CONFIGURED)
        if state["branch"] != branch:
            raise RoutingError(ROUTING_FAILOVER_BRANCH_MISMATCH)
        if cint(state["enabled"]):
            return path
        unit = state.get("custom_failover_production_unit") or state.get("custom_backup_production_unit")
    raise RoutingError(PRODUCTION_UNIT_DISABLED)


def _lock_station_branches(branches):
    # Frappe already holds this station's document lock. A peer can hold its own
    # document lock while waiting here, so all subsequent station reads must be nonlocking.
    for branch in sorted({branch or "" for branch in branches}):
        if branch:
            frappe.db.get_value("Branch", branch, "name", for_update=True)
        else:
            frappe.db.get_value("DocType", "URY Production Unit", "name", for_update=True)


def _begin_station_edit(name, branches):
    _lock_station_branches(branches)
    db = frappe.db
    names = getattr(db, "_ury_edited_stations", None)
    if not names:
        names = db._ury_edited_stations = set()
        db.after_commit.add(names.clear)
        db.after_rollback.add(names.clear)
    names.add(name)


def _branch_station_view(branch, *, failover_target=None):
    """Combine committed peer routes with this writer's own station rows.

    The branch lock is held through commit. The reader takes one nonlocking
    snapshot after acquiring it. For stations touched by this transaction, the
    writer's actual rows also reflect uncommitted saves, deletes and savepoint rollbacks.
    """
    meta = frappe.get_meta("URY Production Unit")
    backup = "u.custom_backup_production_unit" if meta.has_field("custom_backup_production_unit") else "NULL"
    sql = f"""
        SELECT u.name, u.enabled, u.custom_failover_production_unit, {backup}, g.item_group
        FROM `tabBranch` b
        LEFT JOIN `tabURY Production Unit` u ON u.branch = b.name
        LEFT JOIN `tabURY Production Item Groups` g ON g.parent = u.name AND g.parenttype = 'URY Production Unit'
        WHERE b.name = %s
        ORDER BY u.name, g.idx
    """
    if frappe.db.db_type == "postgres":
        sql = sql.replace("`", '"')
    local = frappe.db.sql(sql, (branch,))
    edited = getattr(frappe.db, "_ury_edited_stations", set())
    with closing(frappe.db.get_connection()) as reader, closing(reader.cursor()) as cursor:
        if failover_target and frappe.db.db_type == "postgres":
            cursor.execute("START TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        else:
            if failover_target:
                cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
            cursor.execute("START TRANSACTION READ ONLY")
        cursor.execute(sql, (branch,))
        states, groups = _merge_station_rows(branch, cursor.fetchall(), local, edited)
        if failover_target:
            _read_foreign_failover_owners(cursor, states, branch, failover_target, edited)
        reader.rollback()
    return states, groups


def _read_foreign_failover_owners(cursor, states, branch, proposed_target, edited):
    # A missing hop can be a deleted station or a station in another branch.
    # Resolve its owner in the same snapshot used for the rest of the chain.
    targets = {proposed_target}
    targets.update(state["custom_failover_production_unit"] or state["custom_backup_production_unit"]
                   for state in states.values() if state)
    missing = tuple(sorted(name for name in targets if name and not states.get(name)))
    if not missing:
        return
    placeholders = ", ".join(["%s"] * len(missing))
    table = '"tabURY Production Unit"' if frappe.db.db_type == "postgres" else "`tabURY Production Unit`"
    sql = f"SELECT name, branch FROM {table} WHERE name IN ({placeholders})"
    cursor.execute(sql, missing)
    owners = {name: owner for name, owner in cursor.fetchall() if name not in edited}
    if edited.intersection(missing):
        owners.update((name, owner) for name, owner in frappe.db.sql(sql, missing) if name in edited)
    for name, owner in owners.items():
        if owner and owner != branch:
            states[name] = {"branch": owner}


def _merge_station_rows(branch, committed, local, edited):
    if committed:
        rows = [r for r in committed if r[0] not in edited]
        rows.extend(r for r in local if r[0] in edited)
    else:
        # Even a committed empty branch produces a LEFT JOIN row. This branch
        # and its catalog are still private to the transaction that created them.
        rows = local

    # A peer absent from the committed view must not reappear via a lookup
    # against the writer's older repeatable-read snapshot.
    states = {row[0]: None for row in local if row[0]}
    groups = defaultdict(list)
    for name, enabled, failover, backup_unit, group in rows:
        if name:
            states[name] = dict(branch=branch, enabled=enabled, custom_failover_production_unit=failover,
                                custom_backup_production_unit=backup_unit)
            if group and name not in groups[group]:
                groups[group].append(name)
    return states, groups


def routing_status(branch, item_codes, *, through_station=None, removed_station=None,
                   lock_stations=False, station_view=None, **scope):
    """Report configured kitchen routes, optionally selecting working paths through a station."""
    company = frappe.db.get_value("Branch", branch, "company")
    result = []
    if station_view is None and (lock_stations or removed_station):
        _lock_station_branches([branch])
        station_view = _branch_station_view(branch)
    states, mappings = station_view if station_view is not None else ({}, None)
    if removed_station:
        states = {**states, removed_station: None}
        mappings = {group: remaining for group, units in mappings.items()
                    if (remaining := [u for u in units if u != removed_station])}
    for code in sorted(set(item_codes)):
        row = dict(item_code=code, item_group=frappe.db.get_value("Item", code, "item_group"),
                   routed=False, tier=None, matched_group=None, units=[], reason_code=None)
        try:
            units, tier, group = resolve_configured_units(
                code, company, branch, skip_direct_retail=True, units_by_group=mappings, **scope
            )
            row.update(tier=tier, matched_group=group, units=units)
            if tier == "direct_retail":
                continue
            path = set()
            for unit in units:
                path.update(_configured_station_path(unit, branch, states))
            if through_station and through_station not in path:
                continue
            row["routed"] = bool(units)
        except RoutingError as exc:
            if through_station:
                continue
            row["reason_code"] = exc.reason_code
        result.append(row)
    return result


def guard_mode():
    if any(frappe.flags.get(flag) for flag in ("in_install", "in_migrate", "in_patch")):
        return "Warn"
    value = frappe.db.get_single_value("URY Production Settings", "unrouted_menu_item_guard")
    return "Warn" if value == "Warn" else "Block"


def enforce(branch, item_codes, *, warn_only=False, overrides_only=False, **routing_options):
    if not item_codes:
        return
    gaps = defaultdict(list)
    for row in routing_status(branch, item_codes, **routing_options):
        if overrides_only and row["tier"] != "override" and row["reason_code"] != ROUTING_AMBIGUOUS:
            continue
        if not row["routed"]:
            gaps[row["item_group"] or "(no group)"].append(row["item_code"])
    if gaps:
        lines = []
        for group, items in sorted(gaps.items()):
            detail = ", ".join(escape(i) for i in items[:10])
            if len(items) > 10:
                detail += f" +{len(items) - 10} more"
            lines.append(f"{escape(group)}: {detail}")
        location = escape(branch or "(no branch)")
        context = ", ".join(escape(routing_options[key]) for key in _OVERRIDE_FIELDS if routing_options.get(key))
        if context:
            location += f" ({context})"
        message = coded_message("MENU-ITEM-NO-STATION", f"Missing kitchen routing in {location}. "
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
        _enforce_menu_contexts(branch, changed, unchanged - changed)


def _enforce_menu_contexts(branch, changed, unchanged=()):
    for scope in _override_contexts(branch):
        enforce(branch, changed, overrides_only=bool(scope), **scope)
        enforce(branch, unchanged, overrides_only=bool(scope), warn_only=True, **scope)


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


def _restaurant_menus(doc):
    menus = {doc.get("active_menu")}
    for flag, table in (("room_wise_menu", "menu_for_room"), ("order_type_wise_menu", "order_type_menu")):
        if cint(doc.get(flag)):
            menus.update(row.menu for row in doc.get(table) or [])
    menus.update(row.menu for row in doc.get("custom_serving_periods") or [] if cint(row.enabled))
    return {menu for menu in menus if menu}


def validate_restaurant(doc):
    menus = _restaurant_menus(doc)
    if not menus:
        return
    old = doc.get_doc_before_save()
    if old and old.branch == doc.branch:
        menus -= _restaurant_menus(old)
    if menus:
        enabled = frappe.get_all("URY Menu", filters={"name": ["in", sorted(menus)], "enabled": 1}, pluck="name")
        if enabled:
            codes = frappe.get_all("URY Menu Item", filters={
                "parenttype": "URY Menu", "parent": ["in", enabled], "disabled": 0,
            }, pluck="item")
            _enforce_menu_contexts(doc.branch, codes)


def check_branch_coverage(branch):
    _enforce_menu_contexts(branch, live_menu_items(branch))


def _station_target(unit):
    return getattr(unit, "custom_failover_production_unit", None) or getattr(unit, "custom_backup_production_unit", None)


def _subtree_groups(name, lft, rgt):
    groups = {name}
    if valid_item_group_bounds(lft, rgt):
        descendants = frappe.get_all(
            "Item Group", filters=[["lft", ">=", lft], ["rgt", ">", 0], ["rgt", "<=", rgt]],
            fields=["name", "lft", "rgt"],
        )
        groups.update(row["name"] for row in descendants if valid_item_group_bounds(row["lft"], row["rgt"]))
    return groups


def _stash_added_station_groups(doc, added, view):
    live = live_menu_items(doc.branch)
    if not live:
        return
    groups = set(added)
    for row in frappe.get_all("Item Group", filters={"name": ["in", sorted(added)]}, fields=["name", "lft", "rgt"]):
        groups.update(_subtree_groups(row["name"], row["lft"], row["rgt"]))
    candidates = frappe.get_all("Item", filters={"name": ["in", live], "item_group": ["in", sorted(groups)]}, pluck="name")
    # These items can switch away from another station when a nearer mapping is saved.
    rows = routing_status(doc.branch, candidates, station_view=view or _branch_station_view(doc.branch))
    codes = {r["item_code"] for r in rows if r["routed"] and r["tier"] == "item_group"}
    if codes:
        doc.flags.station_routes.append((doc.branch, codes, {}))


def _override_contexts(branch):
    yield {}
    if frappe.db.exists("DocType", ROUTING_OVERRIDE_DOCTYPE):
        rows = frappe.db.get_all(ROUTING_OVERRIDE_DOCTYPE, filters={"branch": branch, "active": 1},
                                 fields=list(_OVERRIDE_FIELDS), as_list=True, distinct=True, order_by="")
        scopes = {tuple(value or "" for value in row) for row in rows}
        for values in sorted(scopes):
            if any(values):
                yield {field: value for field, value in zip(_OVERRIDE_FIELDS, values, strict=True) if value}


def check_override(doc):
    if not cint(doc.active):
        return
    codes = live_menu_items(doc.branch)
    if doc.item:
        codes = [doc.item] if doc.item in codes else []
    if doc.item_group and codes:
        codes = frappe.get_all("Item", filters={"name": ["in", codes], "item_group": doc.item_group}, pluck="name")
    scope = {field: doc.get(field) for field in _OVERRIDE_FIELDS if doc.get(field)}
    enforce(doc.branch, codes, **scope)


def _affected_station_routes(branch, station, view):
    live = live_menu_items(branch)
    if live:
        for scope in _override_contexts(branch):
            rows = routing_status(branch, live, through_station=station, station_view=view, **scope)
            # All non-override tiers are independent of order type, room and profile.
            codes = {row["item_code"] for row in rows if row["routed"] and (not scope or row["tier"] == "override")}
            if codes:
                yield branch, codes, scope


def check_station_deletion(doc):
    _begin_station_edit(doc.name, [doc.branch])
    view = _branch_station_view(doc.branch)
    for branch, codes, scope in _affected_station_routes(doc.branch, doc.name, view):
        enforce(branch, codes, removed_station=doc.name, station_view=view, **scope)


def validate_station_edit(doc):
    view = stash_station(doc)
    if view is None:
        return
    states, _ = view
    target = _station_target(doc)
    path = [doc.name or doc.production]
    while target:
        chain = " -> ".join([*path, target])
        if target in path:
            raise RoutingError(ROUTING_FAILOVER_CYCLE, f"Circular station failover detected: {chain}")
        if len(path) > MAX_FAILOVER_HOPS:
            raise RoutingError(ROUTING_FAILOVER_EXHAUSTED,
                               f"Station failover exceeded maximum {MAX_FAILOVER_HOPS} hops: {chain}")

        state = states.get(target)
        if not state:
            raise RoutingError(ROUTING_NOT_CONFIGURED, f"No failover station {target} in branch {doc.branch}")
        if state["branch"] != doc.branch:
            raise RoutingError(ROUTING_FAILOVER_BRANCH_MISMATCH,
                               f"Failover station {target} belongs to branch {state['branch']}, not {doc.branch}")
        path.append(target)
        target = state.get("custom_failover_production_unit") or state.get("custom_backup_production_unit")


def stash_station(doc):
    """Lock the edit, stash affected routes, and return the branch view for checking any failover link."""
    old = doc.get_doc_before_save()
    doc.flags.routing_items = {}
    doc.flags.station_routes = []
    groups = {r.item_group for r in doc.item_groups if r.item_group}
    previous = {r.item_group for r in old.item_groups if r.item_group} if old else set()
    target = _station_target(doc)
    if old and (old.branch == doc.branch and previous == groups and cint(old.enabled) == cint(doc.enabled)
                and not target and not _station_target(old)):
        return
    _begin_station_edit(doc.name, [old.branch, doc.branch] if old else [doc.branch])
    branch_view = _branch_station_view(doc.branch, failover_target=target) if target else None
    if old:
        loses_station = not cint(doc.enabled) and (cint(old.enabled) or _station_target(old) != target)
        if previous - groups or old.branch != doc.branch or loses_station:
            view = branch_view if old.branch == doc.branch and branch_view else _branch_station_view(old.branch)
            if old.branch != doc.branch:
                for source, state in view[0].items():
                    if state and cint(state["enabled"]) and (
                        state["custom_failover_production_unit"] or state["custom_backup_production_unit"]
                    ) == doc.name:
                        raise RoutingError(ROUTING_FAILOVER_BRANCH_MISMATCH,
                                           f"Station {source} in branch {old.branch} uses {doc.name} as its failover")
            doc.flags.station_routes = list(_affected_station_routes(old.branch, doc.name, view))

    added = groups - previous if old and old.branch == doc.branch else groups
    if added and not cint(doc.enabled):
        _stash_added_station_groups(doc, added, branch_view)
    return branch_view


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
        groups = _subtree_groups(doc.name, getattr(old, "lft", None), getattr(old, "rgt", None))
        items = frappe.get_all("Item", filters={"item_group": ["in", sorted(groups)]}, pluck="name")
        _stash_live(doc, set(items))


def check_stashed(doc, method=None):
    for branch, codes in (getattr(doc.flags, "routing_items", None) or {}).items():
        enforce(branch, codes)
    views = {}
    for branch, codes, scope in getattr(doc.flags, "station_routes", None) or []:
        if branch not in views:
            views[branch] = _branch_station_view(branch)
        enforce(branch, codes, station_view=views[branch], **scope)
