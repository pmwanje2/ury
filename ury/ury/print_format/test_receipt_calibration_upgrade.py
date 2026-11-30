import json
import subprocess
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

import frappe
from frappe.modules.import_file import import_file_by_path

from .thermal_layout import thermal_receipt_css, resolve_thermal_print_config, build_alignment_test_slip_html, validate_calibration

HERE = Path(__file__).resolve().parent
FORMATS = ("merged_pos_invoice_format", "ury_bill_copy", "ury_waiter_order_slip")


def templates():
    for name in FORMATS:
        path = HERE / name / f"{name}.json"
        yield path, json.loads(path.read_text())


def original(path):
    repo = HERE.parents[2]
    return subprocess.check_output(["git", "show", f"dc6fc4402ce9847641902f5efe1af880dd1d32fb:{path.relative_to(repo)}"], cwd=repo)


class CalibrationRegression(unittest.TestCase):
    def test_format_timestamps(self):
        for path, doc in templates():
            with self.subTest(format=doc["name"]):
                base = json.loads(original(path))
                self.assertGreater(datetime.fromisoformat(doc["modified"]), datetime.fromisoformat(base["modified"]))

    def test_nonforced_upgrade(self):
        if not getattr(frappe.local, "site", None):
            self.skipTest("Requires an initialized Frappe fixture site")
        with tempfile.TemporaryDirectory() as tmp:
            for path, doc in templates():
                with self.subTest(format=doc["name"]):
                    base_path = Path(tmp) / path.name
                    base_path.write_bytes(original(path))
                    try:
                        import_file_by_path(str(base_path), force=True)
                        self.assertEqual(frappe.db.get_value("Print Format", doc["name"], "html"),
                                         json.loads(base_path.read_text())["html"])
                        self.assertTrue(import_file_by_path(str(path), force=False))
                        self.assertEqual(frappe.db.get_value("Print Format", doc["name"], "html"), doc["html"])
                    finally:
                        frappe.db.rollback()

    def test_numeric_types(self):
        for width, offset in (("68", 0), (68, True), (68, "0"), (True, 0), (68, float("inf")), (float("nan"), 0)):
            with self.subTest(width=width, offset=offset), self.assertRaises(frappe.ValidationError):
                validate_calibration("80mm", width, offset)

    def test_driver_media(self):
        for css in [thermal_receipt_css(paper_width=p) for p in ("58mm", "80mm")] + [d["html"] for _, d in templates()]:
            self.assertIn("@page { margin: 0; }", css)
        self.assertIn("@page { size: A4; margin: 10mm; }", thermal_receipt_css(paper_width="A4"))
        self.assertIn("Select 80mm Receipt roll", build_alignment_test_slip_html({"paper_width": "80mm"}))

    def test_effective_width(self):
        for paper, width, offset, expected in (("A4", 200, 6, 178), ("80mm", 72, -6, 68)):
            with self.subTest(paper=paper):
                args = dict(paper_width=paper, printable_width_mm=width, horizontal_offset_mm=offset)
                config = resolve_thermal_print_config(**args)
                self.assertEqual(config.get("effective_printable_width_mm"), expected)
                self.assertIn(f"max-width: {expected}mm", thermal_receipt_css(**args))
                self.assertIn(f"{expected}mm SAFE ZONE", build_alignment_test_slip_html(config))

    def test_amount_wrap(self):
        import re
        for css in [thermal_receipt_css()] + [d["html"] for _, d in templates() if d["name"] != "URY Waiter Order Slip"]:
            rule = re.search(r"\.sr \.a\s*\{([^}]+)", css)[1]
            self.assertNotIn("nowrap", rule)
            for declaration in ("white-space: normal", "overflow-wrap: anywhere", "word-break: break-word"):
                self.assertIn(declaration, rule)

    def test_render_grouped_amount(self):
        import shutil
        chrome = shutil.which("chromium") or shutil.which("google-chrome")
        if not chrome:
            self.skipTest("Requires Chromium")
        css = thermal_receipt_css(paper_width="58mm", printable_width_mm=38)
        html = css + """<main class="sr"><table style="width:100%;table-layout:fixed">
            <tr><td>Total</td><td class="a">Sh 1,250,000.00</td></tr></table></main>"""
        measure = """
            const { chromium } = require('@playwright/test');
            (async () => {
                const browser = await chromium.launch({executablePath: process.argv[1]});
                try {
                    const page = await browser.newPage();
                    await page.setContent(process.argv[2]);
                    console.log(await page.locator('.a').evaluate(cell => cell.scrollWidth - cell.clientWidth));
                } finally {
                    await browser.close();
                }
            })();
        """
        overflow = subprocess.check_output(["node", "-e", measure, chrome, html], cwd=HERE.parents[2], timeout=30)
        self.assertLessEqual(int(overflow), 0)
