"""Check the real Frappe dispatcher and whitelist without opening a database connection."""
import json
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

    def test_initial_getdoc_masks_blind_failure_without_writing_the_closing(self):
        try:
            import frappe
        except ModuleNotFoundError:
            self.skipTest("Requires the Frappe runtime")
        from frappe.desk.form import load
        from importlib import import_module
        from ury.hooks import override_whitelisted_methods
        from frappe.utils.response import json_handler
        from ury.ury.class_overrides.pos_closing_entry import CustomPOSClosingEntry

        stored = dict(name="CLOSE-1", doctype="POS Closing Entry", pos_profile="Till",
                      docstatus=2, status="Failed", error_message="Posting failed for 993750",
                      grand_total=993750, net_total=993750, custom_over_short_reason="Variance 993750")
        profile = frappe._dict(custom_blind_cash_count=1)
        # Keep getdoc, run_onload, and Frappe's JSON encoder. Stub the site metadata
        # and unrelated Desk bookkeeping so this also runs without an active site.
        doc = object.__new__(CustomPOSClosingEntry)
        doc.__dict__.update(stored, flags=frappe._dict(), _table_fieldnames={"payment_reconciliation": "Detail"})
        row = MagicMock()
        row.as_dict.return_value = {"expected_amount": 993750}
        doc.payment_reconciliation = [row]
        doc.run_method = lambda method: getattr(doc, method, lambda: None)()
        doc.get_valid_dict = lambda **kwargs: frappe._dict({k: doc.get(k) for k in stored})
        doc.check_permission = MagicMock()
        doc.apply_fieldlevel_read_permissions = doc.add_viewed = doc.add_seen = MagicMock()
        response = frappe._dict(docs=[], docinfo=frappe._dict(versions=[{"data": "993750"}]))
        method = "frappe.desk.form.load.getdoc"
        module, fn = override_whitelisted_methods.get(method, method).rsplit(".", 1)
        with (
            patch.object(frappe, "get_doc", side_effect=lambda dt, name: profile if dt == "POS Profile" else doc),
            patch.object(frappe, "get_cached_doc", return_value=profile),
            patch.object(frappe, "can_cache_doc", return_value=False),
            patch.object(frappe, "response", response),
            patch.object(frappe, "session", frappe._dict(user="cashier")),
            patch.object(frappe, "_", side_effect=lambda text: text),
            patch.object(load, "get_docinfo"), patch.object(load, "set_link_titles"),
            patch.object(frappe, "db", MagicMock()) as db,
        ):
            getattr(import_module(module), fn)(doc.doctype, doc.name)
            wire = json.dumps(response, default=json_handler)
            self.assertNotIn("993750", wire)
            self.assertIn("manager", json.loads(wire)["docs"][0]["error_message"].lower())
            db.set_value.assert_not_called()
            self.assertEqual(doc.error_message, stored["error_message"])
            self.assertEqual(doc.payment_reconciliation, [row])
            profile.custom_blind_cash_count = 0
            with patch.object(frappe, "get_roles", return_value=["Accounts Manager"]):
                getattr(import_module(module), fn)(doc.doctype, doc.name)
            self.assertEqual(response.docs[-1].__json__()["grand_total"], stored["grand_total"])
