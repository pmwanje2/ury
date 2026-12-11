from typing import NamedTuple

import frappe
from ury.ury.api.branch_ownership import all_branch_companies, branch_owner, branch_owners
from ury.ury.api.kitchen_ticket_history import WHOLE_COMPENSATION

from frappe import _
from frappe.utils import get_datetime, datetime, add_to_date, today

from ury.ury.report_api.utils import MANAGER_ROLES
from ury.ury_pos.api import getBranch


def _has_dashboard_cross_branch_access():
	return frappe.session.user == "Administrator" or "System Manager" in frappe.get_roles()


def _row_value(row, field, default=None):
	if row is None:
		return default
	if hasattr(row, "get"):
		return row.get(field, default)
	return getattr(row, field, default)


_DASHBOARD_SOURCES = (
	"Branch", "Company", "POS Profile", "POS Invoice", "POS Opening Entry", "URY KOT",
	"URY KOT Error Log", "URY KOT Execution", "URY Table", "Work Order",
	"URY Production Unit", "URY Item Production Configuration",
)
_HISTORY_SOURCES = ("POS Invoice", "POS Invoice Item", "Branch", "POS Profile")
_CATALOG_SOURCES = ("Branch", "URY Restaurant", "POS Profile", "Item", "URY Item Production Configuration")
_DEPARTMENT_SOURCES = (
	"Branch", "URY Restaurant", "POS Profile", "URY KOT", "URY KOT Execution", "URY Production Unit",
	"URY Production Department", "Work Order", "Production Plan", "URY Sales Plan",
	"URY Item Production Configuration", "URY Report Settings",
)


def _validate_comparable_history_access(branch, company, sources=_HISTORY_SOURCES):
	if not frappe.has_permission("POS Invoice", "read"):
		frappe.throw(_("Not permitted to read POS Invoice history"), frappe.PermissionError)

	sources = set(sources)
	branch_company = branch_owner(branch, consulted_sources=sources)
	if not branch_company:
		frappe.throw(_("Branch company is required for comparable history"), frappe.PermissionError)

	if company and branch_company != company:
		frappe.throw(_("Not permitted to read history for this branch and company"), frappe.PermissionError)

	if not _has_dashboard_cross_branch_access() and getBranch() != branch:
		frappe.throw(_("Not permitted to read history for this branch"), frappe.PermissionError)
	if frappe.session.user != "Administrator":
		from frappe.permissions import get_user_permissions

		permissions = get_user_permissions(frappe.session.user)
		_permitted_scope(branch, permissions.get("Branch"), sources)
		_permitted_scope(branch_company, permissions.get("Company"), sources)
	return branch_company, sources


@frappe.whitelist(methods=["GET"])
def get_comparable_weekday_history(plan_date, branch, company=None, items=None):
	"""Return net fulfilled item quantities for prior matching weekdays.

	company is server-derived from branch when the caller omits it (the
	frontend branch context has no company field to send); a client-supplied
	company is still validated against the branch, matching the fail-closed
	server-derives-scope pattern used elsewhere in the V3 codebase.
	"""
	if not plan_date or not branch:
		frappe.throw("plan_date and branch are required", frappe.ValidationError)

	company, sources = _validate_comparable_history_access(branch, company)

	item_codes = frappe.parse_json(items) if isinstance(items, str) else (items or [])
	params = {"plan_date": plan_date, "branch": branch, "company": company}
	item_filter = ""
	if frappe.session.user != "Administrator":
		from frappe.permissions import get_user_permissions

		permissions = get_user_permissions(frappe.session.user)
		profiles = _permitted_scope(None, permissions.get("POS Profile"), sources)
		if profiles:
			item_filter += _scope_sql("pi.pos_profile", "pos_profile", profiles)
			params["pos_profile"] = profiles
	if item_codes:
		item_filter += " AND pii.item_code IN %(items)s"
		params["items"] = tuple(item_codes)

	rows = frappe.db.sql(
		f"""
		SELECT
			pii.item_code,
			pi.posting_date,
			MIN(pii.quantity_uom) AS min_uom,
			MAX(pii.quantity_uom) AS max_uom,
			SUM(CASE WHEN pi.is_return = 1 THEN -ABS(pii.qty) ELSE pii.qty END) AS net_qty
		FROM (
			SELECT parent, item_code,
				CASE WHEN NULLIF(stock_uom, '') IS NOT NULL AND stock_qty IS NOT NULL
					THEN stock_qty ELSE qty END AS qty,
				CASE WHEN NULLIF(stock_uom, '') IS NOT NULL AND stock_qty IS NOT NULL
					THEN stock_uom ELSE COALESCE(uom, '') END AS quantity_uom
			FROM `tabPOS Invoice Item`
		) pii
		INNER JOIN `tabPOS Invoice` pi ON pi.name = pii.parent
		WHERE pi.docstatus = 1
			AND pi.status IN ('Consolidated', 'Paid')
			AND pi.branch = %(branch)s
			AND pi.company = %(company)s
			AND pi.posting_date < %(plan_date)s
			AND WEEKDAY(pi.posting_date) = WEEKDAY(%(plan_date)s)
			{item_filter}
		GROUP BY pii.item_code, pi.posting_date
		ORDER BY pi.posting_date, pii.item_code
		""",
		params,
		as_dict=True,
	)

	return _wrap_comparable_weekday_history(plan_date, branch, company, rows)


def _wrap_comparable_weekday_history(plan_date, branch, company, rows):
	"""Reshape flat (item_code, posting_date, net_qty) rows into the
	per-item averaged payload the frontend's ``normalizeHistoryResponse``
	expects: ``{plan_date, branch, company, sample_dates, items}``.
	"""
	items_by_code = {}
	sample_dates = set()

	for row in rows:
		item_code = _row_value(row, "item_code")
		posting_date = _row_value(row, "posting_date")
		net_qty = _row_value(row, "net_qty") or 0
		sample_dates.add(str(posting_date))

		entry = items_by_code.setdefault(
			item_code,
			{"item_code": item_code, "total_qty": 0, "history": [], "units": set()},
		)
		entry["units"].update((_row_value(row, "min_uom"), _row_value(row, "max_uom")))
		entry["total_qty"] += net_qty
		entry["history"].append({"date": str(posting_date), "qty": net_qty})

	item_codes = list(items_by_code.keys())
	item_meta = {}
	if item_codes and frappe.has_permission("Item", "read") and visible_outlet_pairs(((branch, company),), ("Item",)):
		for meta in frappe.db.get_all(
			"Item",
			filters={"item_code": ["in", item_codes]},
			fields=["item_code", "item_name"],
		):
			item_meta[meta["item_code"]] = meta

	# Each item's department/production_unit come from ``URY Item Production
	# Configuration`` (see ury/ury/dev_seed/operations.py's seeding of this
	# doctype) rather than being hardcoded — the frontend's
	# normalizeHistoryResponse (frontend/src/services/salesPlan.ts) falls
	# back to "Unassigned" whenever this comes back empty, which is exactly
	# the "Needs Attention" signal on the Sales Plan page.
	production_config_map = {}
	if item_codes and visible_outlet_pairs(((branch, company),), ("URY Item Production Configuration",)):
		for cfg in frappe.db.get_all(
			"URY Item Production Configuration",
			filters={"item": ["in", item_codes], "branch": branch},
			fields=["item", "department", "production_unit", "production_policy", "bom"],
		):
			item_key = _row_value(cfg, "item") or _row_value(cfg, "item_code")
			production_config_map[item_key] = cfg

	items = []
	for item_code, entry in items_by_code.items():
		sample_days = len(entry["history"])
		average_qty = (entry["total_qty"] / sample_days) if sample_days else 0
		meta = item_meta.get(item_code, {})
		config = production_config_map.get(item_code, {})
		items.append({
			"item_code": item_code,
			"item_name": meta.get("item_name") or item_code,
			"stock_uom": (next(iter(entry["units"])) or "") if len(entry["units"]) == 1 else "",
			"department": config.get("department"),
			"production_unit": config.get("production_unit"),
			"production_policy": config.get("production_policy"),
			"bom": config.get("bom"),
			"average_qty": average_qty,
			"sample_days": sample_days,
			"total_qty": entry["total_qty"],
			"history": entry["history"],
		})

	return {
		"plan_date": plan_date,
		"branch": branch,
		"company": company,
		"sample_dates": sorted(sample_dates),
		"items": items,
	}


@frappe.whitelist(methods=["GET"])
def search_branch_items(branch, company=None, query="", limit=25):
	"""Search for items available in a branch via a whitelisted catalog lookup.

	This endpoint enables adding items to a Sales Plan that have no comparable
	history (e.g., a newly launched item or a brand-new branch). Unlike the
	sales-history endpoints that require Item read permission, this method
	validates access scoped to the branch and performs the catalog lookup
	internally with ignore_permissions=True, so ordinary POS/restaurant-staff
	roles can add items without requiring broad Item read access.

	Args:
		branch: Branch name (required).
		company: Company name (defaults to the branch's company; client-supplied
			company is still validated against the branch, matching the
			fail-closed server-derives-scope pattern).
		query: Optional search string; if provided, matches item_code or item_name
			via LIKE (case-insensitive). If empty, returns results ordered by
			item_name only.
		limit: Number of results to return (default 25, capped at 100 to prevent
			abuse).

	Returns:
		List of dicts with keys: item_code, item_name, stock_uom, department,
		production_unit (where department and production_unit come from
		URY Item Production Configuration for the branch, falling back to None
		when not configured).
	"""
	if not branch:
		frappe.throw("branch is required", frappe.ValidationError)

	company, _sources = _validate_comparable_history_access(branch, company, _CATALOG_SOURCES)

	# Cap limit server-side to prevent abuse; fall back to the default on
	# non-numeric input and clamp negatives so a bad value can't slip through.
	try:
		limit = max(1, min(int(limit or 25), 100))
	except (TypeError, ValueError):
		limit = 25
	query = (query or "").strip()

	# Scope the item set to this branch via URY Item Production Configuration
	# *before* touching the Item master, so the ignore_permissions=True query
	# below can never leak the site-wide catalog (other companies/branches,
	# raw materials, packaging, etc.) to a caller who only has branch-scoped
	# access. Items with no config yet for this branch are simply not
	# searchable here (they still appear once configured).
	production_config_map = {}
	for cfg in frappe.db.get_all(
		"URY Item Production Configuration",
		filters={"branch": branch},
		fields=["item", "department", "production_unit", "production_policy", "bom"],
	):
		item_key = _row_value(cfg, "item") or _row_value(cfg, "item_code")
		if item_key:
			production_config_map[item_key] = cfg

	branch_item_codes = list(production_config_map.keys())

	# Sales Plan takes sellable items only, and (setting, default on) only items
	# on an enabled menu of this branch -- same rule validate_items_on_active_menu
	# enforces on save, applied here so ineligible items are never offered.
	from ury.ury.api.ury_production_settings import require_active_menu_for_planning

	if require_active_menu_for_planning() and branch_item_codes:
		if frappe.session.user != "Administrator":
			from frappe.permissions import get_user_permissions

			permissions = get_user_permissions(frappe.session.user)
			menu_sources = ("URY Menu", "URY Menu Item")
			_permitted_scope(branch, permissions.get("Branch"), menu_sources)
			_permitted_scope(company, permissions.get("Company"), menu_sources)
		menus = frappe.get_all("URY Menu", filters={"branch": branch, "enabled": 1}, pluck="name")
		on_menu = set(
			frappe.get_all(
				"URY Menu Item",
				filters={"item": ["in", branch_item_codes], "disabled": 0, "parent": ["in", menus or [""]]},
				pluck="item",
			)
		)
		branch_item_codes = [code for code in branch_item_codes if code in on_menu]

	if not branch_item_codes:
		return []

	# Query items with ignore_permissions=True (see class docstring).
	# Filter: disabled = 0, item_code restricted to this branch's configured
	# items, and optionally query-match via or_filters (dict filter keys must
	# be real fieldnames — "|item_code|item_name" is not valid Frappe filter
	# syntax and 500s; or_filters is the correct OR mechanism, matching the
	# pattern used in ury/ury_pos/api.py and ury_order.py).
	filters = {"disabled": 0, "is_sales_item": 1, "item_code": ["in", branch_item_codes]}
	or_filters = None
	if query:
		or_filters = {
			"item_code": ["like", f"%{query}%"],
			"item_name": ["like", f"%{query}%"],
		}

	get_all_kwargs = dict(
		filters=filters,
		fields=["item_code", "item_name", "stock_uom"],
		order_by="item_name asc",
		limit_page_length=limit,
		ignore_permissions=True,
	)
	if or_filters:
		get_all_kwargs["or_filters"] = or_filters

	items = frappe.db.get_all("Item", **get_all_kwargs)

	if not items:
		return []

	# Reshape results to include production config (already fetched above,
	# scoped to this branch).
	result = []
	for item in items:
		item_code = item["item_code"]
		config = production_config_map.get(item_code, {})
		result.append({
			"item_code": item_code,
			"item_name": item.get("item_name", item_code),
			"stock_uom": item.get("stock_uom") or "Nos",
			"department": config.get("department"),
			"production_unit": config.get("production_unit"),
			"production_policy": config.get("production_policy"),
			"bom": config.get("bom"),
		})

	return result


def resolve_scope_currency(branch=None, company=None):
	"""Currency of a dashboard scope, or None when the scope spans several.

	A branch belongs to a company through its URY Restaurant, so a branch-only
	scope (e.g. "All companies" + one branch) still has a single currency.
	"""
	if isinstance(branch, tuple) and not company:
		company = tuple(frappe.get_all("Branch", filters={"name": dashboard_filter(branch)}, pluck="company"))
	if not company and isinstance(branch, str):
		company = frappe.db.get_value("URY Restaurant", {"branch": branch}, "company")
	if isinstance(company, str):
		return frappe.get_cached_value("Company", company, "default_currency")

	currencies = {
		c for c in frappe.get_all("Company", filters={"is_group": 0, **({"name": dashboard_filter(company)} if isinstance(company, tuple) else {})}, pluck="default_currency") if c
	}
	return currencies.pop() if len(currencies) == 1 else None


_FINANCIAL_ROLES = MANAGER_ROLES | {"Accounts Manager", "Restaurant Manager"}
_OPERATIONAL_ROLES = {
	"URY Cashier", "URY Captain", "Restaurant Kitchen", "URY Owner", "Cashier",
	"Floor Lead", "URY Floor Lead", "URY Waiter", "Sales User", "Sales Manager",
}


def _scope_values(values):
	values = sorted(set(values))
	if not values:
		frappe.throw(_("Dashboard scope is empty"), frappe.PermissionError)
	return values[0] if len(values) == 1 else tuple(values)


def _allowed_values(rules, sources):
	# A dashboard combines several doctypes. Keep the intersection of the
	# effective grants on its sources, including general grants at each source.
	limits = []
	for target in sources:
		relevant = {r["doc"] for r in (rules or ()) if not r.get("applicable_for") or r["applicable_for"] == target}
		if relevant:
			limits.append(relevant)
	return set.intersection(*limits) if limits else None


def visible_outlet_pairs(pairs, sources):
	"""Filter optional reads without denying access to the primary dashboard data."""
	from frappe.permissions import get_user_permissions

	if frappe.session.user == "Administrator":
		return pairs
	permissions = get_user_permissions(frappe.session.user)
	branches = _allowed_values(permissions.get("Branch"), sources)
	companies = _allowed_values(permissions.get("Company"), sources)
	return tuple((b, c) for b, c in pairs if (branches is None or b in branches)
	             and (companies is None or c in companies))


def _permitted_scope(requested, rules, sources=_DASHBOARD_SOURCES):
	allowed = _allowed_values(rules, sources)
	if allowed is None:
		return requested
	if requested:
		if isinstance(requested, tuple):
			return _scope_values(allowed.intersection(requested))
		if requested not in allowed:
			frappe.throw(_("Dashboard scope access required"), frappe.PermissionError)
		return requested
	return _scope_values(allowed)


def dashboard_filter(value):
	return ["in", list(value)] if isinstance(value, tuple) else value


def _sql_operator(value):
	return "IN" if isinstance(value, tuple) else "="


def _can_bill(profile_name, user, roles):
	profile = frappe.get_cached_doc("POS Profile", profile_name)
	if profile.get("disabled"):
		return False
	billing_roles = {row.role for row in profile.role_allowed_for_billing or []}
	if billing_roles:
		return bool(roles & billing_roles)
	return bool(roles & {"Cashier", "URY Cashier"}) or any(
		row.user == user for row in profile.applicable_for_users or []
	)


def _billing_outlet(user, roles):
	from ury.ury_pos.outlet_context import resolve_active_pos_profile

	outlet = resolve_active_pos_profile(user=user, allow_ambiguous=True)
	if outlet and outlet.get("branch") and _can_bill(outlet["pos_profile"], user, roles):
		return outlet


class DashboardScope(NamedTuple):
	tier: str
	branch: str | tuple | None
	company: str | tuple | None
	pos_profiles: str | tuple | None = None
	branch_companies: tuple[tuple[str, str], ...] = ()

	@property
	def table_filters(self):
		return {"branch": dashboard_filter(self.branch)} if self.branch else {}

	@property
	def cache_scope(self):
		key = f"{self.branch!r}:{self.company!r}:{self.pos_profiles!r}"
		return f"{key}:{self.branch_companies!r}" if self.branch_companies else key

	def row_sql(self, alias, params, *, invoice=True):
		conditions = ""
		fields = [("branch", self.branch), ("company", self.company)]
		if invoice:
			fields.append(("pos_profile", self.pos_profiles))
		for field, value in fields:
			if value:
				params[field] = value
				conditions += _scope_sql(f"{alias}.{field}", field, value)
		if len(self.branch_companies) > 1:
			params["branch_companies"] = self.branch_companies
			conditions += f" AND ({alias}.branch, {alias}.company) IN %(branch_companies)s"
		return conditions

	def scoped_filters(self, doctype, filters, *, kitchen=False):
		"""KOTs carry their company through the POS Profile. Other rows carry it directly."""
		from frappe.query_builder import Criterion

		filters = dict(filters)
		if self.branch:
			filters.setdefault("branch", dashboard_filter(self.branch))
		if self.company and not kitchen:
			filters["company"] = dashboard_filter(self.company)
		if self.pos_profiles:
			filters["name" if doctype == "POS Profile" else "pos_profile"] = dashboard_filter(self.pos_profiles)
		if not self.branch_companies or (len(self.branch_companies) == 1 and not kitchen and doctype != "POS Opening Entry"):
			return filters
		row = frappe.qb.DocType(doctype)
		owner = frappe.qb.DocType("POS Profile") if kitchen else row
		pairs = Criterion.any((owner.branch == branch) & (owner.company == company)
		                      for branch, company in self.branch_companies)
		if kitchen:
			profiles = frappe.qb.from_(owner).select(owner.name).where(pairs & (owner.branch == row.branch))
			return [filters, row.pos_profile.isin(profiles)]
		if doctype == "POS Opening Entry":
			profile = frappe.qb.DocType("POS Profile")
			matching_profiles = frappe.qb.from_(profile).select(profile.name).where(
				(profile.branch == row.branch) & (profile.company == row.company)
			)
			return [filters, pairs, row.pos_profile.isin(matching_profiles)]
		return [filters, pairs]


def _outlet_scope(tier, branch, company, profiles):
	"""Resolve each outlet once, using the same ownership evidence for every scope size."""
	if not branch and not company and not profiles:
		return DashboardScope(tier, None, None, profiles)

	if profiles:
		till_filters = {"name": dashboard_filter(profiles), "disabled": 0}
		if branch:
			till_filters["branch"] = dashboard_filter(branch)
		if company:
			till_filters["company"] = dashboard_filter(company)
		tills = frappe.db.get_all("POS Profile", filters=till_filters, fields=["name", "branch", "company"])
		branch = _scope_values(p.branch for p in tills if p.branch and p.company)

	filters = {"name": dashboard_filter(branch)} if branch else {}
	outlets = frappe.db.get_all("Branch", filters=filters, fields=["name", "company"])
	owners = branch_owners(outlets, frappe.db.get_all)
	allowed = {company} if isinstance(company, str) else company
	pairs = {(name, owner) for name, owner in owners.items() if owner and (not allowed or owner in allowed)}
	if profiles:
		pairs.intersection_update((p.branch, p.company) for p in tills)
		profiles = _scope_values(p.name for p in tills if (p.branch, p.company) in pairs)
	pairs = tuple(sorted(pairs))
	branches = _scope_values(name for name, _ in pairs)
	companies = _scope_values(owner for _, owner in pairs)
	return DashboardScope(tier, branches, companies, profiles, pairs)


def dashboard_scope(branch=None, company=None, *, managers_only=False, sources=_DASHBOARD_SOURCES):
	from frappe.permissions import get_user_permissions

	for value in (branch, company):
		if value is not None and not isinstance(value, str):
			frappe.throw(_("Invalid dashboard filter"), frappe.PermissionError)
	branch = None if branch in ("all", "") else branch
	company = None if company in ("all", "") else company
	user = frappe.session.user
	if not user or user == "Guest":
		frappe.throw(_("Dashboard access required"), frappe.PermissionError)
	if user == "Administrator":
		return _outlet_scope("mgr", branch, company, None)

	roles = set(frappe.get_roles())
	financial = bool(roles & _FINANCIAL_ROLES)
	derive_from_billing_tills = False
	assigned = None
	profile = None
	if not financial:
		if managers_only:
			frappe.throw(_("Dashboard access required"), frappe.PermissionError)
		cashier = bool(roles & {"Cashier", "URY Cashier"})
		operational = bool(roles & _OPERATIONAL_ROLES)
		billing_required = cashier or not operational
		if billing_required:
			outlet = _billing_outlet(user, roles)
			if outlet:
				assigned, profile = outlet["branch"], outlet["pos_profile"]
				company = company or outlet.get("company")
			else:
				from ury.ury_pos.outlet_context import get_authorized_outlets

				profile = _scope_values(
					row["pos_profile"] for row in get_authorized_outlets(user)
					if _can_bill(row["pos_profile"], user, roles)
				)
				# The enabled, permitted tills establish the branch set in _outlet_scope.
				derive_from_billing_tills = True
		else:
			assigned_tills = frappe.db.get_all("POS Profile User", filters={
				"parenttype": "POS Profile", "parentfield": "applicable_for_users", "user": user,
			}, pluck="parent")
			if assigned_tills:
				from ury.ury_pos.outlet_context import resolve_active_pos_profile

				outlet = resolve_active_pos_profile(user=user, allow_ambiguous=True)
				if outlet and outlet["pos_profile"] in assigned_tills:
					assigned, profile = outlet["branch"], outlet["pos_profile"]
					company = company or outlet.get("company")
				else:
					profile = _scope_values(assigned_tills)
					tills = frappe.db.get_all("POS Profile", filters={"name": dashboard_filter(profile), "disabled": 0},
					                          fields=["branch"])
					branches = {till.branch for till in tills}
					if len(branches) == 1:
						assigned = branches.pop()

	if not derive_from_billing_tills and not roles & {"System Manager", "Accounts Manager", "URY Admin"}:
		try:
			assigned = assigned or getBranch()
		except frappe.ValidationError:
			frappe.throw(_("Dashboard branch access required"), frappe.PermissionError)
		if not assigned or assigned.lower() == "all" or (branch and branch != assigned):
			frappe.throw(_("Dashboard branch access required"), frappe.PermissionError)
		branch = assigned

	permissions = get_user_permissions(user)
	branch = _permitted_scope(branch, permissions.get("Branch"), sources)
	company = _permitted_scope(company, permissions.get("Company"), sources)
	profile = _permitted_scope(profile, permissions.get("POS Profile"))
	return _outlet_scope("mgr" if financial else "ops", branch, company, profile)


@frappe.whitelist(methods=["GET"])
def get_dashboard_stats(branch=None, company=None):
	scope = dashboard_scope(branch, company)
	return dashboard_stats_for_scope(scope)


def dashboard_stats_for_scope(scope):
	tier = scope.tier
	cache_key = f"ury_dashboard_stats:{tier}:{scope.cache_scope}"
	cached = frappe.cache().get_value(cache_key)
	if cached:
		return cached

	table_filters = scope.table_filters
	occupied_count = frappe.db.count("URY Table", {**table_filters, "occupied": 1})
	total_count = frappe.db.count("URY Table", table_filters)

	result = {"active_tables": occupied_count, "total_tables": total_count, "figures_hidden": tier == "ops"}
	if tier == "mgr":
		result.update(_financial_stats(scope))
	frappe.cache().set_value(cache_key, result, expires_in_sec=30)
	return result


def _financial_stats(scope):
	branch, company = scope.branch, scope.company
	filters_dict = _day_parameters(branch)
	settings_join, business_day = _day_window("b.branch", "TIMESTAMP(b.posting_date, b.posting_time)", filters_dict)
	where_clause = scope.row_sql("b", filters_dict)
	rows = frappe.db.sql(
		f"""
		SELECT b.`currency` AS currency, COUNT(b.`name`) AS total_invoices,
			ROUND(SUM(b.`grand_total`), 2) AS grand_total
		FROM `tabPOS Invoice` b
		{settings_join}
		WHERE b.`docstatus` = 1 AND b.`status` IN ('Consolidated', 'Paid')
			AND {business_day}
			{where_clause}
		GROUP BY b.`currency`
		""",
		filters_dict,
		as_dict=True,
	)

	breakdown = []
	for row in rows:
		orders = row.get("total_invoices") or 0
		if not orders:
			continue
		sales = row.get("grand_total") or 0
		breakdown.append({
			"currency": row.get("currency"),
			"sales": sales,
			"orders": orders,
			"avg_order_value": round(sales / orders, 2),
		})

	total_invoices = sum(r["orders"] for r in breakdown)
	if len(breakdown) > 1:
		# Mixed currencies: no single total exists; callers render the breakdown.
		currency = None
		grand_total = None
		avg_order_value = None
	elif breakdown:
		currency = breakdown[0]["currency"] or resolve_scope_currency(branch, company)
		grand_total = breakdown[0]["sales"]
		avg_order_value = breakdown[0]["avg_order_value"]
	else:
		currency = resolve_scope_currency(branch, company)
		grand_total = 0
		avg_order_value = 0

	return {
		"todays_sales": grand_total,
		"orders_today": total_invoices,
		"avg_order_value": avg_order_value,
		"currency": currency,
		"currency_breakdown": breakdown if len(breakdown) > 1 else [],
	}


@frappe.whitelist(methods=["GET"])
def get_cancelled_invoices_count(branch=None):
	"""Count today's cancelled invoices for the Manager Portal warning badge."""
	scope = dashboard_scope(branch, managers_only=True)
	branch = scope.branch
	cache_key = f"ury_dashboard_cancelled_invoices_count:v2:{scope.cache_scope}"
	cached = frappe.cache().get_value(cache_key)
	if cached is not None:
		return cached

	params = _day_parameters(branch)
	join, window = _day_window("b.branch", "TIMESTAMP(b.posting_date, b.posting_time)", params)
	count = frappe.db.sql(
		f"SELECT COUNT(*) FROM `tabPOS Invoice` b {join} WHERE b.docstatus = 2 AND {window}"
		+ scope.row_sql("b", params),
		params,
	)[0][0]

	frappe.cache().set_value(cache_key, count, expires_in_sec=30)
	return count


@frappe.whitelist(methods=["GET"])
def get_needs_attention(branch=None):
	scope = dashboard_scope(branch)
	branch = scope.branch
	cache_key = f"ury_dashboard_needs_attention:v3:{scope.cache_scope}"
	cached = frappe.cache().get_value(cache_key)
	if cached:
		return cached

	items = []

	threshold = add_to_date(get_datetime(), minutes=-15)
	params = _day_parameters(branch)
	join, window = _day_window("i.branch", "i.creation", params)
	pending = frappe.db.sql(
		f"""SELECT i.name, i.creation FROM `tabPOS Invoice` i {join}
		    WHERE i.docstatus = 0 AND i.creation < %(threshold)s AND {window}"""
		+ scope.row_sql("i", params),
		{**params, "threshold": threshold},
		as_dict=True,
	)

	if pending:
		items.append({
			"type": "pending_payment",
			"message": _("{0} order(s) pending payment for over 15 minutes").format(len(pending)),
			"severity": "high",
			"reference": {
				"doctype": "POS Invoice",
				"names": [row["name"] for row in pending],
			},
		})

	table_params = {"threshold": add_to_date(get_datetime(), minutes=-60)}
	tables = frappe.db.sql(
		"""
		SELECT t.`name`
		FROM `tabURY Table` t
		JOIN `tabPOS Invoice` i ON i.`restaurant_table` = t.`name` AND i.`docstatus` = 0 AND i.branch = t.branch
		WHERE t.`occupied` = 1
		""" + scope.row_sql("i", table_params) + """
		GROUP BY t.`name`
		HAVING MAX(i.`creation`) < %(threshold)s
		""",
		table_params,
		as_dict=True,
	)
	if tables:
		items.append({
			"type": "table_occupied_long",
			"message": _("{0} table(s) occupied for over 60 minutes").format(len(tables)),
			"severity": "medium",
			"reference": {
				"doctype": "URY Table",
				"names": [row["name"] for row in tables],
			},
		})

	kot_errors = frappe.get_all(
		"URY KOT Error Log",
		filters=scope.scoped_filters(
			"URY KOT Error Log", {"creation": [">", add_to_date(get_datetime(), minutes=-60)]}, kitchen=True
		),
		fields=["name"],
	)
	if kot_errors:
		items.append({
			"type": "kot_errors",
			"message": _("{0} KOT generation issue(s) in the last hour").format(len(kot_errors)),
			"severity": "high",
			"reference": {
				"doctype": "URY KOT Error Log",
				"names": [row["name"] for row in kot_errors],
			},
		})

	from ury.ury_pos.outlet_context import _opening_entry_has_business_date, shift_state

	open_filters = {"status": "Open", "docstatus": 1}
	opening_fields = ["name", "pos_profile", "user", "period_start_date", "posting_date"]
	if _opening_entry_has_business_date():
		opening_fields.append("custom_business_date")
	open_sessions = frappe.get_all(
		"POS Opening Entry",
		filters=scope.scoped_filters("POS Opening Entry", open_filters),
		fields=opening_fields,
	)
	stale_sessions = []
	stale_dates = []
	for row in open_sessions:
		opening = dict(row)
		if not opening.get("period_start_date") and opening.get("posting_date"):
			opening["period_start_date"] = f"{opening['posting_date']} 00:00:00"
		pos_profile = opening.get("pos_profile")
		if not pos_profile:
			continue
		state = shift_state(pos_profile, opening.get("user"), opening=opening)
		if state.get("business_date_state") in ("closed", "expired"):
			stale_sessions.append(row)
			bdate = state.get("active_business_date") or opening.get("custom_business_date") or opening.get("posting_date")
			if bdate:
				bdate_str = str(bdate)[:10]
				if bdate_str not in stale_dates:
					stale_dates.append(bdate_str)
	if stale_sessions:
		dates_label = ", ".join(sorted(stale_dates))
		message = (
			_("{0} POS session(s) left open from business date {1}").format(len(stale_sessions), dates_label)
			if dates_label
			else _("{0} POS session(s) left open from a previous day").format(len(stale_sessions))
		)
		items.append({
			"type": "unclosed_pos_session",
			"message": message,
			"severity": "high",
			"reference": {
				"doctype": "POS Opening Entry",
				"names": [row["name"] for row in stale_sessions],
			},
		})

	frappe.cache().set_value(cache_key, items, expires_in_sec=30)
	return items


def _business_day_bounds(branch, *, default_hours=0, now=None):
	"""The branch business day containing `now`. The branch's URY Report
	Settings hour wins (0 is midnight); otherwise `default_hours` applies."""
	rs_hours = frappe.db.get_value("URY Report Settings", {"branch": branch}, "hours") if isinstance(branch, str) else None
	hours = default_hours if rs_hours is None else rs_hours
	if now is None:
		now = get_datetime()
	day = now.date().isoformat()
	cutoff_today = get_datetime(f"{day} {str(hours).zfill(2)}:00:00")
	if now < cutoff_today:
		start = add_to_date(cutoff_today, days=-1)
		end = cutoff_today
	else:
		start = cutoff_today
		end = add_to_date(cutoff_today, days=1)
	return start, end


def _scope_sql(column, param, value):
	return f" AND {column} {_sql_operator(value)} %({param})s" if value else ""


def _outlet_clock(timestamp):
	return f"({timestamp} - INTERVAL COALESCE(rs.hours, 0) HOUR)"


def _settings_join(branch_column):
	return f"LEFT JOIN `tabURY Report Settings` rs ON rs.branch = {branch_column}"


def _day_parameters(branch):
	"""Capture one clock reading for all queries comprising a dashboard metric."""
	if isinstance(branch, str):
		start, end = _business_day_bounds(branch)
		return {"start": start, "end": end}
	return {"site_now": get_datetime()}


def _day_window(branch_column, timestamp, params):
	if "start" in params:
		return "", f"{timestamp} >= %(start)s AND {timestamp} < %(end)s"
	predicate = f"DATE({_outlet_clock(timestamp)}) = DATE({_outlet_clock('%(site_now)s')})"
	return _settings_join(branch_column), predicate


# Longest plausible ticket when a KOT is served after midnight.
MAX_TICKET_SECONDS = 6 * 60 * 60


@frappe.whitelist(methods=["GET"])
def get_shift_metrics(branch=None):
	from ury.ury_pos.void_events import audit_access
	from ury.ury.report_api.void_reporting import advisory_summary

	scope = dashboard_scope(branch)
	tier, branch = scope.tier, scope.branch
	result = _shift_metrics(scope)
	if tier == "mgr" and isinstance(branch, str) and audit_access():
		return {**result, "voids_today": advisory_summary(branch, result.get("business_date"), pos_profiles=scope.pos_profiles)}
	return result


def _empty_scope_currency(scope):
	"""Use the enabled tills' currencies when there are no invoices to group."""
	profiles = frappe.db.get_all("POS Profile", filters=scope.scoped_filters("POS Profile", {"disabled": 0}),
	                             fields=["currency", "company"])
	if not profiles:
		return resolve_scope_currency(scope.branch, scope.company)
	defaults = {company: resolve_scope_currency(scope.branch, company)
	            for company in {row.get("company") for row in profiles if not row.get("currency")}}
	currencies = {row.get("currency") or defaults.get(row.get("company")) for row in profiles}
	return currencies.pop() if len(currencies) == 1 else None


def _shift_metrics(scope):
	branch, tier = scope.branch, scope.tier
	cache_key = f"ury_dashboard_shift_metrics:v3:{tier}:{scope.cache_scope}"
	cached = frappe.cache().get_value(cache_key)
	if cached:
		return cached

	params = _day_parameters(branch)
	join, window = _day_window("b.branch", "TIMESTAMP(b.posting_date, b.posting_time)", params)
	sales_column = "b.currency, ROUND(SUM(b.grand_total), 2) AS sales," if tier == "mgr" else ""
	group = "GROUP BY b.currency ORDER BY b.currency" if tier == "mgr" else ""
	day = "DATE(%(start)s)" if "start" in params else f"DATE({_outlet_clock('%(site_now)s')})"
	rows = frappe.db.sql(
		f"""SELECT {sales_column} SUM(b.no_of_pax) AS covers, MIN({day}) AS first_day, MAX({day}) AS last_day
		    FROM `tabPOS Invoice` b {join}
		    WHERE b.docstatus = 1 AND b.status IN ('Consolidated', 'Paid') AND {window}"""
		+ scope.row_sql("b", params) + " " + group,
		params, as_dict=True,
	)
	covers = sum(row.covers or 0 for row in rows)
	join, window = _day_window("k.branch", "k.creation", params)
	kot_conditions = ("k.order_status = 'Served' AND k.start_time_prep IS NOT NULL AND "
	                  "k.start_time_serv IS NOT NULL AND " + window + _scope_sql("k.branch", "branch", branch))

	if scope.pos_profiles:
		kot_conditions += _scope_sql("k.pos_profile", "pos_profile", scope.pos_profiles)
	if scope.branch_companies:
		params["branch_companies"] = scope.branch_companies
		kot_conditions += """ AND EXISTS (SELECT 1 FROM `tabPOS Profile` profile
		    WHERE profile.name = k.pos_profile AND profile.branch = k.branch
		    AND (profile.branch, profile.company) IN %(branch_companies)s)"""

	# Both start_time_prep and start_time_serv are Time fields; compare time-of-day
	# seconds. serv < prep is treated as a midnight crossing only when the wrapped
	# duration is plausible (<= MAX_TICKET_SECONDS); anything else is bad data and
	# is excluded rather than counted as a ~24h ticket. NULL rows are excluded.
	ticket_row = frappe.db.sql(
		f"""
		SELECT AVG(t.secs) / 60 AS avg_ticket_minutes
		FROM (
			SELECT CASE
				WHEN d.diff >= 0 THEN d.diff
				WHEN d.diff + 86400 <= %(max_ticket_seconds)s THEN d.diff + 86400
			END AS secs
			FROM (
				SELECT TIME_TO_SEC(k.`start_time_serv`) - TIME_TO_SEC(k.`start_time_prep`) AS diff
				FROM `tabURY KOT` k {join}
				WHERE NOT {WHOLE_COMPENSATION.format(ticket="k.name")} AND {kot_conditions}
			) d
		) t
		WHERE t.secs IS NOT NULL
		""",
		{**params, "max_ticket_seconds": MAX_TICKET_SECONDS},
		as_dict=True,
	)[0]

	dates = {row.get(key) for row in rows for key in ("first_day", "last_day") if row.get(key)}
	business_date = next(iter(dates)) if len(dates) == 1 else None
	if "start" in params:
		business_date = params["start"].date()
	result = {
		"business_date": str(business_date) if business_date else None,
		"covers": covers,
		"avg_ticket_minutes": round(ticket_row.avg_ticket_minutes, 1) if ticket_row.avg_ticket_minutes is not None else None,
		"figures_hidden": tier == "ops",
		"sales": None,
		"avg_per_cover": None,
		"currency_breakdown": [],
	}

	if tier == "mgr":
		breakdown = []
		for row in rows:
			sales = row.sales or 0
			breakdown.append({"currency": row.currency, "sales": sales, "covers": row.covers or 0,
			                  "avg_per_cover": round(sales / row.covers, 2) if row.covers else 0})
		if len(breakdown) > 1:
			result["currency_breakdown"] = breakdown
		elif breakdown:
			result.update(breakdown[0])
		else:
			result.update(currency=_empty_scope_currency(scope), sales=0, avg_per_cover=0)
	frappe.cache().set_value(cache_key, result, expires_in_sec=60)
	return result


@frappe.whitelist(methods=["GET"])
def get_department_activity(branch=None, company=None):
	"""Per-department OPERATIONAL activity for the current business day --
	the counterpart to `ury_department_profitability.get_department_profitability`,
	which reports revenue/cost attribution. That endpoint can only ever cover
	items that are on an approved Sales Plan; this one reports what actually
	happened on the floor, from the doctypes that record it directly:

	- KOT tickets fired/served: `URY KOT Execution`, one row per KOT per
	  production unit, joined to its department via
	  `URY Production Unit.department`. `state = 'SERVED'` counts as served;
	  every other state (QUEUED/IN_PREPARATION/READY/CANCELLED_*) counts
	  toward "fired" but not "served".
	- Units completed: `Work Order`, joined to a department via
	  `URY Item Production Configuration` (item + branch -> department).
	  The linked Production Plan and URY Sales Plan establish the outlet.

	Quantities across departments can mix stock UOMs when summed (same
	precedent as `get_completed_work_orders`'s `total_qty_produced`).
	"""
	scope = dashboard_scope(
		branch, company, managers_only=True,
		sources=_DEPARTMENT_SOURCES,
	)
	branch, company = scope.branch, scope.company
	cache_key = f"ury_dashboard_department_activity:v5:{scope.cache_scope}"
	cached = frappe.cache().get_value(cache_key)
	if cached:
		return cached

	params = _day_parameters(branch)
	kot_params = dict(params)
	kot_join, window = _day_window("k.branch", "k.creation", params)
	kot_conditions = f"pu.department IS NOT NULL AND {window}"
	kot_conditions += scope.row_sql("k", kot_params, invoice=False)
	kot_conditions += _scope_sql("ticket.pos_profile", "pos_profile", scope.pos_profiles)
	if scope.pos_profiles:
		kot_params["pos_profile"] = scope.pos_profiles

	kot_rows = frappe.db.sql(
		f"""
		SELECT
			pu.`department` AS department,
			COUNT(k.`name`) AS tickets_fired,
			SUM(CASE WHEN k.`state` = 'SERVED' THEN 1 ELSE 0 END) AS tickets_served
		FROM `tabURY KOT Execution` k
		INNER JOIN `tabURY KOT` ticket ON ticket.name = k.kot AND ticket.branch = k.branch
		INNER JOIN `tabPOS Profile` profile ON profile.name = ticket.pos_profile
		    AND profile.branch = k.branch AND profile.company = k.company
		INNER JOIN `tabURY Production Unit` pu ON pu.`name` = k.`production_unit` AND pu.branch = k.branch
		INNER JOIN `tabURY Production Department` dept ON dept.name = pu.department
		    AND dept.branch = k.branch AND dept.company = k.company
		{kot_join}
		WHERE {kot_conditions}
		GROUP BY pu.`department`
		""",
		kot_params,
		as_dict=True,
	)

	wo_params = dict(params)
	wo_join, window = _day_window("ipc.branch", "COALESCE(wo.actual_end_date, wo.planned_end_date)", params)
	wo_conditions = (
		"ipc.`department` IS NOT NULL AND ipc.`active` = 1 AND wo.`status` = 'Completed'"
		" AND wo.`docstatus` = 1"
		f" AND {window}"
	)
	if branch:
		wo_conditions += f" AND ipc.`branch` {_sql_operator(branch)} %(branch)s"
		wo_params["branch"] = branch
	if company:
		wo_conditions += f" AND wo.`company` {_sql_operator(company)} %(company)s"
		wo_params["company"] = company

	pairs = scope.branch_companies or all_branch_companies()
	if pairs:
		wo_conditions += " AND (ipc.branch, wo.company) IN %(branch_companies)s"
		wo_params["branch_companies"] = pairs
	else:
		wo_conditions += " AND 1=0"

	wo_rows = frappe.db.sql(
		f"""
		SELECT
			ipc.`department` AS department,
			COUNT(DISTINCT wo.`name`) AS work_orders_completed,
			SUM(wo.`produced_qty`) AS qty_produced
		FROM `tabWork Order` wo
		INNER JOIN `tabProduction Plan` plan ON plan.name = wo.production_plan AND plan.company = wo.company
		INNER JOIN `tabURY Sales Plan` sales_plan ON sales_plan.name = plan.custom_ury_sales_plan
		    AND sales_plan.company = wo.company
		INNER JOIN `tabURY Item Production Configuration` ipc ON ipc.`item` = wo.`production_item` AND ipc.branch = sales_plan.branch
		INNER JOIN `tabURY Production Department` dept ON dept.name = ipc.department
		    AND dept.branch = ipc.branch AND dept.company = wo.company
		LEFT JOIN `tabURY Production Unit` unit ON unit.name = ipc.production_unit AND unit.branch = ipc.branch
		{wo_join}
		WHERE (COALESCE(ipc.production_unit, '') = '' OR unit.name IS NOT NULL) AND {wo_conditions}
		GROUP BY ipc.`department`
		""",
		wo_params,
		as_dict=True,
	)

	by_department = {}
	for row in kot_rows:
		entry = by_department.setdefault(row["department"], {})
		entry["tickets_fired"] = int(row["tickets_fired"] or 0)
		entry["tickets_served"] = int(row["tickets_served"] or 0)
	for row in wo_rows:
		entry = by_department.setdefault(row["department"], {})
		entry["work_orders_completed"] = row["work_orders_completed"] or 0
		entry["qty_produced"] = float(row["qty_produced"] or 0)

	rows = [
		{
			"department": department,
			"tickets_fired": values.get("tickets_fired", 0),
			"tickets_served": values.get("tickets_served", 0),
			"work_orders_completed": values.get("work_orders_completed", 0),
			"qty_produced": round(values.get("qty_produced", 0), 2),
		}
		for department, values in by_department.items()
	]
	rows.sort(key=lambda row: row["department"] or "")

	result = {"branch": branch, "as_of": frappe.utils.now(), "rows": rows}

	frappe.cache().set_value(cache_key, result, expires_in_sec=60)
	return result


@frappe.whitelist(methods=["GET"])
def get_baseline(branch=None, weeks=6):
	scope = dashboard_scope(branch)
	tier = scope.tier
	weeks = int(weeks)
	now = get_datetime()
	weekday = now.weekday()
	hour = now.hour
	cache_key = f"ury_dashboard_baseline:v4:{tier}:{scope.cache_scope}:{weekday}:{hour}:{weeks}"
	cached = frappe.cache().get_value(cache_key)
	if cached:
		return cached

	conditions = """
		b.`docstatus` = 1
		AND b.`status` IN ('Consolidated', 'Paid')
		AND WEEKDAY(b.`posting_date`) = %(weekday)s
		AND HOUR(b.`posting_time`) BETWEEN %(hour_low)s AND %(hour_high)s
		AND b.`posting_date` >= %(start_date)s
		AND b.`posting_date` < %(end_date)s
	"""
	params = {
		"weekday": weekday,
		"hour_low": max(hour - 1, 0),
		"hour_high": min(hour + 1, 23),
		"start_date": add_to_date(now, weeks=-int(weeks)).date(),
		"end_date": now.date(),
	}
	conditions += scope.row_sql("b", params)
	sales_column = "b.currency, SUM(b.`grand_total`) AS sales," if tier == "mgr" else ""
	group = "b.posting_date, b.currency" if tier == "mgr" else "b.posting_date"
	rows = frappe.db.sql(
		f"""
		SELECT b.`posting_date` AS d, {sales_column} SUM(b.`no_of_pax`) AS covers
		FROM `tabPOS Invoice` b
		WHERE {conditions}
		GROUP BY {group}
		ORDER BY b.`posting_date`
		""",
		params,
		as_dict=True,
	)

	daily_covers = {}
	for row in rows:
		daily_covers[row.d] = daily_covers.get(row.d, 0) + (row.covers or 0)

	def median(values):
		n = len(values)
		if not n:
			return 0
		mid = n // 2
		if n % 2:
			return values[mid]
		return round((values[mid - 1] + values[mid]) / 2, 2)

	result = {
		"sample_days": len(daily_covers),
		"median_covers": median(sorted(daily_covers.values())),
	}

	if tier == "mgr":
		currencies = {r.currency for r in rows}
		currency = currencies.pop() if len(currencies) == 1 else None
		result["currency"] = currency or None
		result["median_sales"] = median(sorted(r.sales or 0 for r in rows)) if currency else None
	frappe.cache().set_value(cache_key, result, expires_in_sec=300)
	return result


@frappe.whitelist(methods=["GET"])
def get_baseline_comparison(branch=None, window="today", weeks=6):
	"""Compare the current business-day-so-far sales/covers against a 6-week
	rolling baseline for the same weekday and time-of-day window (the
	"tonight vs a normal Tuesday" dashboard strip). `window` is currently
	informational (always compares business-day-start through now); accepted
	as a param so the frontend contract doesn't need to change if narrower
	windows are added later.
	"""
	scope = dashboard_scope(branch, managers_only=True)
	weeks = int(weeks)
	cache_key = f"ury_dashboard_baseline_comparison:v4:{scope.cache_scope}:{window!r}:{weeks}"
	cached = frappe.cache().get_value(cache_key)
	if cached:
		return cached

	# Shift each timestamp onto its outlet's business clock. Compare like
	# weekdays and elapsed shift times, including the hours after midnight.
	join = _settings_join("b.branch")
	stamp = _outlet_clock("TIMESTAMP(b.posting_date, b.posting_time)")
	now = _outlet_clock("%(site_now)s")
	params = {"site_now": get_datetime(), "weeks": weeks}
	conditions = scope.row_sql("b", params)
	source = f"""FROM `tabPOS Invoice` b {join}
	             WHERE b.docstatus = 1 AND b.status IN ('Consolidated', 'Paid') {conditions}
	             AND TIME({stamp}) <= TIME({now})"""
	# A day's money is scalar only if every invoice names the same currency.
	single_currency = "COUNT(DISTINCT NULLIF(b.currency, '')) = 1 AND COUNT(NULLIF(b.currency, '')) = COUNT(*)"
	amounts = (f"CASE WHEN {single_currency} THEN MIN(b.currency) END AS currency, "
	           f"CASE WHEN {single_currency} THEN SUM(b.grand_total) END AS sales")
	current_row = frappe.db.sql(
		f"""SELECT {amounts}, COUNT(*) AS invoice_count, SUM(b.no_of_pax) AS covers
		    {source} AND DATE({stamp}) = DATE({now})""", params, as_dict=True,
	)[0]
	currency = current_row.currency
	if current_row.get("invoice_count") == 0:
		currency = _empty_scope_currency(scope)
	current_sales = round(current_row.sales or 0, 2) if currency else None
	current_covers = current_row.covers or 0
	# Group by distance from the local trading day. Two outlets can be on
	# different business dates at the same instant.
	rows = frappe.db.sql(
		f"""SELECT DATEDIFF({now}, {stamp}) AS days_back, {amounts},
		           SUM(b.no_of_pax) AS covers
		    {source} AND WEEKDAY({stamp}) = WEEKDAY({now})
		    AND DATE({stamp}) >= DATE_SUB(DATE({now}), INTERVAL %(weeks)s WEEK)
		    AND DATE({stamp}) < DATE({now})
		    GROUP BY days_back ORDER BY days_back LIMIT %(weeks)s""", params, as_dict=True,
	)

	sample_days = len(rows)
	currencies = {r.currency for r in rows}
	baseline_currency = currencies.pop() if len(currencies) == 1 else None
	avg_sales = round(sum(r.sales or 0 for r in rows) / sample_days, 2) if baseline_currency else None
	comparable = bool(currency and currency == baseline_currency)
	avg_covers = round(sum(r.covers or 0 for r in rows) / sample_days, 1) if sample_days else 0

	def pct_delta(current, baseline):
		if not baseline:
			return None
		return round((current - baseline) / baseline * 100, 1)

	result = {
		"window": window,
		"currency": currency,
		"baseline_currency": baseline_currency,
		"sample_days": sample_days,
		"current": {"sales": current_sales, "covers": current_covers},
		"baseline": {"sales": avg_sales, "covers": avg_covers},
		"delta": {
			"sales": round(current_sales - avg_sales, 2) if comparable else None,
			"covers": round(current_covers - avg_covers, 1),
			"sales_pct": pct_delta(current_sales, avg_sales) if comparable else None,
			"covers_pct": pct_delta(current_covers, avg_covers),
		},
	}

	frappe.cache().set_value(cache_key, result, expires_in_sec=300)
	return result


@frappe.whitelist(methods=["GET"])
def get_floor_load(branch=None):
	scope = dashboard_scope(branch)
	branch = scope.branch
	cache_key = f"ury_dashboard_floor_load:v3:{scope.cache_scope}"
	cached = frappe.cache().get_value(cache_key)
	if cached:
		return cached

	conditions = "t.`occupied` = 1 AND i.`waiter` IS NOT NULL AND i.`waiter` != ''"
	params = {}
	if branch:
		conditions += f" AND t.`branch` {_sql_operator(branch)} %(branch)s"
		params["branch"] = branch

	rows = frappe.db.sql(
		f"""
		SELECT i.`waiter` AS waiter, COUNT(DISTINCT t.`name`) AS table_count
		FROM `tabURY Table` t
		JOIN `tabPOS Invoice` i ON (
			i.`restaurant_table` = t.`name`
			AND i.`docstatus` = 0 AND i.branch = t.branch {scope.row_sql("i", params)}
			AND i.`creation` = (
				SELECT MAX(i2.`creation`) FROM `tabPOS Invoice` i2
				WHERE i2.`restaurant_table` = t.`name` AND i2.`docstatus` = 0 AND i2.branch = t.branch {scope.row_sql("i2", params)}
			)
		)
		WHERE {conditions}
		GROUP BY i.`waiter`
		ORDER BY table_count DESC
		""",
		params,
		as_dict=True,
	)

	frappe.cache().set_value(cache_key, rows, expires_in_sec=30)
	return rows
