import frappe

from ury.ury.api.ury_dashboard import (
	dashboard_scope, dashboard_stats_for_scope,
)

# Masters the Desk-free dashboard (frontend/src) reads through get_module_records.
MODULE_RECORD_DOCTYPES = frozenset((
	"Dining Area Type",
	"Branch", "Company", "Cost Center", "Customer", "Item", "Item Group",
	"Network Printer Settings", "POS Profile", "URY Item Production Configuration", "URY Menu",
	"URY Menu Course", "URY Production Department", "URY Production Unit", "URY Restaurant",
	"URY Room", "URY Self Ordering Profile", "URY Table", "User", "Warehouse",
))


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
	params = {}
	where = scope.row_sql("inv", params)
	item_join = "JOIN `tabPOS Invoice Item` item ON item.parent = inv.name AND item.parenttype = 'POS Invoice'"
	payment_join = "JOIN `tabSales Invoice Payment` pay ON pay.parent = inv.name AND pay.parenttype = 'POS Invoice'"
	series = (
		("sales_trend", "inv.posting_date", "date", "SUM(inv.grand_total) AS sales", ""),
		("hourly_sales", "HOUR(inv.posting_time)", "hour", "SUM(inv.grand_total) AS sales", ""),
		("payment_methods", "pay.mode_of_payment", "method", "SUM(pay.amount) AS total", payment_join),
		("order_types", "inv.order_type", "order_type", "COUNT(*) AS count, SUM(inv.grand_total) AS total", ""),
		("top_items", "item.item_name", "item_name", "SUM(item.qty) AS total_qty, SUM(item.amount) AS total_amount", item_join),
		("revenue_by_branch", "inv.branch", "branch", "SUM(inv.grand_total) AS total", ""),
		("sales_by_course", "item.custom_course", "course", "SUM(item.amount) AS total", item_join),
	)
	charts = {}
	for key, dimension, label, metrics, join in series:
		order = "total_qty DESC, item_name LIMIT 10" if key == "top_items" else f"{dimension}, inv.currency"
		charts[key] = frappe.db.sql(
			f"""SELECT {dimension} AS `{label}`, inv.currency, {metrics}
			    FROM `tabPOS Invoice` inv {join}
			    WHERE inv.docstatus = 1 AND inv.status IN ('Paid', 'Consolidated')
			    AND inv.posting_date BETWEEN CURRENT_DATE - INTERVAL 29 DAY AND CURRENT_DATE
			    {where} GROUP BY {dimension}, inv.currency ORDER BY {order}""", params, as_dict=True,
		)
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
