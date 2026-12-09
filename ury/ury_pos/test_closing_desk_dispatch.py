"""Check the real Frappe dispatcher and whitelist without opening a database connection."""
import unittest
from unittest.mock import MagicMock, patch


class TestClosingDeskDispatch(unittest.TestCase):
    def test_dispatch_refuses_retry_before_serializing_the_document(self):
        try:
            import frappe
        except ModuleNotFoundError:
            self.skipTest("Requires the Frappe runtime")
        from frappe.handler import run_doc_method
        from ury.ury.class_overrides.pos_closing_entry import CustomPOSClosingEntry

        doc = MagicMock()
        doc.retry = CustomPOSClosingEntry.retry.__get__(doc)
        response = frappe._dict(docs=[])
        with (
            patch.object(frappe, "get_doc", return_value=doc),
            patch.object(frappe, "session", {"user": "cashier"}),
            patch.object(frappe, "response", response),
            patch.object(frappe, "form_dict", {}),
            patch.object(frappe, "flags", frappe._dict(in_safe_exec=True)),
            patch.object(frappe, "_", side_effect=lambda text: text),
            patch.object(frappe, "throw", side_effect=frappe.PermissionError),
        ):
            with self.assertRaises(frappe.PermissionError):
                run_doc_method("retry", dt="POS Closing Entry", dn="fixture-closing")
        doc.run_method.assert_not_called()
        self.assertEqual(response.docs, [])
