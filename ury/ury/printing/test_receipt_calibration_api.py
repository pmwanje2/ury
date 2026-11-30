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
        for target, value in (("assert_outlet_access", {}),):
            self.access = self.enterContext(patch.object(api, target, return_value=value))
        self.enterContext(patch.object(frappe, "get_doc", return_value=self.profile))
        self.roles = self.enterContext(patch.object(frappe, "get_roles", return_value=["URY Manager"]))

    def test_manager_save(self):
        result = api.save_receipt_calibration("Till", "58mm", horizontal_offset_mm=2)
        self.assertEqual(result["printable_width_mm"], 44)
        self.assertEqual(self.values["custom_receipt_horizontal_offset_mm"], 2)
        self.access.assert_called_with("Till")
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

