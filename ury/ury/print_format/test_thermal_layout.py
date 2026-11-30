import json
import unittest
from pathlib import Path
from unittest.mock import patch


class ThermalLayoutTest(unittest.TestCase):
    def test_centered_page(self):
        from .thermal_layout import thermal_receipt_css
        css = thermal_receipt_css()
        for token in ("width: 100%", "max-width: 68mm", ".print-format-gutter", "box-sizing: border-box", "margin: 0 auto"):
            self.assertIn(token, css)
        self.assertNotRegex(css, r"html, body\s*\{\s*width: 72mm")

    def test_narrow_roll_and_offsets(self):
        from .thermal_layout import thermal_receipt_css
        for offset in (2, -1.5):
            css = thermal_receipt_css(paper_width="58mm", horizontal_offset_mm=offset)
            self.assertIn("max-width: 44mm", css)
            self.assertIn(f"translateX({offset:g}mm)", css)

    def test_render_clamps(self):
        from .thermal_layout import resolve_thermal_print_config
        for bad, expected in ((8, 6), (-8, -6), (float("nan"), 0), (float("inf"), 0)):
            config = resolve_thermal_print_config(horizontal_offset_mm=bad, printable_width_mm=90)
            self.assertEqual(config["horizontal_offset_mm"], expected)
            self.assertEqual(config["printable_width_mm"], 72)

    def test_class_validation(self):
        from .thermal_layout import thermal_receipt_css
        with self.assertRaises(ValueError):
            thermal_receipt_css(root_class="r}</style>")

    def test_money(self):
        from .thermal_layout import thermal_fmt_money
        import frappe
        if getattr(frappe.local, "site", None):
            from frappe.utils import fmt_money
            expected = fmt_money(1.234, precision=3, currency="KWD", format="#,###.###")
            self.assertEqual(thermal_fmt_money(1.234, doc={"currency": "KWD"}), expected)
            self.assertIn("1.234", expected)
            return
        with patch("frappe.utils.fmt_money", return_value="1.234") as fmt:
            self.assertEqual(thermal_fmt_money(1.234, doc={"currency": "KWD"}), "1.234")
            fmt.assert_called_once_with(1.234, currency="KWD")

    def test_shipped_thermal_formats(self):
        for path in Path(__file__).parent.glob("*/*.json"):
            html = json.loads(path.read_text()).get("html") or ""
            if "80mm" in html or "thermal_receipt_css" in html:
                with self.subTest(path=path.name):
                    self.assertNotRegex(html, r"html, body\s*\{\s*width: 72mm")
                    for token in ("thermal_receipt_css", ".print-format", "box-sizing: border-box"):
                        self.assertIn(token, html)


    def test_resolve_profile_and_missing_profile(self):
        import frappe
        from .thermal_layout import resolve_thermal_print_config
        doc = {"pos_profile": "Front desk"}
        with patch.object(frappe, "get_cached_doc", return_value={"custom_receipt_paper_width": "A4"}) as get:
            self.assertEqual(resolve_thermal_print_config(doc=doc)["printable_width_mm"], 190)
            get.assert_called_once_with("POS Profile", "Front desk")
            get.side_effect = frappe.DoesNotExistError
            self.assertEqual(resolve_thermal_print_config(doc=doc)["printable_width_mm"], 68)

    def test_hospitality_density(self):
        from .thermal_layout import thermal_receipt_css
        for paper in ("58mm", "80mm"):
            css = thermal_receipt_css(paper_width=paper)
            for token in ("padding: 1mm 2mm", "line-height: 1.18", "max-height: 12mm", ".sr-meta", ".sr-sig", ".sr-band", ".sr-ft"):
                self.assertIn(token, css)
        for css in (thermal_receipt_css(paper_width="A4"), thermal_receipt_css(density="standard")):
            self.assertIn("max-height: 18mm", css)

    def test_outlet_controls(self):
        import frappe
        from .thermal_layout import validate_calibration, resolve_thermal_print_config, thermal_receipt_css
        for key, values in {
            "density": [None, "Dense"], "show_logo": [None, "false", 2, 1.0],
            "receipt_header": [123, "x" * 121, "x" * 120 + " "], "receipt_footer_note": [[], "x" * 241, "x" * 240 + " "],
            "receipt_amounts": [None, "Gross"],
        }.items():
            for value in values:
                with self.subTest(key=key, value=value), self.assertRaises(frappe.ValidationError):
                    validate_calibration("80mm", **{key: value})
        for paper, density in (("80mm", "Compact"), ("58mm", "Compact"), ("A4", "Standard")):
            self.assertEqual(resolve_thermal_print_config(paper_width=paper)["density"], density)
        profile = {"custom_receipt_density": "Standard"}
        self.assertIn("max-height: 18mm", thermal_receipt_css(profile))
        self.assertIn("max-height: 12mm", thermal_receipt_css(profile, density="compact"))

    def test_profile_control_fixtures(self):
        fields = json.loads((Path(__file__).resolve().parents[2] / "fixtures/custom_field.json").read_text())
        for field, kind in (("density", "Select"), ("show_logo", "Check"), ("footer_note", "Small Text"),
                            ("header", "Data"), ("amounts", "Select")):
            matches = [(f["dt"], f["fieldtype"]) for f in fields if f["fieldname"] == "custom_receipt_" + field]
            self.assertEqual(matches, [("POS Profile", kind)])

    def test_receipt_select_defaults(self):
        from .thermal_layout import resolve_thermal_print_config
        fields = json.loads((Path(__file__).resolve().parents[2] / "fixtures/custom_field.json").read_text())
        profile = {f["fieldname"]: f for f in fields if f["dt"] == "POS Profile"}
        for field, options, default in (
            ("density", "\nCompact\nStandard", ""),
            ("amounts", "Net of tax\nAs priced", "Net of tax"),
        ):
            with self.subTest(field=field):
                spec = profile["custom_receipt_" + field]
                self.assertEqual((spec["options"], spec["default"]), (options, default))
        for paper, expected in (("A4", "Standard"), ("80mm", "Compact"), ("58mm", "Compact")):
            config = resolve_thermal_print_config({
                "custom_receipt_paper_width": paper, "custom_receipt_density": profile["custom_receipt_density"]["default"],
            })
            self.assertEqual(config["density"], expected)
