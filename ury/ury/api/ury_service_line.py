import frappe

from frappe.utils import get_datetime
from ury.ury.api.ury_dashboard import _business_day_bounds, _day_window, _outlet_clock, dashboard_scope
from ury.ury.api.kitchen_ticket_history import owned_kots
from ury.ury.api.seating_membership import ALL_BRANCHES_VERSION, service_branch_version, table_checks


def _active_tickets(scope, check):
	return owned_kots(frappe, check, active=True, fields=["order_status"],
	                  scope_filters=lambda filters: scope.scoped_filters("URY KOT", filters, kitchen=True))


def _other_check_in_kitchen(scope, table, current):
	names = table_checks(frappe, table) - {current}
	if not names:
		return False
	filters = {"name": ("in", sorted(names)), "branch": table.branch, "docstatus": ("in", [0, 1])}
	checks = frappe.get_all(
		"POS Invoice", filters=scope.scoped_filters("POS Invoice", filters), fields=["name", "ury_applied_rounds"]
	)
	return any(ticket.order_status != "Served" for check in checks
	           for ticket in _active_tickets(scope, check))


def service_line_cache_key(scope):
	branches = (scope.branch,) if isinstance(scope.branch, str) else scope.branch
	pending = getattr(frappe.local, "service_line_dirty_branches", None)
	if pending and (not branches or pending.intersection(branches)):
		# A panel read by the writer must neither consume nor publish shared data.
		return None
	keys = [service_branch_version(branch) for branch in branches] if branches else [ALL_BRANCHES_VERSION]
	versions = tuple(frappe.cache().get_value(key, use_local_cache=False) for key in keys)
	return f"ury_dashboard_service_line:{scope.tier}:{scope.cache_scope}:{versions!r}"


@frappe.whitelist(methods=["GET"])
def get_service_line(branch=None):
	scope = dashboard_scope(branch)
	cache_key = service_line_cache_key(scope)
	cached = frappe.cache().get_value(cache_key) if cache_key else None
	if cached is not None:
		return cached

	tables = frappe.get_all(
		"URY Table",
		filters=scope.table_filters,
		fields=["name", "branch", "occupied", "is_take_away", "seating_checks"],
		order_by="name",
	)

	now = get_datetime()
	result = []
	for t in tables:
		if t.is_take_away:
			continue

		if not t.occupied:
			result.append({"table": t.name, "stage": "open", "minutes": None})
			continue

		minutes = None
		params = {"table": t.name, "table_branch": t.branch}
		invoice = frappe.db.sql(
			f"""
			SELECT name, creation, invoice_printed, ury_applied_rounds FROM `tabPOS Invoice` inv
			WHERE restaurant_table = %(table)s AND inv.branch = %(table_branch)s AND docstatus = 0
			{scope.row_sql("inv", params)}
			ORDER BY creation DESC LIMIT 1
			""",
			params,
			as_dict=True,
		)

		# A printed draft may outlive its seating, even after the new party pays.
		if invoice and invoice[0].get("invoice_printed"):
			members = table_checks(frappe, t)
			if invoice[0].name not in members:
				filters = {"name": ("in", sorted(members)), "branch": t.branch, "docstatus": 0}
				invoice = frappe.get_all(
					"POS Invoice", filters=scope.scoped_filters("POS Invoice", filters),
					fields=["name", "creation", "ury_applied_rounds"], order_by="creation desc", limit=1,
				) if members else []

		stage = "seated"
		if invoice:
			minutes = max(0, int((now - get_datetime(invoice[0].creation)).total_seconds() // 60))
			kot = _active_tickets(scope, invoice[0])
			if kot:
				stage = "fired" if any(row.order_status != "Served" for row in kot) else "served"

		if stage != "fired" and _other_check_in_kitchen(scope, t, invoice[0].name if invoice else None):
			stage = "fired"

		if minutes is not None and minutes > 75:
			stage = "over"

		result.append({"table": t.name, "stage": stage, "minutes": minutes})

	if cache_key:
		frappe.cache().set_value(cache_key, result, expires_in_sec=15)
	return result


def _bin_actual_qty(item_code, warehouse=None):
	"""Total Bin actual_qty for an item, optionally scoped to the permitted warehouses.

	Uses get_all + Python sum (valid on Frappe v15 and v16; v16 rejects
	aggregate expressions as get_value/get_all fields).
	"""
	filters = {"item_code": item_code}
	if warehouse:
		filters["warehouse"] = warehouse
	return float(sum(frappe.get_all("Bin", filters=filters, pluck="actual_qty")))


@frappe.whitelist(methods=["GET"])
def get_running_low(branch=None):
	scope = dashboard_scope(branch)
	cache_key = f"ury_dashboard_running_low:{scope.tier}:{scope.cache_scope}"
	cached = frappe.cache().get_value(cache_key)
	if cached is not None:
		return cached

	now = get_datetime()
	stamp = "TIMESTAMP(inv.`posting_date`, inv.`posting_time`)"
	join, rate_column = "", ""
	if not isinstance(scope.branch, str):
		sold_params = {"site_now": now}
		join, window = _day_window("inv.branch", stamp, sold_params)
		elapsed = f"GREATEST(TIME_TO_SEC(TIME({_outlet_clock('%(site_now)s')})) / 3600, 0.5)"
		rate_column = f", SUM(ii.qty / {elapsed}) AS sell_rate"
	else:
		start, end = _business_day_bounds(scope.branch, now=now)
		hours_elapsed = max((now - start).total_seconds() / 3600, 0.5)
		sold_params = {"start": start, "end": end}
		window = f"{stamp} >= %(start)s AND {stamp} < %(end)s"

	sold_conditions = "inv.docstatus = 1 AND item.is_stock_item = 1 AND " + window + scope.row_sql("inv", sold_params)
	sold_rows = frappe.db.sql(
		f"""
		SELECT ii.`item_code` AS item_code, ii.`item_name` AS item_name, SUM(ii.`qty`) AS qty_sold {rate_column}
		FROM `tabPOS Invoice Item` ii
		JOIN `tabPOS Invoice` inv ON inv.`name` = ii.`parent`
		JOIN `tabItem` item ON item.`name` = ii.`item_code`
		{join}
		WHERE {sold_conditions}
		GROUP BY ii.`item_code`, ii.`item_name`
		HAVING qty_sold > 0
		ORDER BY qty_sold DESC
		LIMIT 20
		""",
		sold_params,
		as_dict=True,
	)

	warehouse = None
	if sold_rows and (scope.branch or scope.pos_profiles):
		warehouses = frappe.get_all("POS Profile", filters=scope.scoped_filters("POS Profile", {}), pluck="warehouse")
		warehouse = ["in", sorted({name for name in warehouses if name})]

	result = []
	for row in sold_rows:
		actual_qty = _bin_actual_qty(row.item_code, warehouse)

		data_quality_issue = actual_qty < 0
		remaining = max(actual_qty, 0)

		sell_rate_per_hour = float(row.sell_rate) if not isinstance(scope.branch, str) else row.qty_sold / hours_elapsed
		eta_minutes = round((remaining / sell_rate_per_hour) * 60) if sell_rate_per_hour > 0 else None

		result.append({
			"item_code": row.item_code,
			"item_name": row.item_name,
			"remaining": remaining,
			"qty_sold_today": row.qty_sold,
			"eta_minutes": eta_minutes,
			"data_quality_issue": data_quality_issue,
		})

	result.sort(key=lambda r: (r["eta_minutes"] is None, r["eta_minutes"]))

	frappe.cache().set_value(cache_key, result[:6], expires_in_sec=60)
	return result[:6]
