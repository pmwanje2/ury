"""Site-less tests for URY-DAYCLOSE-1: SAP OB52 / Fiori operational branch
day-close guardrails, CAS, FOR UPDATE NOWAIT lock, DST-safe cutoff & UTC
cooldown, privileged 4-factor override, standalone vs strictest-wins policy
composition, hotel-linked branch safety, and cashier shift handover isolation.
"""

from __future__ import annotations

import ast
import csv
import importlib
import json
import re
import sys
import unittest
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import MagicMock, patch
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[3]
APP = ROOT / "ury"


class _ValidationError(Exception):
	pass


class _PermissionError(Exception):
	pass


class _TimestampMismatchError(_ValidationError):
	pass


class _DocumentLockedError(_ValidationError):
	pass


class _QueryTimeoutError(Exception):
	pass


class _QueryDeadlockError(Exception):
	pass


class _Row(dict):
	__getattr__ = dict.get

	def __setattr__(self, key, value):
		self[key] = value


def _parse_date(val) -> date:
	if isinstance(val, datetime):
		return val.date()
	if isinstance(val, date):
		return val
	if val is None or str(val).strip() == "":
		raise ValueError("empty date")
	text = str(val).strip()[:10]
	return date.fromisoformat(text)


def _parse_datetime(val) -> datetime:
	if isinstance(val, datetime):
		return val
	if isinstance(val, date):
		return datetime.combine(val, time.min)
	text = str(val).strip()
	if text.endswith("Z"):
		text = text[:-1] + "+00:00"
	return datetime.fromisoformat(text)


def _ensure_siteless_frappe():
	"""Install a real-compatible site-less frappe module only when frappe is not installed."""
	if "frappe" in sys.modules:
		return sys.modules["frappe"]

	frappe_mod = ModuleType("frappe")
	frappe_mod.ValidationError = _ValidationError
	frappe_mod.PermissionError = _PermissionError
	frappe_mod.TimestampMismatchError = _TimestampMismatchError
	frappe_mod.DocumentLockedError = _DocumentLockedError
	frappe_mod.QueryTimeoutError = _QueryTimeoutError
	frappe_mod.QueryDeadlockError = _QueryDeadlockError
	frappe_mod.DoesNotExistError = KeyError
	frappe_mod._ = lambda msg, *args: msg
	frappe_mod._dict = _Row
	frappe_mod.flags = SimpleNamespace()
	frappe_mod.response = {}
	frappe_mod.conf = {}
	frappe_mod.local = SimpleNamespace()
	frappe_mod.session = SimpleNamespace(user="Administrator")
	frappe_mod.whitelist = lambda *a, **kw: (a[0] if a and callable(a[0]) else (lambda fn: fn))

	def _throw(msg, exc=None, title=None, **kwargs):
		raise (exc or frappe_mod.ValidationError)(msg)

	frappe_mod.throw = _throw
	frappe_mod.get_roles = lambda user=None: []
	frappe_mod.has_permission = lambda *a, **kw: True
	frappe_mod.get_all = lambda *a, **kw: []
	frappe_mod.get_list = lambda *a, **kw: []
	frappe_mod.get_doc = MagicMock()
	frappe_mod.new_doc = MagicMock()
	frappe_mod.log_error = MagicMock()
	frappe_mod.publish_realtime = MagicMock()
	frappe_mod.get_meta = lambda dt: SimpleNamespace(has_field=lambda f: True)
	frappe_mod.get_cached_value = lambda *a, **kw: None
	frappe_mod.cache = lambda: SimpleNamespace(get_value=lambda k: None, set_value=lambda *a, **kw: None)

	db = SimpleNamespace(
		get_value=lambda *a, **kw: None,
		set_value=lambda *a, **kw: None,
		count=lambda *a, **kw: 0,
		exists=lambda *a, **kw: False,
		sql=lambda *a, **kw: [],
		commit=lambda: None,
		rollback=lambda: None,
		after_commit=SimpleNamespace(add=lambda fn: None),
	)
	frappe_mod.db = db

	utils_mod = ModuleType("frappe.utils")
	utils_mod.cint = lambda v: int(float(v or 0))
	utils_mod.flt = lambda v, precision=None: (
		round(float(v or 0), precision) if precision is not None else float(v or 0)
	)
	utils_mod.getdate = lambda v=None: date.today() if v is None else _parse_date(v)
	utils_mod.add_days = lambda d, days: _parse_date(d) + timedelta(days=int(days))
	utils_mod.add_to_date = lambda dt, days=0: (
		_parse_datetime(dt) + timedelta(days=int(days))
		if isinstance(dt, datetime)
		else _parse_date(dt) + timedelta(days=int(days))
	)
	utils_mod.get_datetime = lambda v=None: datetime.now() if v is None else _parse_datetime(v)
	utils_mod.now_datetime = lambda: datetime(2026, 12, 12, 0, 5, 18)
	utils_mod.nowdate = lambda: "2026-12-12"
	utils_mod.get_time = lambda v: (
		v if isinstance(v, time) else time.fromisoformat(str(v)[:8])
	)
	utils_mod.get_system_timezone = lambda: "UTC"
	frappe_mod.utils = utils_mod

	model_mod = ModuleType("frappe.model")
	doc_mod = ModuleType("frappe.model.document")

	class _Document:
		def __init__(self, data=None):
			self.flags = _Row()
			self._is_new = True
			self._doc_before_save = None
			for k, v in (data or {}).items():
				setattr(self, k, v)

		def get(self, key, default=None):
			return getattr(self, key, default)

		def is_new(self):
			return bool(self._is_new)

		def get_doc_before_save(self):
			return self._doc_before_save

	doc_mod.Document = _Document

	sys.modules["frappe"] = frappe_mod
	sys.modules["frappe.utils"] = utils_mod
	sys.modules["frappe.model"] = model_mod
	sys.modules["frappe.model.document"] = doc_mod
	return frappe_mod


def _ensure_custom_field_stub():
	if "frappe.custom.doctype.custom_field.custom_field" in sys.modules:
		return sys.modules["frappe.custom.doctype.custom_field.custom_field"]
	for mod_name in (
		"frappe.custom",
		"frappe.custom.doctype",
		"frappe.custom.doctype.custom_field",
	):
		sys.modules.setdefault(mod_name, ModuleType(mod_name))
	cf_mod = ModuleType("frappe.custom.doctype.custom_field.custom_field")
	cf_mod.create_custom_fields = lambda fields, update=True: None
	sys.modules["frappe.custom.doctype.custom_field.custom_field"] = cf_mod
	return cf_mod


_FRAPPE = _ensure_siteless_frappe()
_ensure_custom_field_stub()


class _FakeMeta:
	def __init__(self, fields: set[str]):
		self._fields = set(fields)

	def has_field(self, fieldname: str) -> bool:
		return fieldname in self._fields


class _FakeDayCloseDoc(_Row):
	def __init__(self, data: dict, store: "_DayCloseMemoryEnv"):
		super().__init__(data)
		self._store = store
		self["flags"] = _Row()
		self._is_new = not bool(data.get("name"))

	def is_new(self):
		return bool(self._is_new)

	def insert(self, ignore_permissions: bool = False):
		dt = self.get("doctype")
		if dt == "URY Branch Day Close":
			if not ignore_permissions:
				schema = json.loads(
					(APP / "ury" / "doctype" / "ury_branch_day_close" / "ury_branch_day_close.json").read_text(encoding="utf-8")
				)
				actor = self._store.current_user
				roles = set(self._store.user_roles.get(actor, []))
				can_create = actor == "Administrator" or any(
					perm.get("role") in roles and perm.get("create") == 1
					for perm in schema.get("permissions", [])
				)
				if not can_create:
					_FRAPPE.throw("Not permitted to create URY Branch Day Close", _FRAPPE.PermissionError)
			bdc_mod = importlib.import_module("ury.ury.doctype.ury_branch_day_close.ury_branch_day_close")
			ctrl_cls = bdc_mod.URYBranchDayClose
			if hasattr(ctrl_cls, "before_insert"):
				ctrl_cls.before_insert(self)
			if hasattr(ctrl_cls, "validate"):
				ctrl_cls.validate(self)
			if not self.get("name"):
				self["name"] = f"BDC-{self.get('business_date')}-{self.get('branch')}"
			self.setdefault("creation", self._store.now_utc.replace(tzinfo=None))
			self._is_new = False
			self._store.branch_day_closes[self["name"]] = self
		elif dt == "Notification Log":
			self["name"] = f"NOTIF-{len(self._store.notifications) + 1}"
			self._store.notifications.append(dict(self))
		elif dt == "Comment":
			self["name"] = f"CMT-{len(self._store.comments) + 1}"
			self._store.comments.append(dict(self))
		return self


class _DayCloseMemoryEnv:
	"""Hermetic in-memory Frappe state for branch day-close guardrail tests."""

	def __init__(self):
		self.current_user = "manager@example.com"
		self.system_timezone = "UTC"
		self.now_utc = datetime(2026, 12, 12, 0, 5, 18, tzinfo=timezone.utc)
		self.installed_doctypes: set[str] = {
			"Branch",
			"Company",
			"URY Report Settings",
			"URY Branch Operating Schedule",
			"URY Branch Day Close",
			"POS Profile",
			"POS Opening Entry",
			"POS Closing Entry",
			"POS Invoice",
			"URY Table",
			"Work Order",
			"URY Wastage",
			"URY Fulfilment Record",
			"URY Fulfilment Posting Intent",
			"URY Stock Reservation",
			"Notification Log",
			"Comment",
			"User",
			"Has Role",
		}
		self.meta_fields: dict[str, set[str]] = {
			"Branch": {"name", "company", "custom_current_business_date"},
			"Property": {"name", "company", "timezone", "business_date"},
			"Approval Limit": {"name", "company", "day_close_earliest_time", "day_close_cooldown_minutes"},
			"URY Report Settings": {
				"name",
				"branch",
				"extended_hours",
				"hours",
				"day_close_earliest_time",
				"day_close_cooldown_minutes",
				"day_close_override_roles_preset",
			},
			"URY Branch Day Close": {
				"name",
				"branch",
				"company",
				"business_date",
				"status",
				"run_trigger",
				"closed_by",
				"closed_by_name",
				"closed_at_utc",
				"closed_at_local",
				"open_tills_count",
				"checklist_snapshot",
				"early_close_override",
				"early_close_reason_code",
				"early_close_rationale",
				"notes",
				"creation",
			},
		}
		self.user_roles: dict[str, list[str]] = {
			"Administrator": ["System Manager"],
			"manager@example.com": ["URY Manager"],
			"admin@example.com": ["URY Admin"],
			"finance@example.com": ["URY Manager", "Finance"],
			"fin_mgr@example.com": ["URY Manager", "Finance Manager"],
			"ob52@example.com": ["URY Manager", "MX_BC_FIN_DAYCLOSE_OVERRIDE_PROC"],
			"sysmgr@example.com": ["System Manager"],
			"cashier@example.com": ["URY Cashier"],
			"captain@example.com": ["URY Captain"],
			"sales@example.com": ["Sales User"],
		}
		self.user_names: dict[str, str] = {
			"Administrator": "Administrator",
			"manager@example.com": "Alex Manager",
			"admin@example.com": "Nora Admin",
			"finance@example.com": "Grace Finance",
			"fin_mgr@example.com": "David Finance Manager",
			"ob52@example.com": "Olivia Override",
			"sysmgr@example.com": "Sam SysMgr",
			"cashier@example.com": "Chris Cashier",
			"captain@example.com": "Carl Captain",
			"sales@example.com": "Sally Sales",
		}
		self.branches: dict[str, _Row] = {
			"Kampala Grill": _Row(
				name="Kampala Grill",
				company="Maximus Dining Ltd",
				custom_current_business_date="2026-12-12",
			),
		}
		self.schedules: dict[str, _Row] = {
			"Kampala Grill": _Row(name="Kampala Grill", branch="Kampala Grill", timezone="Africa/Kampala", enabled=1),
		}
		self.properties: dict[str, _Row] = {}
		self.report_settings: dict[str, _Row] = {
			"Kampala Grill": _Row(
				name="Kampala Grill",
				branch="Kampala Grill",
				extended_hours=0,
				hours=0,
				day_close_earliest_time="22:00",
				day_close_cooldown_minutes=120,
				day_close_override_roles_preset="Finance & Admin",
			),
		}
		self.approval_limits: list[_Row] = []
		self.branch_day_closes: dict[str, _Row] = {}
		self.notifications: list[dict] = []
		self.comments: list[dict] = []
		self.realtime_events: list[tuple[str, dict]] = []
		self.sql_log: list[tuple[str, tuple]] = []
		self.lock_error: Exception | None = None
		self.denied_permissions: set[tuple[str, str, str | None]] = set()
		self._saved_attrs: dict[str, object] = {}
		self._saved_utils: dict[str, object] = {}

	def _match(self, row: dict, filters) -> bool:
		if not filters:
			return True
		if isinstance(filters, str):
			return row.get("name") == filters
		for key, cond in filters.items():
			val = row.get(key)
			if isinstance(cond, (list, tuple)) and len(cond) == 2:
				op = str(cond[0]).lower()
				arg = cond[1]
				if op == "in" and val not in arg:
					return False
				if op == "not in" and val in arg:
					return False
				if op == "!=" and val == arg:
					return False
				if op == "=" and val != arg:
					return False
			else:
				if str(val) != str(cond) and val != cond:
					return False
		return True

	def _table(self, doctype: str) -> list[dict]:
		if doctype == "Branch":
			return list(self.branches.values())
		if doctype == "URY Branch Operating Schedule":
			return list(self.schedules.values())
		if doctype == "Property":
			return list(self.properties.values())
		if doctype == "URY Report Settings":
			return list(self.report_settings.values())
		if doctype == "Approval Limit":
			return list(self.approval_limits)
		if doctype == "URY Branch Day Close":
			return list(self.branch_day_closes.values())
		if doctype == "Has Role":
			rows = []
			for user, roles in self.user_roles.items():
				for role in roles:
					rows.append({"parent": user, "parenttype": "User", "role": role})
			return rows
		if doctype == "User":
			return [
				{"name": u, "full_name": self.user_names.get(u, u), "enabled": 1}
				for u in self.user_roles
			]
		return []

	def install(self):
		frp = _FRAPPE
		utils = sys.modules["frappe.utils"]

		for attr in (
			"session", "flags", "response", "get_roles", "has_permission",
			"get_all", "get_list", "get_doc", "new_doc", "get_meta",
			"log_error", "publish_realtime", "db",
		):
			self._saved_attrs[attr] = getattr(frp, attr, None)
		for attr in ("now_datetime", "nowdate", "get_system_timezone"):
			self._saved_utils[attr] = getattr(utils, attr, None)

		env = self

		class _Session:
			@property
			def user(self):
				return env.current_user

			@user.setter
			def user(self, value):
				env.current_user = value

		frp.session = _Session()
		frp.flags = SimpleNamespace()
		frp.response = {}
		frp.get_roles = lambda user=None: list(env.user_roles.get(user or env.current_user, []))

		def has_permission(doctype, ptype="read", doc=None, user=None, **kwargs):
			actor = user or env.current_user
			if actor == "Administrator":
				return True
			if (doctype, ptype, doc) in env.denied_permissions or (doctype, ptype, None) in env.denied_permissions:
				return False
			return True

		frp.has_permission = has_permission
		frp.get_meta = lambda dt: _FakeMeta(env.meta_fields.get(dt, set())) if dt in env.installed_doctypes else None
		frp.publish_realtime = lambda event, message=None, **kw: env.realtime_events.append((event, message))
		frp.log_error = MagicMock()

		def get_value(doctype, filters=None, fieldname="name", as_dict=False, for_update=False, **kwargs):
			if doctype == "User" and isinstance(filters, str):
				if fieldname == "full_name":
					return env.user_names.get(filters)
			rows = [r for r in env._table(doctype) if env._match(r, filters)]
			if not rows:
				return None
			row = rows[0]
			if isinstance(fieldname, (list, tuple)):
				data = {f: row.get(f) for f in fieldname}
				return _Row(data) if as_dict else tuple(data[f] for f in fieldname)
			if as_dict:
				return _Row({fieldname: row.get(fieldname)})
			return row.get(fieldname)

		def set_value(doctype, name, fieldname, value=None, **kwargs):
			target = None
			if doctype == "Branch" and name in env.branches:
				target = env.branches[name]
			elif doctype == "URY Report Settings" and name in env.report_settings:
				target = env.report_settings[name]
			if target is not None:
				if isinstance(fieldname, dict):
					target.update(fieldname)
				else:
					target[fieldname] = value

		def exists(doctype, filters=None):
			if doctype == "DocType":
				return filters in env.installed_doctypes
			rows = [r for r in env._table(doctype) if env._match(r, filters)]
			return rows[0].get("name") if rows else None

		def get_all(doctype, filters=None, fields=None, pluck=None, order_by=None, limit=None, limit_page_length=None, **kwargs):
			rows = [dict(r) for r in env._table(doctype) if env._match(r, filters)]
			if order_by and doctype == "URY Branch Day Close":
				rows.sort(
					key=lambda r: (str(r.get("business_date") or ""), str(r.get("creation") or "")),
					reverse=("desc" in order_by.lower()),
				)
			cap = limit if limit is not None else (limit_page_length if limit_page_length else None)
			if cap:
				rows = rows[:cap]
			if pluck:
				return [r.get(pluck) for r in rows]
			if fields:
				return [_Row({f: r.get(f) for f in fields}) for r in rows]
			return [_Row(r) for r in rows]

		def sql(query, values=None, as_dict=False, **kwargs):
			env.sql_log.append((query, tuple(values) if isinstance(values, (list, tuple)) else (values,)))
			if "FOR UPDATE" in query.upper() and "TABBRANCH" in query.upper():
				if env.lock_error is not None:
					raise env.lock_error
				branch_name = values[0] if isinstance(values, (list, tuple)) and values else None
				row = env.branches.get(branch_name)
				if not row:
					return []
				return [_Row(dict(row))] if as_dict else [(row.get("name"),)]
			return []

		def get_doc(arg1, arg2=None, **kwargs):
			if isinstance(arg1, dict):
				return _FakeDayCloseDoc(arg1, env)
			if arg1 == "URY Branch Day Close" and arg2 in env.branch_day_closes:
				return env.branch_day_closes[arg2]
			raise KeyError(f"{arg1} {arg2}")

		frp.get_all = get_all
		frp.get_list = get_all
		frp.get_doc = get_doc
		frp.new_doc = lambda dt: _FakeDayCloseDoc({"doctype": dt}, env)
		frp.db = SimpleNamespace(
			get_value=get_value,
			set_value=set_value,
			count=lambda dt, flt=None: len([r for r in env._table(dt) if env._match(r, flt)]),
			exists=exists,
			has_column=lambda dt, col: col in env.meta_fields.get(dt, set()),
			sql=sql,
			commit=lambda: None,
			rollback=lambda: None,
			after_commit=SimpleNamespace(add=lambda fn: fn()),
		)

		utils.get_system_timezone = lambda: env.system_timezone
		utils.now_datetime = lambda: env.now_utc.astimezone(ZoneInfo(env.system_timezone)).replace(tzinfo=None)
		utils.nowdate = lambda: env.now_utc.astimezone(ZoneInfo(env.system_timezone)).date().isoformat()

	def restore(self):
		frp = _FRAPPE
		utils = sys.modules["frappe.utils"]
		for attr, val in self._saved_attrs.items():
			setattr(frp, attr, val)
		for attr, val in self._saved_utils.items():
			setattr(utils, attr, val)


class TestDayCloseGuardSchemaAndWhiteLabel(unittest.TestCase):
	"""Schema, Desk translations, Custom Field fixtures, and vendor-free contracts."""

	def test_branch_day_close_doctype_schema_and_translation(self):
		dt_path = APP / "ury" / "doctype" / "ury_branch_day_close" / "ury_branch_day_close.json"
		self.assertTrue(dt_path.is_file(), f"Missing DocType schema: {dt_path}")
		schema = json.loads(dt_path.read_text(encoding="utf-8"))
		self.assertEqual(schema["name"], "URY Branch Day Close")
		fields = {f["fieldname"]: f for f in schema["fields"]}
		expected_fields = {
			"branch", "company", "business_date", "status", "run_trigger",
			"closed_by", "closed_by_name", "closed_at_utc", "closed_at_local",
			"open_tills_count", "checklist_snapshot", "early_close_override",
			"early_close_reason_code", "early_close_rationale", "notes",
		}
		self.assertTrue(expected_fields.issubset(fields.keys()), expected_fields - set(fields.keys()))
		self.assertIn("Completed", fields["status"]["options"])
		self.assertIn("Completed with Warnings", fields["status"]["options"])
		self.assertIn("Manual", fields["run_trigger"]["options"])
		self.assertIn("Scheduled", fields["run_trigger"]["options"])
		self.assertIn("Synced", fields["run_trigger"]["options"])

		en_csv = APP / "translations" / "en.csv"
		with en_csv.open(encoding="utf-8", newline="") as handle:
			mapping = {row[0]: row[1] for row in list(csv.reader(handle))[1:] if len(row) >= 2}
		self.assertEqual(mapping.get("URY Branch Day Close"), "Branch Day Close")

	def test_branch_custom_business_date_fixture_and_hooks(self):
		custom_fields = json.loads((APP / "fixtures" / "custom_field.json").read_text(encoding="utf-8"))
		match = next((f for f in custom_fields if f.get("name") == "Branch-custom_current_business_date"), None)
		self.assertIsNotNone(match, "Missing Branch-custom_current_business_date in custom_field.json")
		self.assertEqual(match["dt"], "Branch")
		self.assertEqual(match["fieldname"], "custom_current_business_date")
		self.assertEqual(match["fieldtype"], "Date")
		self.assertEqual(match["read_only"], 1)
		hooks_text = (APP / "hooks.py").read_text(encoding="utf-8")
		self.assertIn('"Branch-custom_current_business_date"', hooks_text)

	def test_report_settings_has_day_close_guardrail_fields(self):
		rs_path = APP / "ury" / "doctype" / "ury_report_settings" / "ury_report_settings.json"
		schema = json.loads(rs_path.read_text(encoding="utf-8"))
		fields = {f["fieldname"]: f for f in schema["fields"]}
		self.assertIn("day_close_earliest_time", fields)
		self.assertEqual(fields["day_close_earliest_time"].get("default"), "22:00")
		self.assertIn("day_close_cooldown_minutes", fields)
		self.assertEqual(str(fields["day_close_cooldown_minutes"].get("default")), "120")
		self.assertIn("day_close_override_roles_preset", fields)
		self.assertEqual(fields["day_close_override_roles_preset"].get("default"), "Finance & Admin")

	def test_no_ury_refusal_codes_in_day_close_modules(self):
		for rel in (
			"ury/report_api/day_close_guard.py",
			"ury/report_api/day_close.py",
			"ury/doctype/ury_report_settings/ury_report_settings.py",
		):
			path = APP / rel
			self.assertTrue(path.is_file(), f"Missing production file: {path}")
			text = path.read_text(encoding="utf-8")
			self.assertNotRegex(text, r"""['"][^'"\n]*\bURY-[A-Z0-9]+-[A-Z0-9-]+\b""")
			self.assertNotRegex(text, r"\[URY-[A-Z0-9-]+")

	def test_branch_day_close_permissions_are_read_only_audit_ledger(self):
		"""[P1-2] URY Branch Day Close must be server-insert-only (read/export/print/report only)."""
		dt_path = APP / "ury" / "doctype" / "ury_branch_day_close" / "ury_branch_day_close.json"
		schema = json.loads(dt_path.read_text(encoding="utf-8"))
		perms = schema.get("permissions", [])
		roles = {p.get("role") for p in perms}
		self.assertTrue(
			{"System Manager", "URY Admin", "URY Manager", "Accounts Manager"}.issubset(roles),
			roles,
		)
		for perm in perms:
			with self.subTest(role=perm.get("role")):
				for forbidden in ("create", "write", "delete", "submit", "cancel", "amend"):
					self.assertFalse(perm.get(forbidden), f"{perm.get('role')} must not have {forbidden}")
				for required in ("read", "export", "print", "report"):
					self.assertEqual(perm.get(required), 1, f"{perm.get('role')} missing {required}")

	def test_branch_custom_business_date_permlevel_and_validate_hook_wired(self):
		"""[P1-3] Branch.custom_current_business_date must be permlevel 1 in fixture & patch and guarded in hooks.py."""
		custom_fields = json.loads((APP / "fixtures" / "custom_field.json").read_text(encoding="utf-8"))
		match = next((f for f in custom_fields if f.get("name") == "Branch-custom_current_business_date"), None)
		self.assertIsNotNone(match)
		self.assertEqual(match.get("permlevel"), 1)
		self.assertEqual(match.get("read_only"), 1)

		patch_mod = importlib.import_module("ury.patches.v3_48.add_branch_day_close_fields")
		patch_fields = patch_mod.BRANCH_DAY_CLOSE_FIELDS.get("Branch", [])
		patch_field = next((f for f in patch_fields if f.get("fieldname") == "custom_current_business_date"), None)
		self.assertIsNotNone(patch_field)
		self.assertEqual(patch_field.get("permlevel"), 1)
		self.assertEqual(patch_field.get("read_only"), 1)

		hooks_ast = ast.parse((APP / "hooks.py").read_text(encoding="utf-8"))
		doc_events = None
		for node in hooks_ast.body:
			if isinstance(node, ast.Assign):
				for target in node.targets:
					if isinstance(target, ast.Name) and target.id == "doc_events":
						doc_events = ast.literal_eval(node.value)
		self.assertIsInstance(doc_events, dict)
		branch_validate = doc_events.get("Branch", {}).get("validate")
		handlers = [branch_validate] if isinstance(branch_validate, str) else list(branch_validate or [])
		self.assertIn("ury.ury.api.table_reservation.validate_branch_reservation_settings", handlers)
		self.assertIn("ury.ury.report_api.day_close_guard.validate_branch_business_date_mutation", handlers)


class TestDayCloseGuardPureLogic(unittest.TestCase):
	"""DST-safe clock math, timezone resolution, bounds validation, and policy composition."""

	def setUp(self):
		self.env = _DayCloseMemoryEnv()
		self.env.install()
		self.guard = importlib.import_module("ury.ury.report_api.day_close_guard")

	def tearDown(self):
		self.env.restore()

	def test_l1_constants_and_reason_codes_exact(self):
		g = self.guard
		self.assertEqual(g.EARLIEST_CLOSE_MIN, time(18, 0))
		self.assertEqual(g.EARLIEST_CLOSE_MAX, time(23, 59))
		self.assertEqual(g.DEFAULT_EARLIEST_CLOSE, time(22, 0))
		self.assertEqual(g.COOLDOWN_MIN_MINUTES, 30)
		self.assertEqual(g.COOLDOWN_MAX_MINUTES, 720)
		self.assertEqual(g.DEFAULT_COOLDOWN_MINUTES, 120)
		self.assertEqual(g.RECENTLY_CLOSED_WINDOW_MINUTES, 360)
		self.assertEqual(g.MIN_RATIONALE_LENGTH, 15)
		self.assertEqual(g.MAX_RATIONALE_LENGTH, 500)
		self.assertEqual(g.MIN_DISTINCT_ALNUM, 3)
		self.assertEqual(
			[code for code, _ in g.EARLY_CLOSE_REASON_CODES],
			[
				"SEASONAL_SHUTDOWN",
				"EMERGENCY_EARLY_CLOSE",
				"PROPERTY_TRANSFER_CUTOVER",
				"AUDIT_CORRECTION_APPROVED",
				"OTHER",
			],
		)
		for excluded in ("URY Cashier", "URY Captain", "Sales User", "URY Manager"):
			self.assertNotIn(excluded, g.EARLY_CLOSE_PERMITTED_ROLE_CEILING)
		for allowed in (
			"MX_BC_FIN_DAYCLOSE_OVERRIDE_PROC",
			"Finance",
			"Finance Manager",
			"URY Finance",
			"Accounts Manager",
			"URY Admin",
			"URY Owner",
			"System Manager",
			"Administrator",
		):
			self.assertIn(allowed, g.EARLY_CLOSE_PERMITTED_ROLE_CEILING)

	def test_timezone_resolution_precedence(self):
		g = self.guard
		# 1. URY Branch Operating Schedule wins
		self.assertEqual(g.branch_tz_name("Kampala Grill"), "Africa/Kampala")

		# 2. Linked Property.timezone via Branch.custom_property when schedule TZ missing/invalid
		self.env.schedules["Kampala Grill"]["timezone"] = "Not/A_Zone"
		self.env.installed_doctypes.add("Property")
		self.env.meta_fields["Branch"].add("custom_property")
		self.env.branches["Kampala Grill"]["custom_property"] = "Tankhill Inn"
		self.env.properties["Tankhill Inn"] = _Row(
			name="Tankhill Inn", company="Maximus Dining Ltd", timezone="Africa/Nairobi", business_date="2026-12-12"
		)
		self.assertEqual(g.branch_tz_name("Kampala Grill"), "Africa/Nairobi")

		# 3. System timezone fallback when neither schedule nor Property provides valid TZ
		self.env.properties["Tankhill Inn"]["timezone"] = ""
		self.env.system_timezone = "America/New_York"
		self.assertEqual(g.branch_tz_name("Kampala Grill"), "America/New_York")

		# 4. Ultimate UTC fallback if system TZ invalid
		self.env.system_timezone = "Invalid/Timezone"
		self.assertEqual(g.branch_tz_name("Kampala Grill"), "UTC")

	def test_dst_fall_back_uses_fold_1_and_spring_forward_steps_out_of_gap(self):
		g = self.guard
		# America/New_York fall-back: 2026-11-01 01:30 occurs twice (-04:00 EDT = 05:30Z, -05:00 EST = 06:30Z).
		# Fail-closed fold=1 MUST choose the LATER instant (06:30Z).
		fb_utc, fb_local = g.resolve_local_cutoff_utc(date(2026, 11, 1), time(1, 30), "America/New_York")
		self.assertEqual(fb_utc, datetime(2026, 11, 1, 6, 30, tzinfo=timezone.utc))
		self.assertEqual(fb_local.fold, 1)

		# America/New_York spring-forward: 2026-03-08 02:30 does not exist (clocks jump 02:00 -> 03:00 EDT / 07:00Z).
		sf_utc, sf_local = g.resolve_local_cutoff_utc(date(2026, 3, 8), time(2, 30), "America/New_York")
		self.assertEqual(sf_utc, datetime(2026, 3, 8, 7, 0, tzinfo=timezone.utc))
		self.assertEqual((sf_local.date(), sf_local.time()), (date(2026, 3, 8), time(3, 0)))

		# Aware-UTC cooldown across America/New_York fall-back (01:15 EDT = 05:15Z + 120m = 07:15Z = 02:15 EST)
		self.env.schedules["Kampala Grill"]["timezone"] = "America/New_York"
		self.env.branches["Kampala Grill"]["custom_current_business_date"] = "2026-11-01"
		self.env.branch_day_closes["BDC-2026-10-31-Kampala Grill"] = _Row(
			name="BDC-2026-10-31-Kampala Grill",
			branch="Kampala Grill",
			business_date="2026-10-31",
			status="Completed",
			run_trigger="Manual",
			closed_by="manager@example.com",
			closed_by_name="Alex Manager",
			closed_at_utc=datetime(2026, 11, 1, 5, 15, 0),
			closed_at_local="2026-11-01T01:15:00-04:00",
			open_tills_count=0,
			early_close_override=0,
		)
		ctx = g.build_close_context(
			"Kampala Grill",
			user="manager@example.com",
			now_utc=datetime(2026, 11, 1, 6, 45, 0, tzinfo=timezone.utc),
		)
		self.assertEqual(ctx["close_window"]["cooldown_until_utc"], "2026-11-01T07:15:00Z")
		self.assertEqual(ctx["close_window"]["cooldown_until_local"], "2026-11-01T02:15:00-05:00")

	def test_settings_validation_bounds_raise_fin_dayclose_008(self):
		g = self.guard
		self.assertEqual(g.validate_earliest_close_time("22:00"), "22:00")
		self.assertEqual(g.validate_earliest_close_time("18:00"), "18:00")
		self.assertEqual(g.validate_earliest_close_time("23:59"), "23:59")
		for bad_time in ("17:59", "05:00", "24:00", "invalid", "", None):
			with self.subTest(bad_time=bad_time):
				with self.assertRaises(_FRAPPE.ValidationError) as ctx:
					g.validate_earliest_close_time(bad_time)
				self.assertEqual(ctx.exception.day_close_refusal["rule_id"], "FIN-DAYCLOSE-008")
				self.assertEqual(ctx.exception.day_close_refusal["reason_code"], "FIN-DAYCLOSE-POLICY-BOUNDS")

		self.assertEqual(g.validate_cooldown_minutes(30), 30)
		self.assertEqual(g.validate_cooldown_minutes(720), 720)
		for bad_cool in (0, 29, 721, -10, 45.5, True, "", None, "abc"):
			with self.subTest(bad_cool=bad_cool):
				with self.assertRaises(_FRAPPE.ValidationError) as ctx:
					g.validate_cooldown_minutes(bad_cool)
				self.assertEqual(ctx.exception.day_close_refusal["rule_id"], "FIN-DAYCLOSE-008")
				self.assertEqual(ctx.exception.day_close_refusal["reason_code"], "FIN-DAYCLOSE-POLICY-BOUNDS")

		for valid_preset in ("Finance & Admin", "Admin only", "System Manager only"):
			self.assertEqual(g.validate_override_roles_preset(valid_preset), valid_preset)
		for bad_preset in ("URY Cashier", "Finance & Cashier", "", None):
			with self.subTest(bad_preset=bad_preset):
				with self.assertRaises(_FRAPPE.ValidationError) as ctx:
					g.validate_override_roles_preset(bad_preset)
				self.assertEqual(ctx.exception.day_close_refusal["rule_id"], "FIN-DAYCLOSE-008")
				self.assertEqual(ctx.exception.day_close_refusal["reason_code"], "FIN-DAYCLOSE-POLICY-BOUNDS")

		# URYReportSettings.validate() enforces the exact same FIN-DAYCLOSE-008 guard
		rs_mod = importlib.import_module("ury.ury.doctype.ury_report_settings.ury_report_settings")
		bad_doc = rs_mod.URYReportSettings({
			"extended_hours": 0,
			"hours": 0,
			"day_close_earliest_time": "17:00",
			"day_close_cooldown_minutes": 120,
			"day_close_override_roles_preset": "Finance & Admin",
		})
		with self.assertRaises(_FRAPPE.ValidationError) as ctx:
			bad_doc.validate()
		self.assertEqual(ctx.exception.day_close_refusal["rule_id"], "FIN-DAYCLOSE-008")

	def test_effective_policy_standalone_vs_strictest_wins_company_floor(self):
		g = self.guard
		# Standalone (Approval Limit absent): uses branch setting
		self.env.installed_doctypes.discard("Approval Limit")
		self.env.report_settings["Kampala Grill"]["day_close_earliest_time"] = "21:00"
		self.env.report_settings["Kampala Grill"]["day_close_cooldown_minutes"] = 90
		pol = g.effective_policy("Kampala Grill", "Maximus Dining Ltd")
		self.assertEqual(pol["earliest_manual_close_time"], "21:00")
		self.assertEqual(pol["cooldown_minutes"], 90)
		self.assertEqual(pol["policy_source"], "branch_setting")
		self.assertIsNone(pol["effective_floor_notice"])

		# Company Approval Limit floor present and STRICTER: strictest-wins
		self.env.installed_doctypes.add("Approval Limit")
		self.env.approval_limits.append(_Row(
			name="AL-1",
			company="Maximus Dining Ltd",
			day_close_earliest_time="22:30",
			day_close_cooldown_minutes=180,
		))
		pol2 = g.effective_policy("Kampala Grill", "Maximus Dining Ltd")
		self.assertEqual(pol2["earliest_manual_close_time"], "22:30")
		self.assertEqual(pol2["cooldown_minutes"], 180)
		self.assertEqual(pol2["policy_source"], "company_floor")
		self.assertIn("22:30", pol2["effective_floor_notice"])
		self.assertIn("180", pol2["effective_floor_notice"])

		# Branch setting STRICTER than company floor: branch setting wins
		self.env.report_settings["Kampala Grill"]["day_close_earliest_time"] = "23:15"
		self.env.report_settings["Kampala Grill"]["day_close_cooldown_minutes"] = 240
		pol3 = g.effective_policy("Kampala Grill", "Maximus Dining Ltd")
		self.assertEqual(pol3["earliest_manual_close_time"], "23:15")
		self.assertEqual(pol3["cooldown_minutes"], 240)
		self.assertEqual(pol3["policy_source"], "branch_setting")

	def test_string_stubbed_getdate_does_not_crash_resolve_cutoff_or_context(self):
		"""[P1-1] Stubbed frappe.utils.getdate returning str must not break resolve_local_cutoff_utc or context."""
		g = self.guard
		utils = sys.modules["frappe.utils"]
		with patch.object(utils, "getdate", side_effect=lambda v=None: str(v or "2026-12-12")[:10]):
			cutoff_utc, cutoff_local = g.resolve_local_cutoff_utc("2026-12-12", time(22, 0), "Africa/Kampala")
			self.assertEqual(cutoff_utc, datetime(2026, 12, 12, 19, 0, tzinfo=timezone.utc))
			self.assertEqual(cutoff_local.date(), date(2026, 12, 12))

			ctx = g.build_close_context(
				"Kampala Grill",
				user="manager@example.com",
				now_utc=datetime(2026, 12, 12, 19, 30, 0, tzinfo=timezone.utc),
			)
			self.assertEqual(ctx["business_date"], "2026-12-12")
			self.assertEqual(ctx["close_window"]["state"], "eligible")

			res = g.enforce_branch_day_close(
				"Kampala Grill",
				expected_business_date="2026-12-12",
				user="manager@example.com",
				now_utc=datetime(2026, 12, 12, 19, 30, 0, tzinfo=timezone.utc),
			)
			self.assertEqual(res["business_date"], "2026-12-12")


class TestDayCloseEndpointsAndInvariants(unittest.TestCase):
	"""End-to-end siteless tests for get_close_day_context, close_branch_day,
	recover_stuck_branch_business_date, hotel safety, and shift handover isolation."""

	def setUp(self):
		self.env = _DayCloseMemoryEnv()
		self.env.install()
		self.guard = importlib.import_module("ury.ury.report_api.day_close_guard")
		self.day_close = importlib.import_module("ury.ury.report_api.day_close")

	def tearDown(self):
		self.env.restore()

	def test_tankhill_0305_replay_stale_cas_and_early_block(self):
		# 2026-12-11 closed at 03:00:55 EAT (00:00:55 UTC); branch BD rolled to 2026-12-12.
		self.env.branches["Kampala Grill"]["custom_current_business_date"] = "2026-12-12"
		self.env.branch_day_closes["BDC-2026-12-11-Kampala Grill"] = _Row(
			name="BDC-2026-12-11-Kampala Grill",
			branch="Kampala Grill",
			company="Maximus Dining Ltd",
			business_date="2026-12-11",
			status="Completed",
			run_trigger="Scheduled",
			closed_by="Administrator",
			closed_by_name="Automatic Day Close",
			closed_at_utc=datetime(2026, 12, 12, 0, 0, 55),
			closed_at_local="2026-12-12T03:00:55+03:00",
			open_tills_count=0,
			early_close_override=0,
		)
		# At 03:05:18 EAT (00:05:18 UTC)
		self.env.now_utc = datetime(2026, 12, 12, 0, 5, 18, tzinfo=timezone.utc)
		self.env.current_user = "manager@example.com"

		ctx = self.day_close.get_close_day_context("Kampala Grill")
		self.assertEqual(ctx["branch_timezone"], "Africa/Kampala")
		self.assertEqual(ctx["branch_date"], "2026-12-12")
		self.assertEqual(ctx["business_date"], "2026-12-12")
		self.assertTrue(ctx["close_window"]["recently_closed"])
		self.assertEqual(ctx["close_window"]["state"], "early_blocked")
		self.assertEqual(ctx["last_closed_day"]["business_date"], "2026-12-11")

		# Layer 1: Stale tab sends expected_business_date="2026-12-11" -> FIN-DAYCLOSE-002
		with self.assertRaises(_FRAPPE.TimestampMismatchError) as stale:
			self.day_close.close_branch_day("Kampala Grill", expected_business_date="2026-12-11")
		refusal = stale.exception.day_close_refusal
		self.assertEqual(refusal["rule_id"], "FIN-DAYCLOSE-002")
		self.assertEqual(refusal["reason_code"], "FIN-DAYCLOSE-DATE-CONFLICT")
		self.assertEqual(refusal["stage"], "optimistic_lock_conflict")
		self.assertTrue(refusal["recoverable"])
		self.assertFalse(refusal["retryable"])
		self.assertEqual(refusal["expected"]["current_business_date"], "2026-12-12")
		self.assertEqual(refusal["last_closed_day"]["business_date"], "2026-12-11")
		self.assertEqual(_FRAPPE.response["day_close_refusal"], refusal)
		self.assertEqual(_FRAPPE.flags.day_close_refusal, refusal)

		# Layer 2: Fresh tab sends expected_business_date="2026-12-12" -> FIN-DAYCLOSE-003
		with self.assertRaises(_FRAPPE.ValidationError) as early:
			self.day_close.close_branch_day("Kampala Grill", expected_business_date="2026-12-12")
		refusal2 = early.exception.day_close_refusal
		self.assertEqual(refusal2["rule_id"], "FIN-DAYCLOSE-003")
		self.assertEqual(refusal2["reason_code"], "FIN-DAYCLOSE-EARLY-BLOCKED")
		self.assertEqual(refusal2["stage"], "controller_validate")
		self.assertFalse(refusal2["recoverable"])
		self.assertFalse(refusal2["retryable"])
		self.assertEqual(self.env.branches["Kampala Grill"]["custom_current_business_date"], "2026-12-12")
		self.assertEqual(len(self.env.branch_day_closes), 1)

	def test_multi_day_catchup_exempt_from_cooldown_and_4th_click_blocked(self):
		self.env.branches["Kampala Grill"]["custom_current_business_date"] = "2026-12-09"
		self.env.current_user = "manager@example.com"
		# 22:15 EAT = 19:15 UTC on 2026-12-12 (PAST the 22:00 cutoff!)
		self.env.now_utc = datetime(2026, 12, 12, 19, 15, 0, tzinfo=timezone.utc)

		for day, nxt in (("2026-12-09", "2026-12-10"), ("2026-12-10", "2026-12-11"), ("2026-12-11", "2026-12-12")):
			ctx = self.day_close.get_close_day_context("Kampala Grill")
			self.assertEqual(ctx["close_window"]["state"], "catching_up")
			res = self.day_close.close_branch_day("Kampala Grill", expected_business_date=day)
			self.assertEqual(res["business_date"], day)
			self.assertEqual(res["next_business_date"], nxt)
			self.assertEqual(self.env.branches["Kampala Grill"]["custom_current_business_date"], nxt)
			self.env.now_utc += timedelta(seconds=30)

		# Accidental 4th click on 2026-12-12 at 22:16:30 EAT: passes 22:00 cutoff,
		# MUST STILL BE BLOCKED by 120-minute post-close cooldown!
		with self.assertRaises(_FRAPPE.ValidationError) as fourth:
			self.day_close.close_branch_day("Kampala Grill", expected_business_date="2026-12-12")
		self.assertEqual(fourth.exception.day_close_refusal["rule_id"], "FIN-DAYCLOSE-003")
		self.assertEqual(fourth.exception.day_close_refusal["reason_code"], "FIN-DAYCLOSE-EARLY-BLOCKED")
		self.assertEqual(self.env.branches["Kampala Grill"]["custom_current_business_date"], "2026-12-12")

	def test_future_business_date_never_overridable_even_by_administrator(self):
		self.env.branches["Kampala Grill"]["custom_current_business_date"] = "2026-12-13"
		# 2026-12-12 23:30 EAT = 20:30 UTC (branch date is 2026-12-12 < 2026-12-13)
		self.env.now_utc = datetime(2026, 12, 12, 20, 30, 0, tzinfo=timezone.utc)
		self.env.current_user = "Administrator"

		ctx = self.day_close.get_close_day_context("Kampala Grill")
		self.assertEqual(ctx["close_window"]["state"], "future_blocked")
		self.assertFalse(ctx["close_window"]["early_close_override_allowed"])

		with self.assertRaises(_FRAPPE.ValidationError) as err:
			self.day_close.close_branch_day(
				"Kampala Grill",
				expected_business_date="2026-12-13",
				early_close_override=1,
				early_close_reason_code="EMERGENCY_EARLY_CLOSE",
				early_close_rationale="Attempting to close tomorrow early for maintenance.",
				confirm_business_date="2026-12-13",
			)
		refusal = err.exception.day_close_refusal
		self.assertEqual(refusal["rule_id"], "FIN-DAYCLOSE-006")
		self.assertEqual(refusal["reason_code"], "FIN-DAYCLOSE-FUTURE-DATE-BLOCKED")
		self.assertFalse(refusal["recoverable"])

	def test_missing_expected_business_date_raises_fin_dayclose_001(self):
		self.env.current_user = "manager@example.com"
		for missing in (None, "", "   ", "not-a-date"):
			with self.subTest(missing=missing):
				with self.assertRaises(_FRAPPE.ValidationError) as err:
					self.day_close.close_branch_day("Kampala Grill", expected_business_date=missing)
				self.assertEqual(err.exception.day_close_refusal["rule_id"], "FIN-DAYCLOSE-001")
				self.assertEqual(err.exception.day_close_refusal["reason_code"], "FIN-DAYCLOSE-DATE-REQUIRED")
				self.assertEqual(err.exception.day_close_refusal["stage"], "mandatory")

	def test_for_update_nowait_lock_contention_raises_fin_dayclose_007(self):
		self.env.current_user = "manager@example.com"
		self.env.now_utc = datetime(2026, 12, 12, 20, 0, 0, tzinfo=timezone.utc)  # 23:00 EAT eligible
		self.env.lock_error = _FRAPPE.QueryTimeoutError(3572, "Statement aborted because lock(s) could not be acquired immediately and NOWAIT is set.")
		with self.assertRaises(_FRAPPE.DocumentLockedError) as err:
			self.day_close.close_branch_day("Kampala Grill", expected_business_date="2026-12-12")
		refusal = err.exception.day_close_refusal
		self.assertEqual(refusal["rule_id"], "FIN-DAYCLOSE-007")
		self.assertEqual(refusal["reason_code"], "FIN-DAYCLOSE-LOCK-BUSY")
		self.assertEqual(refusal["stage"], "optimistic_lock_conflict")
		self.assertTrue(refusal["recoverable"])
		self.assertTrue(refusal["retryable"])
		self.assertEqual(refusal["expected"]["retry_after_ms"], 3000)
		self.assertTrue(any("FOR UPDATE NOWAIT" in q for q, _ in self.env.sql_log))

	def test_ob52_role_ceiling_tamper_resistance_and_zero_policy_leakage_on_004(self):
		# Tamper DB config directly to try to grant operational roles override rights!
		self.env.report_settings["Kampala Grill"]["day_close_override_roles_preset"] = "URY Cashier, URY Captain, Sales User, URY Manager"
		self.env.now_utc = datetime(2026, 12, 12, 8, 0, 0, tzinfo=timezone.utc)  # 11:00 EAT early

		# URY Manager can reach close_branch_day (passes require_manager), but MUST get FIN-DAYCLOSE-004 on override!
		self.env.current_user = "manager@example.com"
		self.assertFalse(self.guard.user_can_override_early_close("Kampala Grill", user="manager@example.com"))
		for op_user in ("cashier@example.com", "captain@example.com", "sales@example.com"):
			self.assertFalse(self.guard.user_can_override_early_close("Kampala Grill", user=op_user))

		with self.assertRaises(_FRAPPE.PermissionError) as err:
			self.day_close.close_branch_day(
				"Kampala Grill",
				expected_business_date="2026-12-12",
				early_close_override=1,
				early_close_reason_code="EMERGENCY_EARLY_CLOSE",
				early_close_rationale="Operational manager attempting unauthorized early override.",
				confirm_business_date="2026-12-12",
			)
		refusal = err.exception.day_close_refusal
		self.assertEqual(refusal["rule_id"], "FIN-DAYCLOSE-004")
		self.assertEqual(refusal["reason_code"], "FIN-DAYCLOSE-OVERRIDE-DENIED")
		self.assertEqual(refusal["stage"], "permission_doctype")
		self.assertFalse(refusal["recoverable"])
		# Zero policy leakage on permission denial!
		for forbidden_key in ("field", "expected", "next", "close_window", "last_closed_day"):
			self.assertNotIn(forbidden_key, refusal)

		# Preset "Admin only" denies Finance, permits URY Admin & MX_BC_FIN_DAYCLOSE_OVERRIDE_PROC
		self.env.report_settings["Kampala Grill"]["day_close_override_roles_preset"] = "Admin only"
		self.assertFalse(self.guard.user_can_override_early_close("Kampala Grill", user="finance@example.com"))
		self.assertTrue(self.guard.user_can_override_early_close("Kampala Grill", user="admin@example.com"))
		self.assertTrue(self.guard.user_can_override_early_close("Kampala Grill", user="ob52@example.com"))

		# Preset "System Manager only" denies URY Admin & Finance, permits System Manager
		self.env.report_settings["Kampala Grill"]["day_close_override_roles_preset"] = "System Manager only"
		self.assertFalse(self.guard.user_can_override_early_close("Kampala Grill", user="admin@example.com"))
		self.assertTrue(self.guard.user_can_override_early_close("Kampala Grill", user="sysmgr@example.com"))

	def test_four_factor_early_close_override_validation_and_audit_alert(self):
		self.env.now_utc = datetime(2026, 12, 12, 8, 0, 0, tzinfo=timezone.utc)  # 11:00 EAT early
		self.env.current_user = "finance@example.com"  # holds URY Manager + Finance

		ctx = self.day_close.get_close_day_context("Kampala Grill")
		self.assertEqual(ctx["close_window"]["state"], "early_override_eligible")
		self.assertTrue(ctx["close_window"]["early_close_override_allowed"])

		# Invalid reason code -> FIN-DAYCLOSE-005
		with self.assertRaises(_FRAPPE.ValidationError) as bad_code:
			self.day_close.close_branch_day(
				"Kampala Grill",
				expected_business_date="2026-12-12",
				early_close_override=1,
				early_close_reason_code="NOT_A_CODE",
				early_close_rationale="Planned utility shutdown approved by finance.",
				confirm_business_date="2026-12-12",
			)
		self.assertEqual(bad_code.exception.day_close_refusal["rule_id"], "FIN-DAYCLOSE-005")
		self.assertEqual(bad_code.exception.day_close_refusal["reason_code"], "FIN-DAYCLOSE-REASON-REQUIRED")

		# Short / repetitive rationale -> FIN-DAYCLOSE-005
		for bad_rationale in ("short", "aaaaaaaaaaaaaaa", "...............", "x" * 501):
			with self.subTest(bad_rationale=bad_rationale[:20]):
				with self.assertRaises(_FRAPPE.ValidationError) as bad_rat:
					self.day_close.close_branch_day(
						"Kampala Grill",
						expected_business_date="2026-12-12",
						early_close_override=1,
						early_close_reason_code="EMERGENCY_EARLY_CLOSE",
						early_close_rationale=bad_rationale,
						confirm_business_date="2026-12-12",
					)
				self.assertEqual(bad_rat.exception.day_close_refusal["rule_id"], "FIN-DAYCLOSE-005")

		# Mismatched confirm_business_date -> FIN-DAYCLOSE-009
		with self.assertRaises(_FRAPPE.ValidationError) as bad_confirm:
			self.day_close.close_branch_day(
				"Kampala Grill",
				expected_business_date="2026-12-12",
				early_close_override=1,
				early_close_reason_code="EMERGENCY_EARLY_CLOSE",
				early_close_rationale="Power outage forced immediate outlet closure.",
				confirm_business_date="2026-12-11",
			)
		self.assertEqual(bad_confirm.exception.day_close_refusal["rule_id"], "FIN-DAYCLOSE-009")
		self.assertEqual(bad_confirm.exception.day_close_refusal["reason_code"], "FIN-DAYCLOSE-CONFIRM-MISMATCH")

		# All 4 valid factors -> succeeds, records override, rolls BD, emits four-eyes alert
		res = self.day_close.close_branch_day(
			"Kampala Grill",
			expected_business_date="2026-12-12",
			early_close_override=1,
			early_close_reason_code="EMERGENCY_EARLY_CLOSE",
			early_close_rationale="Power outage forced immediate outlet closure.",
			confirm_business_date="2026-12-12",
			notes="Approved by regional GM",
		)
		self.assertTrue(res["early_close_override"])
		self.assertEqual(res["early_close_reason_code"], "EMERGENCY_EARLY_CLOSE")
		self.assertEqual(res["business_date"], "2026-12-12")
		self.assertEqual(res["next_business_date"], "2026-12-13")
		self.assertEqual(self.env.branches["Kampala Grill"]["custom_current_business_date"], "2026-12-13")

		saved = self.env.branch_day_closes[res["day_close"]]
		self.assertEqual(saved["early_close_override"], 1)
		self.assertEqual(saved["early_close_reason_code"], "EMERGENCY_EARLY_CLOSE")
		self.assertEqual(saved["early_close_rationale"], "Power outage forced immediate outlet closure.")
		self.assertEqual(saved["closed_by"], "finance@example.com")
		self.assertGreater(len(self.env.notifications), 0, "Four-eyes override alert must be emitted")
		self.assertTrue(
			any("EARLY-CLOSE OVERRIDE" in (c.get("content") or "") for c in self.env.comments),
			"Immutable override comment must be logged",
		)

	def test_hotel_linked_branch_reads_property_date_and_does_not_fork(self):
		self.env.installed_doctypes.add("Property")
		self.env.meta_fields["Branch"].add("custom_property")
		self.env.branches["Kampala Grill"]["custom_property"] = "Tankhill Inn"
		self.env.branches["Kampala Grill"]["custom_current_business_date"] = "2026-12-01"  # stale standalone date ignored
		self.env.properties["Tankhill Inn"] = _Row(
			name="Tankhill Inn",
			company="Maximus Dining Ltd",
			timezone="Africa/Kampala",
			business_date="2026-12-12",
		)
		self.env.current_user = "manager@example.com"
		self.env.now_utc = datetime(2026, 12, 12, 20, 0, 0, tzinfo=timezone.utc)  # 23:00 EAT

		ctx = self.day_close.get_close_day_context("Kampala Grill")
		self.assertEqual(ctx["business_date"], "2026-12-12")
		self.assertTrue(ctx["managed_by_hotel_audit"])
		self.assertEqual(ctx["linked_property"], "Tankhill Inn")
		self.assertTrue(ctx["hotel_audit_notice"])

		with self.assertRaises(_FRAPPE.ValidationError) as err:
			self.day_close.close_branch_day("Kampala Grill", expected_business_date="2026-12-12")
		self.assertEqual(err.exception.day_close_refusal["rule_id"], "FIN-DAYCLOSE-008")
		# Must never mutate standalone Branch.custom_current_business_date on hotel-linked branch
		self.assertEqual(self.env.branches["Kampala Grill"]["custom_current_business_date"], "2026-12-01")

	def test_stuck_date_detection_and_cas_recovery(self):
		self.env.branches["Kampala Grill"]["custom_current_business_date"] = "2026-12-12"
		self.env.branch_day_closes["BDC-2026-12-12-Kampala Grill"] = _Row(
			name="BDC-2026-12-12-Kampala Grill",
			branch="Kampala Grill",
			company="Maximus Dining Ltd",
			business_date="2026-12-12",
			status="Completed",
			run_trigger="Manual",
			closed_by="manager@example.com",
			closed_by_name="Alex Manager",
			closed_at_utc=datetime(2026, 12, 12, 19, 30, 0),
			closed_at_local="2026-12-12T22:30:00+03:00",
			open_tills_count=0,
			early_close_override=0,
		)
		self.env.current_user = "manager@example.com"
		self.env.now_utc = datetime(2026, 12, 12, 19, 35, 0, tzinfo=timezone.utc)

		ctx = self.day_close.get_close_day_context("Kampala Grill")
		self.assertEqual(ctx["close_window"]["state"], "stuck_date")
		self.assertIsNotNone(ctx["stuck_date"])

		# Stale CAS on recover fails with FIN-DAYCLOSE-002
		with self.assertRaises(_FRAPPE.TimestampMismatchError) as stale:
			self.day_close.recover_stuck_branch_business_date("Kampala Grill", expected_business_date="2026-12-11")
		self.assertEqual(stale.exception.day_close_refusal["rule_id"], "FIN-DAYCLOSE-002")

		# Exact CAS on recover advances D -> D + 1
		recovered = self.day_close.recover_stuck_branch_business_date("Kampala Grill", expected_business_date="2026-12-12")
		self.assertTrue(recovered["ok"])
		self.assertEqual(recovered["business_date"], "2026-12-12")
		self.assertEqual(recovered["next_business_date"], "2026-12-13")
		self.assertEqual(self.env.branches["Kampala Grill"]["custom_current_business_date"], "2026-12-13")

	def test_permission_and_manager_guards_on_context_and_close(self):
		# Non-manager cashier denied get_close_day_context & close_branch_day
		self.env.current_user = "cashier@example.com"
		with self.assertRaises(_FRAPPE.PermissionError):
			self.day_close.get_close_day_context("Kampala Grill")
		with self.assertRaises(_FRAPPE.PermissionError):
			self.day_close.close_branch_day("Kampala Grill", expected_business_date="2026-12-12")

		# Manager without Branch write perm denied close_branch_day
		self.env.current_user = "manager@example.com"
		self.env.denied_permissions.add(("Branch", "write", "Kampala Grill"))
		with self.assertRaises(_FRAPPE.PermissionError):
			self.day_close.close_branch_day("Kampala Grill", expected_business_date="2026-12-12")
		self.env.denied_permissions.clear()

		# get_close_day_checklist enriches response with close_window + business_date
		self.env.now_utc = datetime(2026, 12, 12, 20, 0, 0, tzinfo=timezone.utc)
		checklist = self.day_close.get_close_day_checklist("Kampala Grill", "2026-12-12")
		self.assertEqual(checklist["branch_timezone"], "Africa/Kampala")
		self.assertEqual(checklist["business_date"], "2026-12-12")
		self.assertEqual(checklist["close_window"]["state"], "eligible")

	def test_shift_handover_at_1100_before_cutoff_and_inside_cooldown_is_never_blocked(self):
		"""CRITICAL SHIFT HANDOVER ISOLATION:
		At 11:00 local time (well before 22:00 day-close cutoff AND inside 120-min
		post-close cooldown after a 10:30 day close), a cashier POS Closing Entry
		shift handover MUST succeed, while close_branch_day at 11:00 MUST be blocked."""
		# 1. Prove close_branch_day is blocked at 11:00 EAT (08:00 UTC), 30 min after 10:30 close
		self.env.branches["Kampala Grill"]["custom_current_business_date"] = "2026-12-12"
		self.env.branch_day_closes["BDC-2026-12-11-Kampala Grill"] = _Row(
			name="BDC-2026-12-11-Kampala Grill",
			branch="Kampala Grill",
			company="Maximus Dining Ltd",
			business_date="2026-12-11",
			status="Completed",
			run_trigger="Manual",
			closed_by="manager@example.com",
			closed_by_name="Alex Manager",
			closed_at_utc=datetime(2026, 12, 12, 7, 30, 0),
			closed_at_local="2026-12-12T10:30:00+03:00",
			open_tills_count=0,
			early_close_override=0,
		)
		self.env.now_utc = datetime(2026, 12, 12, 8, 0, 0, tzinfo=timezone.utc)  # 11:00 EAT
		self.env.current_user = "manager@example.com"
		with self.assertRaises(_FRAPPE.ValidationError) as blocked:
			self.day_close.close_branch_day("Kampala Grill", expected_business_date="2026-12-12")
		self.assertEqual(blocked.exception.day_close_refusal["rule_id"], "FIN-DAYCLOSE-003")

		# 2. Prove cashier till shift handover at 11:00 via till_controls.close_till_with_controls SUCCEEDS!
		from ury.ury_pos.test_till_close_controls import LoadedSlice2

		class _ShiftHandoverProbe(LoadedSlice2):
			def runTest(self):
				pass

		probe = _ShiftHandoverProbe()
		probe.setUp()
		try:
			probe.store.current_user = "cashier@example.com"
			probe.frappe.utils.now_datetime = lambda: datetime(2026, 12, 12, 11, 0, 0)
			probe.frappe.utils.nowdate = lambda: "2026-12-12"
			result = probe.tc.close_till_with_controls(
				"Main Till",
				"OPEN-MAIN-1",
				[{"mode_of_payment": "Cash", "closing_amount": 150000}],
			)
			self.assertTrue(result["name"])
			self.assertEqual(result["docstatus"], 1)
			self.assertEqual(probe.store.openings["OPEN-MAIN-1"]["status"], "Closed")
		finally:
			probe.doCleanups()

	def test_direct_branch_day_close_insert_blocked_and_cannot_forge_stuck_date_bypass(self):
		"""[P1-2] Direct URY Branch Day Close insert by URY Manager / URY Admin must fail closed
		so callers cannot forge a Completed row and abuse recover_stuck_branch_business_date."""
		self.env.branches["Kampala Grill"]["custom_current_business_date"] = "2026-12-12"
		self.env.now_utc = datetime(2026, 12, 12, 0, 5, 18, tzinfo=timezone.utc)  # 03:05 EAT early

		for actor in ("manager@example.com", "admin@example.com"):
			with self.subTest(actor=actor):
				self.env.current_user = actor
				forged = _FRAPPE.get_doc({
					"doctype": "URY Branch Day Close",
					"branch": "Kampala Grill",
					"company": "Maximus Dining Ltd",
					"business_date": "2026-12-12",
					"status": "Completed",
					"run_trigger": "Manual",
				})
				with self.assertRaises(_FRAPPE.PermissionError):
					forged.insert()

				# Even with ignore_permissions=True or a forged boolean flag, controller must refuse.
				forged_bypass = _FRAPPE.get_doc({
					"doctype": "URY Branch Day Close",
					"branch": "Kampala Grill",
					"company": "Maximus Dining Ltd",
					"business_date": "2026-12-12",
					"status": "Completed",
					"run_trigger": "Manual",
				})
				forged_bypass.flags.ury_day_close_document = True
				with self.assertRaises(_FRAPPE.PermissionError) as err:
					forged_bypass.insert(ignore_permissions=True)
				self.assertEqual(err.exception.day_close_refusal["rule_id"], "FIN-DAYCLOSE-004")

		self.assertEqual(len(self.env.branch_day_closes), 0)
		self.env.current_user = "manager@example.com"
		with self.assertRaises(_FRAPPE.ValidationError):
			self.day_close.recover_stuck_branch_business_date("Kampala Grill", expected_business_date="2026-12-12")
		self.assertEqual(self.env.branches["Kampala Grill"]["custom_current_business_date"], "2026-12-12")

		# Controller validate() must also enforce user_can_override_early_close when early_close_override == 1
		bdc_mod = importlib.import_module("ury.ury.doctype.ury_branch_day_close.ury_branch_day_close")
		override_doc = bdc_mod.URYBranchDayClose({
			"doctype": "URY Branch Day Close",
			"branch": "Kampala Grill",
			"business_date": "2026-12-12",
			"closed_by": "manager@example.com",
			"early_close_override": 1,
			"early_close_reason_code": "EMERGENCY_EARLY_CLOSE",
			"early_close_rationale": "Power outage forced immediate outlet closure.",
		})
		override_doc.flags.ury_day_close_document = override_doc
		self.env.current_user = "manager@example.com"
		with self.assertRaises(_FRAPPE.PermissionError) as ov_err:
			override_doc.validate()
		self.assertEqual(ov_err.exception.day_close_refusal["rule_id"], "FIN-DAYCLOSE-004")

		# Legitimate close_branch_day succeeds and pops the server-only flag in finally
		self.env.now_utc = datetime(2026, 12, 12, 20, 0, 0, tzinfo=timezone.utc)  # 23:00 EAT eligible
		res = self.day_close.close_branch_day("Kampala Grill", expected_business_date="2026-12-12")
		saved = self.env.branch_day_closes[res["day_close"]]
		self.assertIsNone(saved.flags.get("ury_day_close_document"))
		with self.assertRaises(_FRAPPE.PermissionError):
			bdc_mod.URYBranchDayClose.validate(saved)

	def test_direct_branch_business_date_mutation_blocked_on_validate(self):
		"""[P1-3] Direct Branch.custom_current_business_date mutation must fail closed on Branch validate."""
		doc_cls = sys.modules["frappe.model.document"].Document

		def make_branch_doc(new_val, *, prev_val="2026-12-12", is_new=False):
			doc = doc_cls({
				"doctype": "Branch",
				"name": "Kampala Grill",
				"custom_current_business_date": new_val,
			})
			doc._is_new = is_new
			doc._doc_before_save = None if is_new else _Row(
				name="Kampala Grill",
				custom_current_business_date=prev_val,
			)
			return doc

		self.env.branches["Kampala Grill"]["custom_current_business_date"] = "2026-12-12"

		# Rollback, roll-forward, or clearing an existing business date must be blocked
		for tampered in ("2026-12-11", "2026-12-13", "", None):
			with self.subTest(tampered=tampered):
				doc = make_branch_doc(tampered)
				with self.assertRaises(_FRAPPE.PermissionError) as err:
					self.guard.validate_branch_business_date_mutation(doc)
				self.assertEqual(err.exception.day_close_refusal["rule_id"], "FIN-DAYCLOSE-004")

		# Forged boolean flag (not identity `is doc`) must still be refused
		spoofed = make_branch_doc("2026-12-11")
		spoofed.flags.ury_day_close_branch_date_update = True
		with self.assertRaises(_FRAPPE.PermissionError) as spoof_err:
			self.guard.validate_branch_business_date_mutation(spoofed)
		self.assertEqual(spoof_err.exception.day_close_refusal["rule_id"], "FIN-DAYCLOSE-004")

		# Unrelated Branch save keeping the same business date (str or date) is allowed
		self.guard.validate_branch_business_date_mutation(make_branch_doc("2026-12-12"))
		self.guard.validate_branch_business_date_mutation(make_branch_doc(date(2026, 12, 12)))

		# Initial seed when previous value is unset (existing or new Branch) is allowed
		self.env.branches["Kampala Grill"]["custom_current_business_date"] = None
		self.guard.validate_branch_business_date_mutation(make_branch_doc("2026-12-12", prev_val=None))
		self.guard.validate_branch_business_date_mutation(make_branch_doc("2026-12-12", is_new=True))

		# Server-only identity flag allows controlled mutation
		self.env.branches["Kampala Grill"]["custom_current_business_date"] = "2026-12-12"
		trusted = make_branch_doc("2026-12-13")
		trusted.flags.ury_day_close_branch_date_update = trusted
		self.guard.validate_branch_business_date_mutation(trusted)

	def test_patch_backfills_unmigrated_report_settings_and_validate_still_rejects_zero(self):
		"""[P2-1] Patch must backfill unmigrated URY Report Settings rows (0/NULL/empty) to safe defaults
		while keeping URYReportSettings.validate() strict against explicit 0 cooldown."""
		self.env.report_settings["Legacy Branch"] = _Row(
			name="Legacy Branch",
			branch="Legacy Branch",
			day_close_earliest_time=None,
			day_close_cooldown_minutes=0,
			day_close_override_roles_preset="",
		)
		self.env.report_settings["Null Branch"] = _Row(
			name="Null Branch",
			branch="Null Branch",
			day_close_earliest_time="",
			day_close_cooldown_minutes=None,
			day_close_override_roles_preset=None,
		)
		self.env.report_settings["Custom Branch"] = _Row(
			name="Custom Branch",
			branch="Custom Branch",
			day_close_earliest_time="21:30",
			day_close_cooldown_minutes=90,
			day_close_override_roles_preset="Admin only",
		)

		patch_mod = importlib.import_module("ury.patches.v3_48.add_branch_day_close_fields")
		with patch.object(patch_mod, "create_custom_fields") as mock_create:
			patch_mod.execute()
			mock_create.assert_called_once()
			# Idempotent second execution
			patch_mod.execute()

		for name in ("Legacy Branch", "Null Branch"):
			row = self.env.report_settings[name]
			self.assertEqual(row["day_close_earliest_time"], "22:00")
			self.assertEqual(row["day_close_cooldown_minutes"], 120)
			self.assertEqual(row["day_close_override_roles_preset"], "Finance & Admin")

		custom = self.env.report_settings["Custom Branch"]
		self.assertEqual(custom["day_close_earliest_time"], "21:30")
		self.assertEqual(custom["day_close_cooldown_minutes"], 90)
		self.assertEqual(custom["day_close_override_roles_preset"], "Admin only")

		# Explicit save of 0 must still fail with FIN-DAYCLOSE-008
		rs_mod = importlib.import_module("ury.ury.doctype.ury_report_settings.ury_report_settings")
		zero_doc = rs_mod.URYReportSettings({
			"extended_hours": 0,
			"hours": 0,
			"day_close_earliest_time": "22:00",
			"day_close_cooldown_minutes": 0,
			"day_close_override_roles_preset": "Finance & Admin",
		})
		with self.assertRaises(_FRAPPE.ValidationError) as err:
			zero_doc.validate()
		self.assertEqual(err.exception.day_close_refusal["rule_id"], "FIN-DAYCLOSE-008")

	def test_hotel_linked_branch_with_unset_property_business_date_stays_hotel_managed(self):
		"""[P2-2] Hotel-linked branch with Property.business_date = None must NEVER fall back to standalone."""
		self.env.installed_doctypes.add("Property")
		self.env.meta_fields["Branch"].add("custom_property")
		self.env.branches["Kampala Grill"]["custom_property"] = "Tankhill Inn"
		self.env.branches["Kampala Grill"]["custom_current_business_date"] = "2026-12-12"
		self.env.properties["Tankhill Inn"] = _Row(
			name="Tankhill Inn",
			company="Maximus Dining Ltd",
			timezone="Africa/Kampala",
			business_date=None,
		)
		self.env.current_user = "manager@example.com"
		self.env.now_utc = datetime(2026, 12, 12, 20, 0, 0, tzinfo=timezone.utc)  # 23:00 EAT

		bd, managed, prop = self.guard.resolve_branch_business_date("Kampala Grill")
		self.assertTrue(managed)
		self.assertEqual(prop, "Tankhill Inn")
		self.assertEqual(bd, "2026-12-12")

		ctx = self.day_close.get_close_day_context("Kampala Grill")
		self.assertTrue(ctx["managed_by_hotel_audit"])
		self.assertEqual(ctx["linked_property"], "Tankhill Inn")
		self.assertTrue(ctx["hotel_audit_notice"])
		self.assertFalse(ctx["close_window"]["early_close_override_allowed"])

		with self.assertRaises(_FRAPPE.ValidationError) as close_err:
			self.day_close.close_branch_day("Kampala Grill", expected_business_date="2026-12-12")
		self.assertEqual(close_err.exception.day_close_refusal["rule_id"], "FIN-DAYCLOSE-008")
		self.assertEqual(len(self.env.branch_day_closes), 0)
		self.assertEqual(self.env.branches["Kampala Grill"]["custom_current_business_date"], "2026-12-12")

		# Even if a completed day close exists, recover_stuck_branch_business_date must also refuse
		self.env.branch_day_closes["BDC-2026-12-12-Kampala Grill"] = _Row(
			name="BDC-2026-12-12-Kampala Grill",
			branch="Kampala Grill",
			company="Maximus Dining Ltd",
			business_date="2026-12-12",
			status="Completed",
			run_trigger="Manual",
			closed_by="manager@example.com",
			closed_by_name="Alex Manager",
			closed_at_utc=datetime(2026, 12, 12, 19, 30, 0),
			closed_at_local="2026-12-12T22:30:00+03:00",
		)
		with self.assertRaises(_FRAPPE.ValidationError) as rec_err:
			self.day_close.recover_stuck_branch_business_date("Kampala Grill", expected_business_date="2026-12-12")
		self.assertEqual(rec_err.exception.day_close_refusal["rule_id"], "FIN-DAYCLOSE-008")
		self.assertEqual(self.env.branches["Kampala Grill"]["custom_current_business_date"], "2026-12-12")

	def test_missing_branch_business_date_meta_fails_closed_before_insert(self):
		"""[P3-2] close_branch_day and recover_stuck_branch_business_date must fail closed BEFORE
		inserting URY Branch Day Close when Branch.custom_current_business_date is missing from meta."""
		self.env.meta_fields["Branch"].discard("custom_current_business_date")
		self.env.current_user = "manager@example.com"
		self.env.now_utc = datetime(2026, 12, 12, 20, 0, 0, tzinfo=timezone.utc)  # 23:00 EAT eligible

		with self.assertRaises(_FRAPPE.ValidationError) as close_err:
			self.day_close.close_branch_day("Kampala Grill", expected_business_date="2026-12-12")
		self.assertEqual(close_err.exception.day_close_refusal["rule_id"], "FIN-DAYCLOSE-008")
		self.assertEqual(len(self.env.branch_day_closes), 0, "Must never insert Completed day close when date cannot advance")
		self.assertEqual(len(self.env.realtime_events), 0)

		# Seed a completed day close and verify recover_stuck_branch_business_date also refuses cleanly
		self.env.branch_day_closes["BDC-2026-12-12-Kampala Grill"] = _Row(
			name="BDC-2026-12-12-Kampala Grill",
			branch="Kampala Grill",
			company="Maximus Dining Ltd",
			business_date="2026-12-12",
			status="Completed",
			run_trigger="Manual",
			closed_by="manager@example.com",
			closed_by_name="Alex Manager",
			closed_at_utc=datetime(2026, 12, 12, 19, 30, 0),
			closed_at_local="2026-12-12T22:30:00+03:00",
		)
		with self.assertRaises(_FRAPPE.ValidationError) as rec_err:
			self.day_close.recover_stuck_branch_business_date("Kampala Grill", expected_business_date="2026-12-12")
		self.assertEqual(rec_err.exception.day_close_refusal["rule_id"], "FIN-DAYCLOSE-008")
		self.assertEqual(len(self.env.realtime_events), 0)


if __name__ == "__main__":
	unittest.main()
