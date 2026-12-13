"""SAP OB52 / Fiori operational branch day-close guardrails.

Enforces server-authoritative Compare-And-Swap (`expected_business_date`),
row-level `FOR UPDATE NOWAIT` serialization on `tabBranch`, DST-safe branch
local-clock cutoff & aware-UTC post-close cooldown, OB52 role-ceiling 4-factor
early-close override, hotel-linked business-date safety, and strictest-wins
policy composition with Company `Approval Limit` floors (working 100%
standalone when `Approval Limit` is not installed).

All refusal codes follow the canonical L1 contract (`FIN-DAYCLOSE-001..009`)
with zero vendor branding in user-facing copy.
"""

from __future__ import annotations

import math
import re
import sys
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import frappe
from frappe import _


def _frappe():
	return sys.modules.get("frappe", frappe)


def _utils():
	return sys.modules.get("frappe.utils") or getattr(_frappe(), "utils", None)


def _cint(value) -> int:
	utils = _utils()
	fn = getattr(utils, "cint", None) if utils is not None else None
	if callable(fn):
		return int(fn(value))
	if value in (None, ""):
		return 0
	try:
		return int(float(value))
	except (TypeError, ValueError):
		return 0


def _to_date(value) -> date:
	"""Strictly normalize date/datetime/ISO strings into a real `datetime.date`.

	Never trusts a stubbed `frappe.utils.getdate()` to return a `date` object.
	"""
	if isinstance(value, datetime):
		return value.date()
	if isinstance(value, date):
		return value
	if value is None:
		raise ValueError("Empty date value")
	text = str(value).strip()
	if not text:
		raise ValueError("Empty date value")
	if re.match(r"^\d{4}-\d{2}-\d{2}(?:$|[T\s])", text):
		return date.fromisoformat(text[:10])
	utils = _utils()
	getdate_fn = getattr(utils, "getdate", None) if utils is not None else None
	if callable(getdate_fn):
		parsed = getdate_fn(value)
		if isinstance(parsed, datetime):
			return parsed.date()
		if isinstance(parsed, date):
			return parsed
		return date.fromisoformat(str(parsed).strip()[:10])
	return date.fromisoformat(text[:10])


def _to_datetime(value) -> datetime:
	if isinstance(value, datetime):
		return value
	if isinstance(value, date):
		return datetime.combine(value, time.min)
	utils = _utils()
	get_dt = getattr(utils, "get_datetime", None) if utils is not None else None
	if callable(get_dt):
		parsed = get_dt(value)
		if isinstance(parsed, datetime):
			return parsed
		if isinstance(parsed, date):
			return datetime.combine(parsed, time.min)
		text = str(parsed).strip()
	else:
		text = str(value).strip()
	if text.endswith("Z"):
		text = text[:-1] + "+00:00"
	return datetime.fromisoformat(text)


EARLIEST_CLOSE_MIN = time(18, 0)
EARLIEST_CLOSE_MAX = time(23, 59)
DEFAULT_EARLIEST_CLOSE = time(22, 0)
DEFAULT_EARLIEST_CLOSE_STR = "22:00"

COOLDOWN_MIN_MINUTES = 30
COOLDOWN_MAX_MINUTES = 720
DEFAULT_COOLDOWN_MINUTES = 120

RECENTLY_CLOSED_WINDOW_MINUTES = 360

MIN_RATIONALE_LENGTH = 15
MAX_RATIONALE_LENGTH = 500
MIN_DISTINCT_ALNUM = 3

# OB52 F_BKPF_BUP role ceiling: operational cashier, captain, sales, and floor
# manager roles can NEVER override an early operational day close, even if
# database settings rows are tampered with directly.
EARLY_CLOSE_PERMITTED_ROLE_CEILING = frozenset({
	"MX_BC_FIN_DAYCLOSE_OVERRIDE_PROC",
	"Finance",
	"Finance Manager",
	"URY Finance",
	"Accounts Manager",
	"URY Admin",
	"URY Owner",
	"System Manager",
	"Administrator",
})

DEFAULT_OVERRIDE_ROLES_PRESET = "Finance & Admin"

EARLY_CLOSE_OVERRIDE_ROLE_PRESETS: dict[str, frozenset[str]] = {
	"Finance & Admin": frozenset({
		"MX_BC_FIN_DAYCLOSE_OVERRIDE_PROC",
		"Finance",
		"Finance Manager",
		"URY Finance",
		"Accounts Manager",
		"URY Admin",
		"URY Owner",
		"System Manager",
		"Administrator",
	}),
	"Admin only": frozenset({
		"MX_BC_FIN_DAYCLOSE_OVERRIDE_PROC",
		"URY Admin",
		"URY Owner",
		"System Manager",
		"Administrator",
	}),
	"System Manager only": frozenset({
		"System Manager",
		"Administrator",
	}),
}

EARLY_CLOSE_OVERRIDE_ROLE_OPTIONS: tuple[str, ...] = tuple(EARLY_CLOSE_OVERRIDE_ROLE_PRESETS.keys())

EARLY_CLOSE_REASON_CODES: tuple[tuple[str, str], ...] = (
	("SEASONAL_SHUTDOWN", "Seasonal / temporary closure"),
	("EMERGENCY_EARLY_CLOSE", "Emergency / force majeure early close"),
	("PROPERTY_TRANSFER_CUTOVER", "Ownership transfer / system cutover"),
	("AUDIT_CORRECTION_APPROVED", "Finance-approved audit alignment"),
	("OTHER", "Other (explain in rationale)"),
)
EARLY_CLOSE_REASON_LABELS: dict[str, str] = dict(EARLY_CLOSE_REASON_CODES)

_HHMM_RE = re.compile(r"^\s*(\d{1,2}):(\d{2})(?::(\d{2}))?\s*$")
_COMPLETED_STATUSES = ("Completed", "Completed with Warnings")


# --- DST-safe clock math -----------------------------------------------------


def _iso_utc(dt: datetime) -> str:
	utc = dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)
	return utc.replace(microsecond=0).strftime("%Y-%m-%dT%H:%M:%SZ")


def _iso_local(dt: datetime) -> str:
	return dt.replace(microsecond=0).isoformat()


def aware_branch_now(tz_name: str, now_utc: datetime | None = None) -> tuple[datetime, datetime]:
	"""Return (now_utc_aware, now_local_aware) using IANA ZoneInfo."""
	utc = now_utc or datetime.now(timezone.utc)
	utc = utc.replace(tzinfo=timezone.utc) if utc.tzinfo is None else utc.astimezone(timezone.utc)
	tz = ZoneInfo(tz_name)
	return utc, utc.astimezone(tz)


def resolve_local_cutoff_utc(target_date: date | str, cutoff_time: time, tz_name: str) -> tuple[datetime, datetime]:
	"""Convert (target_date, cutoff_time) in IANA tz_name to aware (utc, local) DST-safely.

	Fail-closed DST rules (never prematurely open the close window):
	1. Fall-back ambiguous hour (repeated local wall time): choose fold=1 (the LATER
	   post-transition instant).
	2. Spring-forward nonexistent hour (skipped local wall time): detect round-trip
	   wall-time shift and advance 1 minute at a time to the first valid local instant
	   after the transition gap.
	"""
	norm_date = _to_date(target_date)
	tz = ZoneInfo(tz_name)
	candidate_local = datetime.combine(norm_date, cutoff_time, tzinfo=tz).replace(fold=1)
	candidate_utc = candidate_local.astimezone(timezone.utc)
	roundtrip_local = candidate_utc.astimezone(tz)

	if roundtrip_local.date() != norm_date or roundtrip_local.time() != cutoff_time:
		probe_utc = datetime.combine(norm_date, cutoff_time, tzinfo=tz).replace(fold=0).astimezone(timezone.utc)
		candidate_utc = min(candidate_utc, probe_utc)
		roundtrip_local = candidate_utc.astimezone(tz)
		while (roundtrip_local.date(), roundtrip_local.time()) < (norm_date, cutoff_time):
			candidate_utc += timedelta(minutes=1)
			roundtrip_local = candidate_utc.astimezone(tz)

	return candidate_utc, roundtrip_local


def _valid_tz(raw) -> str | None:
	if not isinstance(raw, str):
		return None
	name = raw.strip()
	if not name:
		return None
	try:
		ZoneInfo(name)
		return name
	except (ZoneInfoNotFoundError, ValueError):
		return None


def _doctype_installed(doctype: str) -> bool:
	try:
		val = _frappe().db.exists("DocType", doctype)
		return isinstance(val, (bool, str)) and bool(val)
	except Exception:
		return False


def linked_hotel_property(branch: str) -> str | None:
	"""Return linked hotel Property name when Property DocType is installed and
	Branch.custom_property points to an existing Property."""
	if not branch or not _doctype_installed("Property"):
		return None
	frp = _frappe()
	try:
		branch_meta = frp.get_meta("Branch")
		if not branch_meta or not branch_meta.has_field("custom_property"):
			return None
		prop = frp.db.get_value("Branch", branch, "custom_property")
		if not isinstance(prop, str) or not prop.strip():
			return None
		prop_name = prop.strip()
		exists_val = frp.db.exists("Property", prop_name)
		if isinstance(exists_val, (bool, str)) and bool(exists_val):
			return prop_name
	except Exception:
		return None
	return None


def branch_tz_name(branch: str, tz_hint: str | None = None) -> str:
	"""Resolve valid IANA timezone for `branch`:
	1. Explicit `tz_hint` if valid.
	2. `URY Branch Operating Schedule.timezone` for `branch`.
	3. Linked hotel `Property.timezone` via `Branch.custom_property`.
	4. Site system timezone (`frappe.utils.get_system_timezone()`).
	5. Fallback `"UTC"`.
	"""
	if valid := _valid_tz(tz_hint):
		return valid

	frp = _frappe()
	if branch and _doctype_installed("URY Branch Operating Schedule"):
		try:
			sched_tz = frp.db.get_value("URY Branch Operating Schedule", {"branch": branch}, "timezone")
			if valid := _valid_tz(sched_tz):
				return valid
		except Exception:
			pass

	prop = linked_hotel_property(branch)
	if prop:
		try:
			prop_meta = frp.get_meta("Property")
			if prop_meta and prop_meta.has_field("timezone"):
				prop_tz = frp.db.get_value("Property", prop, "timezone")
				if valid := _valid_tz(prop_tz):
					return valid
		except Exception:
			pass

	try:
		if valid := _valid_tz(_utils().get_system_timezone()):
			return valid
	except Exception:
		pass
	return "UTC"


def _site_tz() -> ZoneInfo:
	try:
		if valid := _valid_tz(_utils().get_system_timezone()):
			return ZoneInfo(valid)
	except Exception:
		pass
	return ZoneInfo("UTC")


def _site_datetime_to_utc(value) -> datetime:
	dt = value if isinstance(value, datetime) else _to_datetime(value)
	if dt.tzinfo is not None:
		return dt.astimezone(timezone.utc)
	return dt.replace(tzinfo=_site_tz()).astimezone(timezone.utc)


def resolve_clock(
	branch: str,
	*,
	now_utc: datetime | None = None,
	tz_hint: str | None = None,
) -> tuple[str, datetime, datetime]:
	"""Resolve (tz_name, now_utc_aware, now_local_aware) for `branch`."""
	tz_name = branch_tz_name(branch, tz_hint=tz_hint)
	if now_utc is not None:
		u, loc = aware_branch_now(tz_name, now_utc)
		return tz_name, u, loc

	site_now = _utils().now_datetime()
	utc = _site_datetime_to_utc(site_now)
	u, loc = aware_branch_now(tz_name, utc)
	return tz_name, u, loc


# --- Refusal & lock helpers --------------------------------------------------


def _exc_class(name: str, fallback=None):
	frp = _frappe()
	cls = getattr(frp, name, None)
	if isinstance(cls, type) and issubclass(cls, BaseException):
		return cls
	return fallback or frp.ValidationError


def throw_refusal(
	rule_id: str,
	reason_code: str,
	message: str,
	*,
	exc=None,
	stage: str = "controller_validate",
	recoverable: bool = True,
	retryable: bool = False,
	field: str | None = None,
	expected: dict | None = None,
	last_closed_day: dict | None = None,
	close_window: dict | None = None,
	title: str | None = None,
) -> None:
	"""Raise a Frappe exception prefixed with `rule_id:` and carrying a structured
	ADR-0058-aligned refusal payload on `frappe.response`, `frappe.flags`, and the
	raised exception. On `stage == 'permission_doctype'` (FIN-DAYCLOSE-004), omit
	`field`, `expected`, `next`, `last_closed_day`, and `close_window` (zero leakage)."""
	full_message = message if message.startswith(f"{rule_id}:") else f"{rule_id}: {message}"
	payload: dict = {
		"rule_id": rule_id,
		"reason_code": reason_code,
		"stage": stage,
		"recoverable": bool(recoverable),
		"retryable": bool(retryable),
		"message": full_message,
	}
	if stage != "permission_doctype":
		if field is not None:
			payload["field"] = field
		if expected is not None:
			payload["expected"] = expected
		if last_closed_day is not None:
			payload["last_closed_day"] = last_closed_day
		if close_window is not None:
			payload["close_window"] = close_window

	frp = _frappe()
	if hasattr(frp, "response") and isinstance(frp.response, dict):
		frp.response["day_close_refusal"] = payload
	if hasattr(frp, "flags"):
		frp.flags.day_close_refusal = payload

	exc_cls = exc or frp.ValidationError
	try:
		frp.throw(full_message, exc=exc_cls, title=title)
	except Exception as caught:
		caught.day_close_refusal = payload
		raise


def _is_lock_contention(exc: BaseException) -> bool:
	frp = _frappe()
	lock_types = tuple(
		cls for name in ("QueryTimeoutError", "QueryDeadlockError", "DocumentLockedError")
		if isinstance((cls := getattr(frp, name, None)), type) and issubclass(cls, BaseException)
	)
	if lock_types and isinstance(exc, lock_types):
		return True
	for candidate in (exc, getattr(exc, "__cause__", None), getattr(exc, "__context__", None)):
		if candidate is None:
			continue
		args = getattr(candidate, "args", ())
		if args and args[0] in (1205, 3572, 1213):
			return True
		text = str(candidate).lower()
		if "lock wait timeout" in text or "nowait" in text or "could not be locked" in text:
			return True
	return False


def lock_branch_row(branch: str) -> dict:
	"""Acquire a non-blocking row lock (`FOR UPDATE NOWAIT`) on `tabBranch`.

	Maps MariaDB lock contention (errno 3572 / 1205 / QueryTimeoutError /
	QueryDeadlockError) cleanly to FIN-DAYCLOSE-007 (FIN-DAYCLOSE-LOCK-BUSY,
	DocumentLockedError).
	"""
	frp = _frappe()
	select_fields = ["name", "company"]
	try:
		meta = frp.get_meta("Branch")
		if meta and meta.has_field("custom_current_business_date"):
			select_fields.append("custom_current_business_date")
		if meta and meta.has_field("custom_property"):
			select_fields.append("custom_property")
	except Exception:
		pass

	cols = ", ".join(f"`{f}`" for f in select_fields)
	try:
		rows = frp.db.sql(
			f"SELECT {cols} FROM `tabBranch` WHERE name = %s FOR UPDATE NOWAIT",
			(branch,),
			as_dict=True,
		)
	except Exception as exc:
		if _is_lock_contention(exc):
			throw_refusal(
				"FIN-DAYCLOSE-007",
				"FIN-DAYCLOSE-LOCK-BUSY",
				_("Another day-close operation is already in progress for this branch. Wait a moment and reload."),
				exc=_exc_class("DocumentLockedError"),
				stage="optimistic_lock_conflict",
				recoverable=True,
				retryable=True,
				field="branch",
				expected={"retry_after_ms": 3000},
				title=_("Day close busy"),
			)
		raise

	if rows and isinstance(rows[0], dict):
		return dict(rows[0])

	row = frp.db.get_value("Branch", branch, select_fields, as_dict=True, for_update=True)
	return dict(row) if isinstance(row, dict) else {"name": branch, "company": None, "custom_current_business_date": None}


# --- Settings validation & policy composition --------------------------------


def _parse_hhmm(value) -> time | None:
	if isinstance(value, time):
		return time(value.hour, value.minute)
	if isinstance(value, timedelta):
		secs = int(value.total_seconds())
		if 0 <= secs < 86400:
			return time(secs // 3600, (secs % 3600) // 60)
		return None
	if value is None or isinstance(value, bool):
		return None
	m = _HHMM_RE.match(str(value))
	if not m:
		return None
	h, mnt = int(m.group(1)), int(m.group(2))
	if not (0 <= h < 24 and 0 <= mnt < 60):
		return None
	return time(h, mnt)


def validate_earliest_close_time(value) -> str:
	"""Validate day_close_earliest_time strictly within 18:00..23:59 (FIN-DAYCLOSE-008)."""
	parsed = _parse_hhmm(value)
	if parsed is None or parsed < EARLIEST_CLOSE_MIN or parsed > EARLIEST_CLOSE_MAX:
		throw_refusal(
			"FIN-DAYCLOSE-008",
			"FIN-DAYCLOSE-POLICY-BOUNDS",
			_("Earliest manual close time must be between 18:00 and 23:59 (HH:MM)."),
			stage="controller_validate",
			recoverable=True,
			retryable=False,
			field="changes",
			expected={
				"earliest_time_range": "18:00..23:59",
				"cooldown_minutes_range": [COOLDOWN_MIN_MINUTES, COOLDOWN_MAX_MINUTES],
			},
		)
	return f"{parsed.hour:02d}:{parsed.minute:02d}"


def validate_cooldown_minutes(value) -> int:
	"""Validate day_close_cooldown_minutes strictly as whole int in 30..720 (FIN-DAYCLOSE-008)."""
	if value in (None, "") or isinstance(value, bool):
		num = None
	else:
		try:
			fval = float(value)
			num = int(fval) if math.isfinite(fval) and fval.is_integer() else None
		except (TypeError, ValueError):
			num = None
	if num is None or not (COOLDOWN_MIN_MINUTES <= num <= COOLDOWN_MAX_MINUTES):
		throw_refusal(
			"FIN-DAYCLOSE-008",
			"FIN-DAYCLOSE-POLICY-BOUNDS",
			_("Post-close cooldown must be a whole number of minutes between {0} and {1}.").format(
				COOLDOWN_MIN_MINUTES, COOLDOWN_MAX_MINUTES
			),
			stage="controller_validate",
			recoverable=True,
			retryable=False,
			field="changes",
			expected={
				"earliest_time_range": "18:00..23:59",
				"cooldown_minutes_range": [COOLDOWN_MIN_MINUTES, COOLDOWN_MAX_MINUTES],
			},
		)
	return num


def validate_override_roles_preset(value) -> str:
	"""Validate day_close_override_roles_preset against the closed OB52 preset list (FIN-DAYCLOSE-008)."""
	text = str(value or "").strip()
	if text not in EARLY_CLOSE_OVERRIDE_ROLE_PRESETS:
		throw_refusal(
			"FIN-DAYCLOSE-008",
			"FIN-DAYCLOSE-POLICY-BOUNDS",
			_("Early-close override roles must be one of: {0}. Operational floor and sales roles cannot override an early close.").format(
				", ".join(EARLY_CLOSE_OVERRIDE_ROLE_OPTIONS)
			),
			stage="controller_validate",
			recoverable=True,
			retryable=False,
			field="changes",
			expected={"allowed_override_role_presets": list(EARLY_CLOSE_OVERRIDE_ROLE_OPTIONS)},
		)
	return text


def _read_report_settings(branch: str) -> dict:
	if not branch or not _doctype_installed("URY Report Settings"):
		return {}
	frp = _frappe()
	try:
		meta = frp.get_meta("URY Report Settings")
		fields = [
			f for f in (
				"day_close_earliest_time",
				"day_close_cooldown_minutes",
				"day_close_override_roles_preset",
				"extended_hours",
				"hours",
			)
			if not meta or meta.has_field(f)
		]
		if not fields:
			return {}
		row = frp.db.get_value("URY Report Settings", {"branch": branch}, fields, as_dict=True)
		return dict(row) if isinstance(row, dict) else {}
	except Exception:
		return {}


def _company_floor(branch: str, company: str | None = None) -> dict | None:
	"""Read Company-level Approval Limit day-close floor when installed (standalone-clean)."""
	if not _doctype_installed("Approval Limit"):
		return None
	frp = _frappe()
	try:
		comp = company
		if not comp and branch:
			raw_comp = frp.db.get_value("Branch", branch, "company")
			comp = raw_comp if isinstance(raw_comp, str) and raw_comp.strip() else None
		if not comp:
			return None
		al_meta = frp.get_meta("Approval Limit")
		if not al_meta:
			return None
		want_fields = [
			f for f in ("day_close_earliest_time", "day_close_cooldown_minutes")
			if al_meta.has_field(f)
		]
		if not want_fields:
			return None
		rows = frp.get_all("Approval Limit", filters={"company": comp}, fields=want_fields)
		if not rows:
			single = frp.db.get_value("Approval Limit", {"company": comp}, want_fields, as_dict=True)
			rows = [single] if isinstance(single, dict) else []
		if not rows:
			return None
	except Exception:
		return None

	strictest_earliest: time | None = None
	strictest_cooldown: int | None = None
	for row in rows:
		if not isinstance(row, dict):
			continue
		parsed = _parse_hhmm(row.get("day_close_earliest_time"))
		if parsed is not None and EARLIEST_CLOSE_MIN <= parsed <= EARLIEST_CLOSE_MAX:
			if strictest_earliest is None or parsed > strictest_earliest:
				strictest_earliest = parsed
		raw_cool = row.get("day_close_cooldown_minutes")
		if raw_cool not in (None, "") and not isinstance(raw_cool, bool):
			try:
				fval = float(raw_cool)
				if math.isfinite(fval) and fval.is_integer():
					val = int(fval)
					if COOLDOWN_MIN_MINUTES <= val <= COOLDOWN_MAX_MINUTES:
						if strictest_cooldown is None or val > strictest_cooldown:
							strictest_cooldown = val
			except (TypeError, ValueError):
				pass

	if strictest_earliest is None and strictest_cooldown is None:
		return None
	return {
		"company": comp,
		"earliest_time": strictest_earliest,
		"cooldown_minutes": strictest_cooldown,
	}


def allowed_override_roles(branch: str) -> frozenset[str]:
	"""Effective OB52 early-close override roles, always bounded by EARLY_CLOSE_PERMITTED_ROLE_CEILING."""
	rs = _read_report_settings(branch)
	raw = rs.get("day_close_override_roles_preset")
	if raw is None or str(raw).strip() == "":
		return EARLY_CLOSE_OVERRIDE_ROLE_PRESETS[DEFAULT_OVERRIDE_ROLES_PRESET] & EARLY_CLOSE_PERMITTED_ROLE_CEILING
	text = str(raw).strip()
	if text in EARLY_CLOSE_OVERRIDE_ROLE_PRESETS:
		return EARLY_CLOSE_OVERRIDE_ROLE_PRESETS[text] & EARLY_CLOSE_PERMITTED_ROLE_CEILING
	# Tampered/unrecognized DB value: intersect with hard OB52 ceiling so cashiers,
	# captains, sales users, and floor managers can NEVER gain override rights.
	tokens = {part.strip() for part in text.replace(",", "\n").splitlines() if part.strip()}
	return (tokens & EARLY_CLOSE_PERMITTED_ROLE_CEILING) | frozenset({"System Manager", "Administrator"})


def user_can_override_early_close(branch: str, user: str | None = None) -> bool:
	frp = _frappe()
	actor = user or frp.session.user
	roles = set(frp.get_roles(actor))
	if actor == "Administrator":
		roles.add("Administrator")
	return bool(roles & allowed_override_roles(branch))


def effective_policy(branch: str, company: str | None = None) -> dict:
	"""Compute the effective branch day-close policy (strictest-wins between
	URY Report Settings and Company Approval Limit floor)."""
	rs = _read_report_settings(branch)

	parsed_branch_earliest = _parse_hhmm(rs.get("day_close_earliest_time"))
	branch_earliest_explicit = (
		parsed_branch_earliest is not None
		and EARLIEST_CLOSE_MIN <= parsed_branch_earliest <= EARLIEST_CLOSE_MAX
	)
	branch_earliest = parsed_branch_earliest if branch_earliest_explicit else DEFAULT_EARLIEST_CLOSE

	raw_cool = rs.get("day_close_cooldown_minutes")
	branch_cool_explicit = False
	branch_cool = DEFAULT_COOLDOWN_MINUTES
	if raw_cool not in (None, "") and not isinstance(raw_cool, bool):
		try:
			fval = float(raw_cool)
			if math.isfinite(fval) and fval.is_integer() and COOLDOWN_MIN_MINUTES <= int(fval) <= COOLDOWN_MAX_MINUTES:
				branch_cool = int(fval)
				branch_cool_explicit = True
		except (TypeError, ValueError):
			pass

	floor = _company_floor(branch, company=company)
	floor_earliest = floor["earliest_time"] if floor else None
	floor_cool = floor["cooldown_minutes"] if floor else None

	eff_earliest = max(branch_earliest, floor_earliest) if floor_earliest is not None else branch_earliest
	eff_cool = max(branch_cool, floor_cool) if floor_cool is not None else branch_cool

	floor_tightened_earliest = floor_earliest is not None and floor_earliest > branch_earliest
	floor_tightened_cool = floor_cool is not None and floor_cool > branch_cool
	floor_matches_earliest = floor_earliest is not None and not branch_earliest_explicit
	floor_matches_cool = floor_cool is not None and not branch_cool_explicit

	if floor and (floor_tightened_earliest or floor_tightened_cool or floor_matches_earliest or floor_matches_cool):
		policy_source = "company_floor"
	elif branch_earliest_explicit or branch_cool_explicit:
		policy_source = "branch_setting"
	else:
		policy_source = "default"

	notice = None
	if floor is not None:
		if floor_earliest is not None and floor_cool is not None:
			notice = _(
				"Company finance policy enforces an earliest close time of {0} and a post-close cooldown of {1} minutes."
			).format(f"{floor_earliest.hour:02d}:{floor_earliest.minute:02d}", floor_cool)
		elif floor_earliest is not None:
			notice = _(
				"Company finance policy enforces an earliest close time of {0}."
			).format(f"{floor_earliest.hour:02d}:{floor_earliest.minute:02d}")
		elif floor_cool is not None:
			notice = _(
				"Company finance policy enforces a post-close cooldown of {0} minutes."
			).format(floor_cool)

	return {
		"earliest_time_obj": eff_earliest,
		"earliest_manual_close_time": f"{eff_earliest.hour:02d}:{eff_earliest.minute:02d}",
		"cooldown_minutes": eff_cool,
		"policy_source": policy_source,
		"effective_floor_notice": notice,
		"allowed_override_roles": allowed_override_roles(branch),
	}


# --- Business date resolution (hotel-linked vs standalone) -------------------


def _safe_date_str(value) -> str | None:
	if value in (None, ""):
		return None
	if isinstance(value, datetime):
		return value.date().isoformat()
	if isinstance(value, date):
		return value.isoformat()
	text = str(value).strip()
	if not re.match(r"^\d{4}-\d{2}-\d{2}", text):
		return None
	try:
		return _to_date(text[:10]).isoformat()
	except Exception:
		return None


def resolve_branch_business_date(
	branch: str,
	*,
	local_now: datetime | None = None,
	tz_name: str | None = None,
	locked_row: dict | None = None,
) -> tuple[str, bool, str | None]:
	"""Return `(business_date_iso, managed_by_hotel_audit, linked_property)`.

	- If `Branch.custom_property` links to an installed hotel `Property`, ALWAYS
	  mark `managed_by_hotel_audit=True` (using `Property.business_date` when set,
	  otherwise falling back to branch local date) so standalone day close or
	  recovery can NEVER fork from the hotel property's business date.
	- Otherwise use standalone `Branch.custom_current_business_date` (or initialize
	  from branch TZ local clock / extended-hours `_business_day_bounds` if unset).
	"""
	frp = _frappe()
	prop = linked_hotel_property(branch)
	if prop:
		prop_bd = None
		try:
			prop_meta = frp.get_meta("Property")
			if prop_meta and prop_meta.has_field("business_date"):
				prop_bd = _safe_date_str(frp.db.get_value("Property", prop, "business_date"))
		except Exception:
			prop_bd = None
		if prop_bd:
			return prop_bd, True, prop
		if local_now is None:
			_, _, local_now = resolve_clock(branch, tz_hint=tz_name)
		return local_now.date().isoformat(), True, prop

	if locked_row and (bd := _safe_date_str(locked_row.get("custom_current_business_date"))):
		return bd, False, None

	try:
		branch_meta = frp.get_meta("Branch")
		if branch_meta and branch_meta.has_field("custom_current_business_date"):
			stored = _safe_date_str(frp.db.get_value("Branch", branch, "custom_current_business_date"))
			if stored:
				return stored, False, None
	except Exception:
		pass

	if local_now is None:
		_, _, local_now = resolve_clock(branch, tz_hint=tz_name)

	rs = _read_report_settings(branch)
	if _cint(rs.get("extended_hours")) == 1 and _cint(rs.get("hours")) > 0:
		try:
			from ury.ury.api.ury_dashboard import _business_day_bounds

			start, _end = _business_day_bounds(branch, now=local_now.replace(tzinfo=None))
			if isinstance(start, datetime):
				return start.date().isoformat(), False, None
		except Exception:
			cutoff_hour = _cint(rs.get("hours"))
			if local_now.hour < cutoff_hour:
				return (local_now.date() - timedelta(days=1)).isoformat(), False, None

	return local_now.date().isoformat(), False, None


# --- Telemetry: last_closed_day & close_window -------------------------------


def _parse_stored_closed_utc(row: dict) -> datetime | None:
	raw_utc = row.get("closed_at_utc")
	if raw_utc:
		dt = raw_utc if isinstance(raw_utc, datetime) else _to_datetime(raw_utc)
		if dt is not None:
			return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)
	creation = row.get("creation")
	if creation:
		return _site_datetime_to_utc(creation)
	return None


def _closed_by_display(run_trigger: str | None, closed_by: str | None) -> str:
	if run_trigger == "Scheduled":
		return "Automatic Day Close"
	if not closed_by:
		return ""
	try:
		full_name = _frappe().db.get_value("User", closed_by, "full_name")
		return str(full_name or closed_by)
	except Exception:
		return str(closed_by)


def last_closed_day_info(
	branch: str,
	*,
	business_date: str | None = None,
	now_utc: datetime | None = None,
	tz_name: str | None = None,
) -> dict | None:
	"""Return structured `last_closed_day` telemetry for the most recent completed
	`URY Branch Day Close` (or a specific closed `business_date`)."""
	if not branch or not _doctype_installed("URY Branch Day Close"):
		return None
	tz_name = tz_name or branch_tz_name(branch)
	if now_utc is None:
		_, now_utc, _ = resolve_clock(branch, tz_hint=tz_name)

	filters: dict = {"branch": branch, "status": ["in", list(_COMPLETED_STATUSES)]}
	if business_date:
		filters["business_date"] = _to_date(business_date).isoformat()

	frp = _frappe()
	fields = [
		"name",
		"business_date",
		"status",
		"run_trigger",
		"closed_by",
		"closed_by_name",
		"closed_at_utc",
		"closed_at_local",
		"open_tills_count",
		"early_close_override",
		"early_close_reason_code",
		"creation",
	]
	try:
		rows = frp.get_all(
			"URY Branch Day Close",
			filters=filters,
			fields=fields,
			order_by="business_date desc, creation desc",
			limit=1,
		)
	except Exception:
		return None
	if not rows or not isinstance(rows[0], dict):
		return None
	row = rows[0]
	closed_utc = _parse_stored_closed_utc(row)
	tz = ZoneInfo(tz_name)
	closed_local = row.get("closed_at_local") or (_iso_local(closed_utc.astimezone(tz)) if closed_utc else None)
	elapsed_minutes = (
		max(0, int((now_utc - closed_utc).total_seconds() // 60))
		if closed_utc is not None
		else 0
	)
	return {
		"day_close": row.get("name"),
		"business_date": str(row.get("business_date")),
		"status": row.get("status"),
		"run_trigger": row.get("run_trigger") or "Manual",
		"closed_by": row.get("closed_by"),
		"closed_by_name": row.get("closed_by_name") or _closed_by_display(row.get("run_trigger"), row.get("closed_by")),
		"closed_at_utc": _iso_utc(closed_utc) if closed_utc else None,
		"closed_at_local": closed_local,
		"elapsed_minutes": elapsed_minutes,
		"open_tills_count": _cint(row.get("open_tills_count")),
		"early_close_override": bool(_cint(row.get("early_close_override"))),
		"early_close_reason_code": row.get("early_close_reason_code") or None,
	}


def build_close_context(
	branch: str,
	*,
	user: str | None = None,
	now_utc: datetime | None = None,
	business_date: str | None = None,
	tz_name: str | None = None,
	company: str | None = None,
	locked_row: dict | None = None,
) -> dict:
	"""Single authoritative close-context helper shared by `get_close_day_context`,
	`get_close_day_checklist`, and `close_branch_day`."""
	frp = _frappe()
	if company is None and branch:
		raw_comp = frp.db.get_value("Branch", branch, "company")
		company = raw_comp if isinstance(raw_comp, str) and raw_comp.strip() else None

	tz_name, utc_now, local_now = resolve_clock(branch, now_utc=now_utc, tz_hint=tz_name)
	resolved_bd, managed_by_hotel, linked_prop = resolve_branch_business_date(
		branch, local_now=local_now, tz_name=tz_name, locked_row=locked_row
	)
	bd_date = _to_date(business_date) if business_date else _to_date(resolved_bd)
	bd_str = bd_date.isoformat()
	branch_date = local_now.date()

	policy = effective_policy(branch, company=company)
	cutoff_time: time = policy["earliest_time_obj"]
	cooldown_min: int = policy["cooldown_minutes"]

	last_closed = last_closed_day_info(branch, now_utc=utc_now, tz_name=tz_name)
	completed_for_bd = last_closed_day_info(branch, business_date=bd_str, now_utc=utc_now, tz_name=tz_name)
	stuck_info = (
		{
			"day_close": completed_for_bd["day_close"],
			"status": completed_for_bd["status"],
			"business_date": completed_for_bd["business_date"],
			"run_trigger": completed_for_bd["run_trigger"],
		}
		if completed_for_bd
		else None
	)

	cutoff_utc, cutoff_local = resolve_local_cutoff_utc(bd_date, cutoff_time, tz_name)
	tz = ZoneInfo(tz_name)
	cooldown_until_utc: datetime | None = None
	cooldown_until_local: datetime | None = None
	if last_closed and last_closed.get("closed_at_utc"):
		last_utc = datetime.fromisoformat(last_closed["closed_at_utc"].replace("Z", "+00:00"))
		cooldown_until_utc = last_utc + timedelta(minutes=cooldown_min)
		cooldown_until_local = cooldown_until_utc.astimezone(tz)

	can_override_role = user_can_override_early_close(branch, user=user)

	if stuck_info:
		state = "stuck_date"
		eligible_utc = utc_now
		eligible_local = local_now
		seconds_until = 0
		override_allowed = False
	elif bd_date > branch_date:
		state = "future_blocked"
		eligible_utc = cutoff_utc
		eligible_local = cutoff_local
		seconds_until = max(0, int((eligible_utc - utc_now).total_seconds()))
		override_allowed = False
	elif bd_date < branch_date:
		state = "catching_up"
		eligible_utc = utc_now
		eligible_local = local_now
		seconds_until = 0
		override_allowed = False
	else:
		if cooldown_until_utc is not None and cooldown_until_utc > cutoff_utc:
			eligible_utc = cooldown_until_utc
			eligible_local = cooldown_until_local
		else:
			eligible_utc = cutoff_utc
			eligible_local = cutoff_local

		if utc_now >= eligible_utc:
			state = "eligible"
			seconds_until = 0
			override_allowed = False
		elif can_override_role:
			state = "early_override_eligible"
			seconds_until = max(0, int((eligible_utc - utc_now).total_seconds()))
			override_allowed = True
		else:
			state = "early_blocked"
			seconds_until = max(0, int((eligible_utc - utc_now).total_seconds()))
			override_allowed = False

	recently_closed = bool(
		last_closed is not None
		and last_closed.get("elapsed_minutes", RECENTLY_CLOSED_WINDOW_MINUTES + 1) <= RECENTLY_CLOSED_WINDOW_MINUTES
	)

	hotel_notice = (
		_(
			"This branch shares its business date with the linked hotel property ({0}). "
			"Run the hotel End of Day audit to close and advance the business date."
		).format(linked_prop)
		if managed_by_hotel and linked_prop
		else None
	)

	return {
		"branch": branch,
		"company": company,
		"branch_timezone": tz_name,
		"branch_date": str(branch_date),
		"branch_now": _iso_local(local_now),
		"branch_now_utc": _iso_utc(utc_now),
		"business_date": bd_str,
		"managed_by_hotel_audit": managed_by_hotel,
		"linked_property": linked_prop,
		"hotel_audit_notice": hotel_notice,
		"last_closed_day": last_closed,
		"stuck_date": stuck_info,
		"effective_floor_notice": policy["effective_floor_notice"],
		"close_window": {
			"state": state,
			"expected_business_date": bd_str,
			"earliest_manual_close_time": policy["earliest_manual_close_time"],
			"earliest_manual_close_at_local": _iso_local(cutoff_local),
			"earliest_manual_close_at_utc": _iso_utc(cutoff_utc),
			"cooldown_minutes": cooldown_min,
			"cooldown_until_local": _iso_local(cooldown_until_local) if cooldown_until_local else None,
			"cooldown_until_utc": _iso_utc(cooldown_until_utc) if cooldown_until_utc else None,
			"eligible_at_local": _iso_local(eligible_local),
			"eligible_at_utc": _iso_utc(eligible_utc),
			"seconds_until_eligible": seconds_until,
			"policy_source": policy["policy_source"],
			"recently_closed": recently_closed,
			"recently_closed_window_minutes": RECENTLY_CLOSED_WINDOW_MINUTES,
			"auto_audit_enabled": False,
			"auto_audit_next_run_local": None,
			"early_close_override_allowed": override_allowed and not managed_by_hotel,
			"early_close_reason_codes": [
				{"code": code, "label": label} for code, label in EARLY_CLOSE_REASON_CODES
			],
		},
	}


# --- Server-side enforcement -------------------------------------------------


def _normalize_date_arg(value, *, field: str = "expected_business_date") -> str:
	text = str(value or "").strip()
	if not text or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
		throw_refusal(
			"FIN-DAYCLOSE-001",
			"FIN-DAYCLOSE-DATE-REQUIRED",
			_("expected_business_date is required (YYYY-MM-DD). Reload Day Close and try again."),
			stage="mandatory",
			recoverable=True,
			retryable=False,
			field=field,
			expected={"format": "YYYY-MM-DD"},
		)
	try:
		parsed = _to_date(text).isoformat()
		if parsed != text:
			raise ValueError("non-canonical")
		return parsed
	except Exception:
		throw_refusal(
			"FIN-DAYCLOSE-001",
			"FIN-DAYCLOSE-DATE-REQUIRED",
			_("expected_business_date must be a valid YYYY-MM-DD date."),
			stage="mandatory",
			recoverable=True,
			retryable=False,
			field=field,
			expected={"format": "YYYY-MM-DD"},
		)


def _throw_date_conflict(branch: str, expected: str, current: str, *, now_utc: datetime, tz_name: str) -> None:
	closed_for_expected = last_closed_day_info(branch, business_date=expected, now_utc=now_utc, tz_name=tz_name)
	latest_closed = closed_for_expected or last_closed_day_info(branch, now_utc=now_utc, tz_name=tz_name)
	expected_payload: dict = {"current_business_date": current}
	if closed_for_expected:
		expected_payload.update({
			"closed_day_close": closed_for_expected["day_close"],
			"closed_trigger": closed_for_expected["run_trigger"],
			"closed_at_local": closed_for_expected["closed_at_local"],
		})
		trigger_phrase = (
			"automatically"
			if closed_for_expected["run_trigger"] == "Scheduled"
			else f"manually by {closed_for_expected['closed_by_name']}"
		)
		msg = _(
			"Business date {0} was already closed {1} at {2} ({3}). "
			"The current open business date is {4}. Nothing was changed."
		).format(
			expected,
			trigger_phrase,
			closed_for_expected["closed_at_local"] or "",
			closed_for_expected["day_close"],
			current,
		)
	else:
		msg = _(
			"Cannot close business date {0}; the current open business date is {1}. Nothing was changed."
		).format(expected, current)

	throw_refusal(
		"FIN-DAYCLOSE-002",
		"FIN-DAYCLOSE-DATE-CONFLICT",
		msg,
		exc=_exc_class("TimestampMismatchError"),
		stage="optimistic_lock_conflict",
		recoverable=True,
		retryable=False,
		field="expected_business_date",
		expected=expected_payload,
		last_closed_day=latest_closed,
		title=_("Business date changed"),
	)


def _validate_override_rationale(reason_code: str | None, rationale: str | None) -> tuple[str, str]:
	code = str(reason_code or "").strip()
	if code not in EARLY_CLOSE_REASON_LABELS:
		throw_refusal(
			"FIN-DAYCLOSE-005",
			"FIN-DAYCLOSE-REASON-REQUIRED",
			_("Select a valid early-close reason code ({0}) and provide a rationale of at least {1} characters.").format(
				", ".join(EARLY_CLOSE_REASON_LABELS), MIN_RATIONALE_LENGTH
			),
			stage="mandatory",
			recoverable=True,
			retryable=False,
			field="early_close_rationale",
			expected={"min_length": MIN_RATIONALE_LENGTH, "allowed_reason_codes": list(EARLY_CLOSE_REASON_LABELS)},
		)
	text = str(rationale or "").strip()
	distinct_alnum = {ch.lower() for ch in text if ch.isalnum()}
	if not (MIN_RATIONALE_LENGTH <= len(text) <= MAX_RATIONALE_LENGTH) or len(distinct_alnum) < MIN_DISTINCT_ALNUM:
		throw_refusal(
			"FIN-DAYCLOSE-005",
			"FIN-DAYCLOSE-REASON-REQUIRED",
			_("Early-close rationale must be {0} to {1} characters and explain the operational justification.").format(
				MIN_RATIONALE_LENGTH, MAX_RATIONALE_LENGTH
			),
			stage="mandatory",
			recoverable=True,
			retryable=False,
			field="early_close_rationale",
			expected={"min_length": MIN_RATIONALE_LENGTH, "allowed_reason_codes": list(EARLY_CLOSE_REASON_LABELS)},
		)
	return code, text


def enforce_branch_day_close(
	branch: str,
	*,
	expected_business_date=None,
	early_close_override=0,
	early_close_reason_code: str | None = None,
	early_close_rationale: str | None = None,
	confirm_business_date: str | None = None,
	user: str | None = None,
	now_utc: datetime | None = None,
	company: str | None = None,
) -> dict:
	"""Acquire `FOR UPDATE NOWAIT` on `tabBranch` and enforce CAS, hotel-link safety,
	branch-TZ future hard block, earliest cutoff + UTC cooldown, and OB52 4-factor
	early-close override."""
	expected_norm = _normalize_date_arg(expected_business_date, field="expected_business_date")

	# 1. Row-level FOR UPDATE NOWAIT serialization on tabBranch
	locked_row = lock_branch_row(branch)
	comp = company or (locked_row.get("company") if isinstance(locked_row.get("company"), str) else None)
	tz_name, utc_now, local_now = resolve_clock(branch, now_utc=now_utc)

	# 2. Resolve authoritative business date & hotel-linked guard
	current, managed_by_hotel, linked_prop = resolve_branch_business_date(
		branch, local_now=local_now, tz_name=tz_name, locked_row=locked_row
	)
	if managed_by_hotel:
		throw_refusal(
			"FIN-DAYCLOSE-008",
			"FIN-DAYCLOSE-POLICY-BOUNDS",
			_(
				"Business date for branch {0} is managed by the linked hotel property ({1}). "
				"Run the hotel End of Day audit to close and advance the business date."
			).format(branch, linked_prop),
			stage="controller_validate",
			recoverable=False,
			retryable=False,
			field="branch",
			expected={"managed_by_hotel_audit": True, "linked_property": linked_prop},
			title=_("Managed by hotel audit"),
		)

	# 3. Optimistic Concurrency CAS check
	if expected_norm != current:
		_throw_date_conflict(branch, expected_norm, current, now_utc=utc_now, tz_name=tz_name)

	# 4. Future business-date hard block (NEVER overridable by any role or flag)
	branch_date = local_now.date()
	bd_date = _to_date(current)
	if bd_date > branch_date:
		throw_refusal(
			"FIN-DAYCLOSE-006",
			"FIN-DAYCLOSE-FUTURE-DATE-BLOCKED",
			_(
				"Business date {0} is already ahead of today ({1}) on the branch clock. "
				"It cannot be closed until that day has started."
			).format(current, branch_date),
			stage="controller_validate",
			recoverable=False,
			retryable=False,
			field="expected_business_date",
			expected={"branch_date": str(branch_date)},
			title=_("Future business date"),
		)

	frp = _frappe()
	actor = user or frp.session.user
	context = build_close_context(
		branch,
		user=actor,
		now_utc=utc_now,
		business_date=current,
		tz_name=tz_name,
		company=comp,
		locked_row=locked_row,
	)
	cw = context["close_window"]

	# 5. Stuck-date guard (never double-close an already-completed day)
	if cw["state"] == "stuck_date":
		_throw_date_conflict(branch, current, current, now_utc=utc_now, tz_name=tz_name)

	override_meta = None
	if cw["state"] not in ("catching_up", "eligible"):
		# Inside early window (early_blocked / early_override_eligible)
		if _cint(early_close_override) != 1:
			throw_refusal(
				"FIN-DAYCLOSE-003",
				"FIN-DAYCLOSE-EARLY-BLOCKED",
				_("Too early to close business date {0}. Normal close window opens at {1}.").format(
					current, cw["eligible_at_local"]
				),
				stage="controller_validate",
				recoverable=False,
				retryable=False,
				field="expected_business_date",
				expected={
					"eligible_at_local": cw["eligible_at_local"],
					"cooldown_until_local": cw["cooldown_until_local"],
					"auto_audit_next_run_local": cw["auto_audit_next_run_local"],
				},
				last_closed_day=context["last_closed_day"],
				close_window=cw,
				title=_("Early close blocked"),
			)

		# OB52 role authorization check (zero policy leakage on FIN-DAYCLOSE-004)
		if not user_can_override_early_close(branch, user=actor):
			throw_refusal(
				"FIN-DAYCLOSE-004",
				"FIN-DAYCLOSE-OVERRIDE-DENIED",
				_("Your role is not authorized to override an early business-date close."),
				exc=frp.PermissionError,
				stage="permission_doctype",
				recoverable=False,
				retryable=False,
				title=_("Early close override denied"),
			)

		# Structured reason code + substantive rationale (>=15..500 chars, >=3 distinct alnum)
		reason_code, rationale = _validate_override_rationale(early_close_reason_code, early_close_rationale)

		# Explicit target-date confirmation echo
		confirm_raw = str(confirm_business_date or "").strip()
		try:
			confirm_norm = _to_date(confirm_raw).isoformat() if re.fullmatch(r"\d{4}-\d{2}-\d{2}", confirm_raw) else ""
		except Exception:
			confirm_norm = ""
		if confirm_norm != current:
			throw_refusal(
				"FIN-DAYCLOSE-009",
				"FIN-DAYCLOSE-CONFIRM-MISMATCH",
				_("Confirm the exact target business date ({0}) to authorize an early close override.").format(current),
				stage="controller_validate",
				recoverable=True,
				retryable=False,
				field="confirm_business_date",
				expected={"confirm_business_date": current},
				title=_("Confirmation date mismatch"),
			)

		eligible_utc = datetime.fromisoformat(cw["eligible_at_utc"].replace("Z", "+00:00"))
		minutes_early = max(1, round((eligible_utc - utc_now).total_seconds() / 60))
		override_meta = {
			"override": True,
			"reason_code": reason_code,
			"reason_label": EARLY_CLOSE_REASON_LABELS[reason_code],
			"rationale": rationale,
			"actor": actor,
			"roles": sorted(set(frp.get_roles(actor))),
			"business_date": current,
			"closed_at_utc": _iso_utc(utc_now),
			"closed_at_local": _iso_local(local_now),
			"eligible_at_local": cw["eligible_at_local"],
			"minutes_early": minutes_early,
		}

	return {
		"branch": branch,
		"company": comp,
		"business_date": current,
		"tz_name": tz_name,
		"now_utc": utc_now,
		"now_local": local_now,
		"closed_at_utc_iso": _iso_utc(utc_now),
		"closed_at_local_iso": _iso_local(local_now),
		"context": context,
		"override": override_meta,
	}


def assert_recover_branch_cas(
	branch: str,
	*,
	expected_business_date=None,
	now_utc: datetime | None = None,
) -> dict:
	"""Acquire `FOR UPDATE NOWAIT` on `tabBranch` and enforce optional
	`expected_business_date` CAS for `recover_stuck_branch_business_date`."""
	expected_norm: str | None = None
	if expected_business_date is not None:
		expected_norm = _normalize_date_arg(expected_business_date, field="expected_business_date")

	locked_row = lock_branch_row(branch)
	tz_name, utc_now, local_now = resolve_clock(branch, now_utc=now_utc)
	current, managed_by_hotel, linked_prop = resolve_branch_business_date(
		branch, local_now=local_now, tz_name=tz_name, locked_row=locked_row
	)
	if managed_by_hotel:
		throw_refusal(
			"FIN-DAYCLOSE-008",
			"FIN-DAYCLOSE-POLICY-BOUNDS",
			_(
				"Business date for branch {0} is managed by the linked hotel property ({1}). "
				"Recover the business date through the hotel End of Day screen."
			).format(branch, linked_prop),
			stage="controller_validate",
			recoverable=False,
			retryable=False,
			field="branch",
			expected={"managed_by_hotel_audit": True, "linked_property": linked_prop},
		)

	if expected_norm is not None and expected_norm != current:
		_throw_date_conflict(branch, expected_norm, current, now_utc=utc_now, tz_name=tz_name)

	return {
		"branch": branch,
		"company": locked_row.get("company"),
		"business_date": current,
		"tz_name": tz_name,
		"now_utc": utc_now,
		"now_local": local_now,
	}


def validate_branch_business_date_mutation(doc, method=None) -> None:
	"""`Branch.validate` hook preventing direct tampering with `custom_current_business_date`.

	Blocks any change to an already-set `Branch.custom_current_business_date`
	unless the document carries the server-only object-identity flag
	`doc.flags.get("ury_day_close_branch_date_update") is doc`. Initial seeding
	when the previously stored value is unset remains allowed.
	"""
	flags = getattr(doc, "flags", None)
	trusted = (
		flags.get("ury_day_close_branch_date_update")
		if isinstance(flags, dict)
		else getattr(flags, "ury_day_close_branch_date_update", None)
	)
	if trusted is doc:
		return

	frp = _frappe()
	try:
		branch_meta = frp.get_meta("Branch")
		if branch_meta and not branch_meta.has_field("custom_current_business_date"):
			return
	except Exception:
		pass

	is_new = bool(doc.is_new()) if callable(getattr(doc, "is_new", None)) else not bool(doc.get("name"))
	if is_new:
		return

	raw_prev = None
	before = doc.get_doc_before_save() if callable(getattr(doc, "get_doc_before_save", None)) else None
	if before is not None:
		raw_prev = before.get("custom_current_business_date")
	elif doc.get("name"):
		try:
			raw_prev = frp.db.get_value("Branch", doc.get("name"), "custom_current_business_date")
		except Exception:
			return

	prev_norm = _safe_date_str(raw_prev)
	if prev_norm is None:
		# Initial seed when previously unset is permitted.
		return

	raw_new = doc.get("custom_current_business_date")
	new_norm = _safe_date_str(raw_new) if raw_new not in (None, "") else None
	if new_norm == prev_norm:
		return

	throw_refusal(
		"FIN-DAYCLOSE-004",
		"FIN-DAYCLOSE-OVERRIDE-DENIED",
		_("Branch business date can only be advanced through Branch Day Close."),
		exc=frp.PermissionError,
		stage="permission_doctype",
		recoverable=False,
		retryable=False,
		title=_("Business date protected"),
	)
