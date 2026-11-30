"""Centered receipt geometry shared by Frappe print formats and alignment slips."""

import math
import re
from html import escape

import frappe

# Paper -> (default safe width, minimum, maximum), in millimetres.
PAPER_WIDTHS = {"80mm": (68, 58, 72), "58mm": (44, 38, 48), "A4": (190, 150, 200)}
OFFSET_LIMIT = 6
FIELDS = ("paper_width", "printable_width_mm", "horizontal_offset_mm")


def _number(value, default, low, high, strict, label):
    if value is None:
        return float(default)
    if strict and (isinstance(value, bool) or not isinstance(value, (int, float))):
        raise frappe.ValidationError(f"{label} must be a number.")
    try:
        number = float(value)
    except (ValueError, TypeError, OverflowError):
        number = math.nan
    if strict and not low <= number <= high:
        raise frappe.ValidationError(f"{label} must be between {low} and {high} mm.")
    if not math.isfinite(number):
        return float(default)
    return round(min(high, max(low, number)), 1)


def _config(paper, width, offset, strict):
    if not isinstance(paper, str) or paper not in PAPER_WIDTHS:
        if strict:
            raise frappe.ValidationError("Select 80mm, 58mm or A4.")
        paper = "80mm"
    default, low, high = PAPER_WIDTHS[paper]
    width = _number(width, default, low, high, strict, "Printable width")
    offset = _number(offset, 0, -OFFSET_LIMIT, OFFSET_LIMIT, strict, "Horizontal offset")
    content_width = 190 if paper == "A4" else int(paper[:-2])
    return {
        "paper_width": paper,
        "printable_width_mm": width,
        "effective_printable_width_mm": min(width, content_width - 2 * abs(offset)),
        "horizontal_offset_mm": offset,
    }


def validate_calibration(paper_width, printable_width_mm=None, horizontal_offset_mm=None):
    return _config(paper_width, printable_width_mm, horizontal_offset_mm, strict=True)


def profile_fields(config):
    return {"custom_receipt_" + field: config[field] for field in FIELDS}


def resolve_thermal_print_config(pos_profile=None, doc=None, paper_width=None, printable_width_mm=None,
                                 horizontal_offset_mm=None) -> dict:
    profile = pos_profile or (doc or {}).get("pos_profile")
    if isinstance(profile, str):
        try:
            profile = frappe.get_cached_doc("POS Profile", profile)
        except frappe.DoesNotExistError:
            profile = None
    profile = profile or {}
    paper, width, offset = (profile.get("custom_receipt_" + key) for key in FIELDS)
    if paper_width is not None and paper_width != paper:
        width = None
    return _config(paper if paper_width is None else paper_width,
                   width if printable_width_mm is None else printable_width_mm,
                   offset if horizontal_offset_mm is None else horizontal_offset_mm, strict=False)


def thermal_receipt_css(pos_profile=None, doc=None, root_class="sr", paper_width=None,
                        printable_width_mm=None, horizontal_offset_mm=None, density=None) -> str:
    if not isinstance(root_class, str) or not re.fullmatch(r"[a-zA-Z_-][a-zA-Z0-9_-]*", root_class):
        raise ValueError("Invalid receipt root class")
    config = resolve_thermal_print_config(pos_profile, doc, paper_width, printable_width_mm, horizontal_offset_mm)
    paper = config["paper_width"]
    width = config["effective_printable_width_mm"]
    offset = config["horizontal_offset_mm"]
    page = "size: A4; margin: 10mm;" if paper == "A4" else "margin: 0;"
    if density is None:
        density = "standard" if paper == "A4" else "compact"
    if density not in ("standard", "compact"):
        raise ValueError("Invalid receipt density")
    compact = density == "compact"
    screen_width = "210mm" if paper == "A4" else paper
    # Reserve room for the translation when the driver reports a narrower roll.
    shift = f"width: calc(100% - {2 * abs(offset):g}mm); transform: translateX({offset:g}mm);" if offset else ""
    root = "." + root_class
    return f"""<style>
@page {{ {page} }}
@media print {{
  html, body, .print-format-gutter, .print-format {{
    width: 100% !important; max-width: none !important; min-width: 0 !important;
    display: block !important; height: auto !important; min-height: 0 !important;
    margin: 0 !important; padding: 0 !important; border: 0 !important;
    box-shadow: none !important; background: #fff !important;
  }}
}}
@media screen {{ .print-format {{ max-width: {screen_width} !important; min-height: 0 !important;
  padding: 2mm 0 !important; margin: 8px auto !important; }} }}
{root} {{ width: 100%; max-width: {width:g}mm; box-sizing: border-box; margin: 0 auto; padding: {1 if compact else 2}mm 2mm; line-height: {1.18 if compact else 1.3}; {shift} }}
{root} hr {{ border: 0; border-top: 1px dashed; margin: {0.8 if compact else 1.2}mm 0; }}
{root} .logo {{ max-height: {12 if compact else 18}mm; }}
{root} .sr-meta {{ width: 100%; table-layout: fixed; border-collapse: collapse; }}
{root} .sr-meta td {{ padding: {0.2 if compact else 0.4}mm 0 !important; vertical-align: top; }}
{root} .sr-meta td:last-child {{ text-align: right; width: 58%; }}
{root} .sr-sig {{ margin-top: {6 if compact else 9}mm; border-top: 1px solid; padding-top: 0.5mm; }}
{root} .sr-sig + .sr-sig {{ margin-top: {4 if compact else 7}mm; }}
{root} .sr-band, {root} .sr-ft {{ text-align: center; margin: {0.8 if compact else 1.5}mm 0; }}
{root} td, {root} th {{ overflow-wrap: anywhere; word-break: break-word; }}
{root} .q {{ width: 11%; white-space: nowrap; }}
{root} .a {{ width: 42%; text-align: right; white-space: normal; overflow-wrap: anywhere; word-break: break-word; }}
{root} .mv {{ width: 58%; text-align: right; overflow-wrap: anywhere; word-break: break-word; }}
</style>"""


def thermal_fmt_money(amount, currency=None, doc=None) -> str:
    from .utils import format_bill_money

    return format_bill_money(amount, currency or (doc or {}).get("currency"))


def build_alignment_test_slip_html(config, pos_profile=None, company_name=None) -> str:
    fields = {field: config.get(field) for field in FIELDS}
    config = resolve_thermal_print_config(**fields)
    css = thermal_receipt_css(**fields)
    paper = config["paper_width"]
    media = "A4" if paper == "A4" else f"{paper} Receipt roll"
    margins = "Default" if paper == "A4" else "None"
    width = config["effective_printable_width_mm"]
    return f"""<!doctype html><html><head><meta charset="utf-8"><title>Receipt alignment</title>{css}
<style>.sr {{ font: 10pt monospace; overflow-wrap: anywhere; }}
.ruler {{ margin: 0 -2mm; display: flex; justify-content: space-between; font-size: 8pt; }}
.right {{ text-align: right; }} table {{ width: 100%; }}</style></head>
<body class="print-format"><main class="sr">
<header><strong>{escape(str(company_name or ""))}</strong><br>{escape(str(pos_profile or ""))}</header>
<h3>Receipt alignment</h3>
<p>Select {media} in the print dialog · Margins: {margins} · Scale: 100%</p>
Paper width: {config["paper_width"]}<br>Printable safe width: {width:g} mm<br>
Horizontal offset: {config["horizontal_offset_mm"]:+.1f} mm
<hr><div class="ruler"><b>[L]|</b><span>&lt;--- {width:g}mm SAFE ZONE ---&gt;</span><b>|[R]</b></div>
<div>012345678901234567890123456789</div><p>| Left edge</p><p class="right">Right edge |</p>
<table><tr><td>TOTAL</td><td class="right">118.00</td></tr>
<tr><td>VAT 18%</td><td class="right">18.00</td></tr>
<tr><td>Net of tax</td><td class="right">100.00</td></tr></table>
<hr>If [L] is clipped: Nudge Right +1mm.<br>If [R] is clipped: Nudge Left -1mm.
</main></body></html>"""
