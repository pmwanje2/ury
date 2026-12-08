from datetime import timedelta

import frappe

from ury.ury_pos.outlet_context import outlet_permission_limits, outlet_permitted
from ury.ury.api.branch_ownership import all_branch_companies
from ury.ury.api.ury_dashboard import (
	dashboard_scope, dashboard_stats_for_scope, visible_outlet_pairs,
)

# Masters the Desk-free dashboard (frontend/src) reads through get_module_records.
MODULE_RECORD_DOCTYPES = frozenset((
	"Dining Area Type",
	"Branch", "Company", "Cost Center", "Customer", "Item", "Item Group",
	"Network Printer Settings", "POS Profile", "URY Item Production Configuration", "URY Menu",
	"URY Menu Course", "URY Production Department", "URY Production Unit", "URY Restaurant",
	"URY Room", "URY Self Ordering Profile", "URY Table", "User", "Warehouse",
))


def _outlet_counts(scope):
	pairs = scope.branch_companies or all_branch_companies()
	if not pairs:
		return {}
	params = {"pairs": pairs}
	profile_filter = ""
	if scope.pos_profiles:
		params["profiles"] = (scope.pos_profiles,) if isinstance(scope.pos_profiles, str) else scope.pos_profiles
		profile_filter = "AND p.name IN %(profiles)s"

	# An explicit applicable-users list replaces branch membership for that till.
	cashiers = frappe.db.sql(f"""
		SELECT DISTINCT p.name AS pos_profile, p.branch, p.company, u.name AS user
		FROM `tabPOS Profile` p
		LEFT JOIN `tabPOS Profile User` assigned ON assigned.parent = p.name
		    AND assigned.parenttype = 'POS Profile' AND assigned.parentfield = 'applicable_for_users'
		LEFT JOIN `tabURY User` staff ON assigned.name IS NULL
		    AND staff.parenttype = 'Branch' AND staff.parent = p.branch AND staff.parentfield = 'user'
		LEFT JOIN `tabRole Permitted` billing ON billing.parent = p.name
		    AND billing.parenttype = 'POS Profile' AND billing.parentfield = 'role_allowed_for_billing'
		LEFT JOIN `tabHas Role` r ON r.parent = COALESCE(assigned.user, staff.user)
		    AND r.parenttype = 'User' AND r.parentfield = 'roles'
		LEFT JOIN `tabUser` u ON u.name = COALESCE(assigned.user, staff.user) AND u.enabled = 1
		    AND (r.role = billing.role OR (billing.name IS NULL
		         AND (assigned.user IS NOT NULL OR r.role IN ('Cashier', 'URY Cashier'))))
		WHERE p.disabled = 0 AND (p.branch, p.company) IN %(pairs)s {profile_filter}
	""", params, as_dict=True)
	menu_pairs = visible_outlet_pairs(pairs, ("URY Menu", "URY Menu Item", "Item"))
	items = frappe.db.sql("""
		SELECT COUNT(DISTINCT menu.name) AS outlets, COUNT(DISTINCT item.name) AS members
		FROM `tabURY Menu` menu
		LEFT JOIN `tabURY Menu Item` entry ON entry.parent = menu.name AND entry.parenttype = 'URY Menu'
		    AND entry.parentfield = 'items' AND entry.disabled = 0
		LEFT JOIN `tabItem` item ON item.name = entry.item AND item.disabled = 0 AND item.is_sales_item = 1
		WHERE menu.enabled = 1 AND menu.branch IN %(branches)s
	""", {"branches": tuple(branch for branch, _ in menu_pairs)}, as_dict=True) if menu_pairs else []
	limits = {user: outlet_permission_limits(user) for user in {row.user for row in cashiers if row.user}}
	counts = {}
	if cashiers or scope.branch:
		counts["active_cashiers"] = len({row.user for row in cashiers if row.user and
		                                 outlet_permitted(limits[row.user], row.company, row.branch, row.pos_profile)})
	if not menu_pairs:
		counts["total_menu_items"] = 0
	elif items and (items[0].outlets or scope.branch):
		counts["total_menu_items"] = items[0].members
	return counts


@frappe.whitelist()
def get_dashboard_summary(branch=None, company=None):
	"""Management Service Board summary.

	Core sales/table metrics come from ``get_dashboard_stats`` (same source as
	the POS dashboard). Supplemental counts stay management-only.
	"""
	scope = dashboard_scope(branch, company)
	stats = dashboard_stats_for_scope(scope)
	table_filters = scope.table_filters
	kot_filters = scope.scoped_filters("URY KOT", {"docstatus": 0, **table_filters}, kitchen=True)

	total_tables = stats.get("total_tables")
	if total_tables is None:
		total_tables = (
			frappe.db.count("URY Table", table_filters or {})
			if frappe.db.exists("DocType", "URY Table")
			else 0
		)

	pending_kitchen_orders = (
		frappe.db.count("URY KOT", kot_filters)
		if frappe.db.exists("DocType", "URY KOT")
		else 0
	)

	if scope.tier == "ops":
		return {
			"occupied_tables": stats["active_tables"],
			"total_tables": total_tables,
			"pending_kitchen_orders": pending_kitchen_orders,
			"figures_hidden": True,
		}

	return {
		**_outlet_counts(scope),
		"today_sales": stats.get("todays_sales") or 0,
		"today_orders": stats.get("orders_today") or 0,
		"occupied_tables": stats.get("active_tables") or 0,
		"total_tables": total_tables or 0,
		"avg_order_value": stats.get("avg_order_value") or 0,
		"currency": stats.get("currency"),
		"currency_breakdown": stats.get("currency_breakdown") or [],
		"pending_kitchen_orders": pending_kitchen_orders,
	}


@frappe.whitelist()
def get_dashboard_charts(branch=None, company=None):
	scope = dashboard_scope(branch, company, managers_only=True)
	params = {"site_day": frappe.utils.today()}
	where = scope.row_sql("inv", params)
	item_join = "JOIN `tabPOS Invoice Item` item ON item.parent = inv.name AND item.parenttype = 'POS Invoice'"
	payment_join = "JOIN `tabSales Invoice Payment` pay ON pay.parent = inv.name AND pay.parenttype = 'POS Invoice'"
	series = (
		("sales_trend", "inv.posting_date", "date", "SUM(inv.grand_total) AS sales", ""),
		("hourly_sales", "TIME_FORMAT(inv.posting_time, '%%H:00')", "hour", "SUM(inv.grand_total) AS sales", ""),
		("payment_methods", "pay.mode_of_payment", "method", "SUM(pay.amount) AS total", payment_join),
		("order_types", "inv.order_type", "order_type", "COUNT(*) AS count, SUM(inv.grand_total) AS total", ""),
		("top_items", "item.item_name", "item_name", "SUM(item.qty) AS total_qty, SUM(item.amount) AS total_amount", item_join),
		("revenue_by_branch", "inv.branch", "branch", "SUM(inv.grand_total) AS total", ""),
		("sales_by_course", "item.custom_course", "course", "SUM(item.amount) AS total", item_join),
	)
	charts = {}
	for key, dimension, label, metrics, join in series:
		order = "total_qty DESC, item_name LIMIT 10" if key == "top_items" else f"{dimension}, inv.currency"
		period = ("BETWEEN %(site_day)s - INTERVAL 6 DAY AND %(site_day)s"
		          if key == "sales_trend" else "= %(site_day)s")
		charts[key] = frappe.db.sql(
			f"""SELECT {dimension} AS `{label}`, inv.currency, {metrics}
			    FROM `tabPOS Invoice` inv {join}
			    WHERE inv.docstatus = 1
			    AND inv.posting_date {period}
			    {where} GROUP BY {dimension}, inv.currency ORDER BY {order}""", params, as_dict=True,
		)
	trend = charts["sales_trend"]
	rows = {(str(row["date"]), row["currency"]): row for row in trend}
	currencies = sorted({row["currency"] for row in trend}, key=lambda code: code or "") or [None]
	end = frappe.utils.getdate(params["site_day"])
	charts["sales_trend"] = []
	for offset in range(6, -1, -1):
		day = str(end - timedelta(days=offset))
		for currency in currencies:
			charts["sales_trend"].append(rows.get((day, currency), {"date": day, "currency": currency, "sales": 0}))
	return charts


@frappe.whitelist()
def get_recent_transactions(branch=None, limit=10, company=None):
	scope = dashboard_scope(branch, company, managers_only=True)
	filters = scope.scoped_filters("POS Invoice", {"docstatus": ["in", [0, 1]]})

	if frappe.db.exists("DocType", "POS Invoice"):
		try:
			invoices = frappe.get_all(
				"POS Invoice",
				filters=filters,
				fields=[
					"name",
					"customer",
					"posting_date",
					"posting_time",
					"grand_total",
					"currency",
					"status",
					"order_type",
					"restaurant_table as restaurant_table",
					"owner as cashier",
				],
				order_by="creation desc",
				limit=int(limit),
			)
			for inv in invoices:
				if not inv.get("status"):
					inv["status"] = "Draft" if inv.get("docstatus") == 0 else "Paid"
				if not inv.get("order_type"):
					inv["order_type"] = "Dine In"
			return invoices
		except Exception as e:
			frappe.log_error(f"Error in get_recent_transactions: {str(e)}")
			return []
	return []


@frappe.whitelist()
def get_module_records(doctype, branch=None):
	# Maximus fork (T0): only the masters the dashboard lists, through native read and
	# User Permissions. Permission failures propagate; results are bounded.
	if doctype not in MODULE_RECORD_DOCTYPES:
		frappe.throw("Not permitted", frappe.PermissionError)

	filters = {}
	if branch and branch != "all":
		meta = frappe.get_meta(doctype)
		if meta.has_field("branch"):
			filters["branch"] = branch

	fields = ["name", "full_name", "enabled", "user_type"] if doctype == "User" else ["*"]
	return frappe.get_list(doctype, filters=filters, fields=fields, limit_page_length=500)
