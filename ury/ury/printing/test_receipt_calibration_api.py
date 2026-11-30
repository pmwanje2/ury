import unittest
from unittest.mock import MagicMock, patch

import frappe
from . import api


class CalibrationAPI(unittest.TestCase):
    def setUp(self):
        self.profile = MagicMock(name="profile")
        self.profile.company = "<Company>"
        self.values = {}
        self.profile.get.side_effect = self.values.get
        self.profile.update.side_effect = self.values.update
        self.access = self.enterContext(patch.object(api, "assert_outlet_access", return_value={}))
        self.enterContext(patch.object(api, "_", side_effect=str))
        self.enterContext(patch.object(frappe, "get_doc", return_value=self.profile))
        self.roles = self.enterContext(patch.object(frappe, "get_roles", return_value=["URY Manager"]))
        self.enterContext(patch.object(frappe, "has_permission", return_value=True))

    def test_manager_save(self):
        result = api.save_receipt_calibration("Till", "58mm", horizontal_offset_mm=2)
        self.assertEqual(result["printable_width_mm"], 44)
        self.assertEqual(self.values["custom_receipt_horizontal_offset_mm"], 2)
        self.access.assert_called_with("Till")
        self.profile.save.assert_called_once()

    def test_rpc_rejects_null_dimensions(self):
        for dimensions in (
            {"printable_width_mm": None},
            {"horizontal_offset_mm": None},
            {"printable_width_mm": None, "horizontal_offset_mm": None},
        ):
            payload = {"pos_profile": "Till", "paper_width": "58mm", **dimensions}
            with self.subTest(dimensions=dimensions), patch.object(frappe, "in_test", True):
                with self.assertRaises(frappe.ValidationError):
                    frappe.call(api.save_receipt_calibration, **payload)
        self.profile.save.assert_not_called()

    def test_rpc_omitted_dimensions_use_paper_defaults(self):
        with patch.object(frappe, "in_test", True):
            result = frappe.call(api.save_receipt_calibration, pos_profile="Till", paper_width="58mm")
        self.assertEqual(result["printable_width_mm"], 44)
        self.assertEqual(result["horizontal_offset_mm"], 0)
        self.profile.save.assert_called_once()

    def test_cashier_cannot_save(self):
        self.roles.return_value = ["Cashier"]
        with self.assertRaises(frappe.PermissionError):
            api.save_receipt_calibration("Till", "80mm")
        self.profile.save.assert_not_called()

    def test_invalid_save(self):
        for args in (("80mm", 68, 6.01), ("58mm", 68, 0), ("bad", None, 0), ("80mm", None, float("nan"))):
            with self.assertRaises(frappe.ValidationError):
                api.save_receipt_calibration("Till", *args)
        self.profile.save.assert_not_called()

    def test_cashier_test_slip(self):
        self.roles.return_value = ["Cashier"]
        html = api.get_alignment_test_slip_html("<Till>")
        for value in ("&lt;Till&gt;", "&lt;Company&gt;", "[L]", "[R]", "0123456789", "VAT 18%", "+0.0 mm"):
            self.assertIn(value, html)
        self.assertNotIn("<Company>", html)
        with self.assertRaises(frappe.PermissionError):
            api.get_alignment_test_slip_html("<Till>", horizontal_offset_mm=2)
        self.profile.save.assert_not_called()


    def test_outlet_check_precedes_profile_access(self):
        self.access.side_effect = frappe.PermissionError
        for method, args in ((api.get_receipt_calibration, ()), (api.get_alignment_test_slip_html, ()),
                             (api.save_receipt_calibration, ("80mm",))):
            with self.assertRaises(frappe.PermissionError):
                method("Other till", *args)
        frappe.get_doc.assert_not_called()

    def test_manager_preview_uses_new_paper_default_without_saving(self):
        html = api.get_alignment_test_slip_html("Till", paper_width="58mm", horizontal_offset_mm=-1.5)
        self.assertIn("44mm SAFE ZONE", html)
        self.assertIn("-1.5 mm", html)
        self.profile.save.assert_not_called()

    def test_manager_without_profile_write_permission(self):
        def save(ignore_permissions=False):
            if not ignore_permissions:
                raise frappe.PermissionError

        self.profile.save.side_effect = save
        with patch.object(frappe, "has_permission", return_value=False) as permission:
            self.assertFalse(api.get_receipt_calibration("Till")["can_edit"])
            permission.assert_called_with("POS Profile", ptype="write", doc=self.profile)
            with self.assertRaises(frappe.PermissionError):
                api.save_receipt_calibration("Till", "80mm")

    def test_rpc_rejects_coercible_numbers(self):
        with patch.object(frappe, "in_test", True):
            for method in (api.save_receipt_calibration, api.get_alignment_test_slip_html):
                for width, offset in (("68", 0), (68, True), (68, float("inf")), (73, 0)):
                    with self.subTest(method=method.__name__, width=width, offset=offset), self.assertRaises(frappe.ValidationError):
                        method(pos_profile="Till", paper_width="80mm", printable_width_mm=width, horizontal_offset_mm=offset)

    def test_legacy_save_preserves_controls_and_slip_escapes_text(self):
        config = api.save_receipt_calibration("Till", "80mm", density="Standard", show_logo=0,
            receipt_header=" <script> ", receipt_footer_note=" <b>Wi-Fi</b> ", receipt_amounts="As priced")
        self.assertEqual(config["receipt_header"], "<script>")
        self.assertFalse(config["show_logo"])
        result = api.save_receipt_calibration("Till", "58mm", 44, 1)
        for key in ("density", "show_logo", "receipt_header", "receipt_footer_note", "receipt_amounts"):
            self.assertEqual(result[key], config[key])
        html = api.get_alignment_test_slip_html("Till")
        for value in ("Standard", "Off", "&lt;script&gt;", "&lt;b&gt;Wi-Fi&lt;/b&gt;"):
            self.assertIn(value, html)
        self.assertNotIn("<script>", html)

    def test_a4_density_settings_round_trip(self):
        self.values.update(custom_receipt_paper_width="A4", custom_receipt_density="")
        self.assertEqual(api.get_receipt_calibration("Till")["density"], "Standard")
        api.save_receipt_calibration("Till", "A4", 180, 0)
        self.assertEqual(self.values["custom_receipt_density"], "")
        for density in ("Compact", "Standard"):
            saved = api.save_receipt_calibration("Till", "A4", 180, 0, density=density)
            self.assertEqual(saved["density"], density)
            self.assertEqual(self.values["custom_receipt_density"], density)
            self.assertEqual(api.get_receipt_calibration("Till")["density"], density)
