"""Currency-aware formatting and safe print-asset helpers for URY Jinja print formats."""

import base64
import json
import os
import sys
from math import gcd
from pathlib import Path

import frappe
from frappe.utils import cint

_MAX_INLINE_LOGO_BYTES = 512 * 1024
_LOGO_MIME_BY_EXT = {
	".png": "image/png",
	".jpg": "image/jpeg",
	".jpeg": "image/jpeg",
	".gif": "image/gif",
	".webp": "image/webp",
	".svg": "image/svg+xml",
}


def _currency_format_spec(currency: str | None) -> tuple[int | None, str | None]:
	"""Resolve (precision, number_format) from Currency.number_format or Currency.fraction_units."""
	if not currency or not isinstance(currency, str):
		return None, None
	try:
		info = frappe.db.get_value(
			"Currency",
			currency,
			["number_format", "fraction_units"],
			as_dict=True,
			cache=True,
		)
	except Exception:
		info = None
	if not isinstance(info, dict):
		return None, None

	from frappe.locale import get_number_format
	from frappe.utils.number_format import NumberFormat

	raw_fmt = (info.get("number_format") or "").strip() if isinstance(info.get("number_format"), str) else ""
	if raw_fmt:
		try:
			nf = NumberFormat.from_string(raw_fmt)
			return nf.precision, raw_fmt
		except (KeyError, ValueError):
			pass

	fraction_units = cint(info.get("fraction_units"))
	if fraction_units >= 1:
		precision = max(0, len(str(fraction_units)) - 1)
		try:
			site_nf = get_number_format()
		except Exception:
			site_nf = NumberFormat.from_string("#,###.##")
		if site_nf.precision == precision:
			return precision, site_nf.string
		dot_thousands = site_nf.thousands_separator == "."
		if precision == 0:
			return 0, "#.###" if dot_thousands else "#,###"
		if precision == 2:
			return 2, "#.###,##" if dot_thousands else "#,###.##"
		if precision == 3:
			return 3, "#,###.###"
		return precision, None

	return None, None


def format_bill_money(value, currency: str | None = None) -> str:
	"""Format monetary amounts on receipts and bill copies by Currency.number_format or fraction_units."""
	from frappe.utils import fmt_money

	precision, number_format = _currency_format_spec(currency)
	if precision is None and number_format is None:
		return fmt_money(value or 0, currency=currency)
	return fmt_money(value or 0, precision=precision, currency=currency, format=number_format)


def resolve_bill_logo_src(path: str | None) -> str:
	"""Resolve a configured receipt logo into a wkhtmltopdf- and QZ-safe image src.

	Local site images (/files/..., /private/files/..., /assets/...) are inlined as
	``data:<mime>;base64,...`` URIs when present on disk so server PDFs (wkhtmltopdf / CUPS)
	and standalone QZ Tray HTML never depend on an unreachable ``host_name`` HTTP fetch.
	Falls back to the relative path when no local file is present; blocks path traversal
	and non-image / unsafe URL schemes.
	"""
	if not isinstance(path, str):
		return ""
	raw = path.strip()
	if not raw:
		return ""
	lower = raw.lower()
	if lower.startswith("data:image/"):
		return raw
	if lower.startswith(("https://", "http://")):
		return raw
	# Block unsafe schemes (javascript:, file:, vbscript:, etc.)
	scheme_sep = raw.find(":")
	slash_sep = raw.find("/")
	if scheme_sep != -1 and (slash_sep == -1 or scheme_sep < slash_sep):
		return ""

	normalized = raw if raw.startswith("/") else "/" + raw
	parts = [p for p in normalized.split("/") if p]
	if any(p in (".", "..") for p in parts):
		return ""

	clean_path = normalized.split("?", 1)[0].split("#", 1)[0]
	ext = os.path.splitext(clean_path)[1].lower()
	mime = _LOGO_MIME_BY_EXT.get(ext)
	if not mime:
		return ""

	get_site_path = getattr(frappe, "get_site_path", None)
	if callable(get_site_path):
		base_dir = None
		rel_path = None
		if clean_path.startswith("/files/"):
			base_dir = get_site_path("public", "files")
			rel_path = clean_path[len("/files/"):]
		elif clean_path.startswith("/private/files/"):
			base_dir = get_site_path("private", "files")
			rel_path = clean_path[len("/private/files/"):]
		elif clean_path.startswith("/assets/"):
			base_dir = os.path.join(get_site_path(), "..", "assets")
			rel_path = clean_path[len("/assets/"):]

		if isinstance(base_dir, str) and rel_path:
			try:
				real_base = os.path.realpath(base_dir)
				candidate = os.path.realpath(os.path.join(real_base, rel_path))
				if os.path.commonpath([candidate, real_base]) == real_base and os.path.isfile(candidate):
					size = os.path.getsize(candidate)
					if 0 < size <= _MAX_INLINE_LOGO_BYTES:
						with open(candidate, "rb") as fh:
							encoded = base64.b64encode(fh.read()).decode("ascii")
						return f"data:{mime};base64,{encoded}"
			except OSError:
				pass

	return normalized


def format_receipt_item_notes(row) -> str:
	"""Return customer-receipt item notes with Simphony Opt 79 unpriced prep suppression.

	Unpriced preparation modifiers marked `hide_on_receipt=1` in `custom_modifiers_json`
	are omitted from customer guest checks and receipts while preserving manual free-text
	notes (such as allergy notes) and visible combo choices. Kitchen and waiter slips never
	call this helper so prep notes always print for staff.
	"""
	if row is None:
		return ""

	def _read(field, default=""):
		if isinstance(row, dict):
			return row.get(field, default)
		if callable(getattr(row, "get", None)):
			try:
				return row.get(field, default)
			except (AssertionError, AttributeError):
				return default
		return getattr(row, field, default)

	comment = str(_read("comment", "") or "").strip()
	if not comment:
		return ""

	raw_mods = _read("custom_modifiers_json", "")
	hide_flag = cint(_read("custom_hide_unpriced_on_receipt", 0))
	if not raw_mods and not hide_flag:
		return comment

	hidden_tokens = set()
	if raw_mods:
		try:
			mods = json.loads(raw_mods) if isinstance(raw_mods, str) else list(raw_mods)
		except (TypeError, ValueError):
			mods = []
		for mod in mods:
			if not isinstance(mod, dict):
				continue
			if cint(mod.get("hide_on_receipt", hide_flag)) == 1:
				prefix = (mod.get("prefix") or "").strip()
				label = (mod.get("label") or mod.get("option_code") or "").strip()
				token = f"{prefix} {label}".strip() if prefix else label
				if token:
					hidden_tokens.add(token.casefold())

	if not hidden_tokens:
		return comment

	kept = []
	for part in comment.split("·"):
		clean = part.strip()
		if clean and clean.casefold() not in hidden_tokens:
			kept.append(clean)
	return " · ".join(kept)


_RECEIPT_FRACTIONS = dict(zip(
	("1/2", "1/3", "2/3", "1/4", "3/4", "1/5", "2/5", "3/5", "4/5", "1/6", "5/6", "1/8", "3/8", "5/8", "7/8"),
	"½⅓⅔¼¾⅕⅖⅗⅘⅙⅚⅛⅜⅝⅞",
))


def format_receipt_qty(qty, shared=False):
	value = float(qty)
	if value.is_integer():
		return str(int(value))
	if not shared:
		return f"{value:.4f}".rstrip("0").rstrip(".")
	whole = int(abs(value))
	exact_hundredths = round(value, 2) == value
	fraction = (round(abs(value) * 100) % 100) / 100 if exact_hundredths else abs(value) - whole
	for denominator in range(2, 21):
		numerator = round(fraction * denominator)
		tolerance = sys.float_info.epsilon if exact_hundredths else 0.0001 * denominator
		if 0 < numerator < denominator and abs(fraction - numerator / denominator) <= tolerance:
			divisor = gcd(numerator, denominator)
			ratio = f"{numerator // divisor}/{denominator // divisor}"
			return ("-" if value < 0 else "") + (str(whole) if whole else "") + _RECEIPT_FRACTIONS.get(ratio, (" " if whole else "") + ratio)
	return f"{value:.4f}".rstrip("0").rstrip(".")


_MEASURED_UNITS = frozenset(
	json.loads(Path(__file__).with_name("measured_units.json").read_text(encoding="utf-8"))
)


def is_shared_receipt_line(row, doc):
	unit = (row.get("uom") or row.get("stock_uom") or "").strip().lower()
	return bool(
		(doc.get("custom_split_group") or doc.get("custom_split_from"))
		and not cint(row.get("custom_is_modifier"))
		and not float(row.get("qty") or 0).is_integer()
		and unit and unit not in _MEASURED_UNITS
	)


def split_check_position(doc):
	group = doc.get("custom_split_group")
	parent = doc.get("custom_split_from")
	if not (group or parent):
		return None
	try:
		if parent and not group:
			original = frappe.get_list("POS Invoice", filters={"name": parent},
				fields=["custom_split_group"], limit_page_length=1)
			group = original[0].get("custom_split_group") if original else None
		root = parent or doc.name
		links = [["name", "=", root], ["custom_split_from", "=", root]]
		if group:
			links.append(["custom_split_group", "=", group])
		rows = frappe.get_list("POS Invoice", filters={"docstatus": ["<", 2]}, or_filters=links,
			fields=["name", "creation"], order_by="creation asc, name asc", limit_page_length=0)
	except (frappe.PermissionError, frappe.ValidationError):
		return None
	if len(rows) > 1:
		for index, row in enumerate(rows, 1):
			if row["name"] == doc.name:
				return index, len(rows)
	return None
