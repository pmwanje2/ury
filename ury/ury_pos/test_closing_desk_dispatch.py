"""Check the real Frappe dispatcher and whitelist without opening a database connection."""
from contextlib import ExitStack
from importlib import import_module
import json
import unittest
from unittest.mock import MagicMock, patch


def throw_coded(message, exception):
    raise exception(message)


def desk_method(name):
    method = "frappe.desk.form.save.savedocs" if name == "savedocs" else "frappe.desk.form.load." + name
    return hooked_rpc(method)


def hooked_rpc(method):
    from ury.hooks import override_whitelisted_methods

    module, fn = override_whitelisted_methods.get(method, method).rsplit(".", 1)
    return getattr(import_module(module), fn)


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

    def test_opening_balance_rpc_obeys_actual_opening_profile(self):
        try:
            import frappe
        except ModuleNotFoundError:
            self.skipTest("Requires the Frappe runtime")

        opening = MagicMock()
        opening.as_dict.return_value = frappe._dict(doctype="POS Opening Entry", name="OPEN",
            pos_profile="Till", balance_details=[{"opening_amount": 4200}])
        profile = frappe._dict(custom_blind_cash_count=0)
        with (
            patch.object(frappe, "get_doc", return_value=opening),
            patch.object(frappe, "get_cached_doc", return_value=profile),
            patch.object(frappe, "session", frappe._dict(user="cashier")),
            patch.object(frappe, "get_roles", return_value=["Cashier"]),
            patch.object(frappe, "_", side_effect=str),
            patch.object(frappe, "throw", side_effect=throw_coded),
        ):
            get = hooked_rpc("frappe.client.get")
            self.assertEqual(get("POS Opening Entry", "OPEN")["balance_details"], [{"opening_amount": 4200}])
            opening.check_permission.assert_called()
            profile.custom_blind_cash_count = 1
            with self.assertRaisesRegex(frappe.PermissionError, "CLOSE-DESK-READ-ONLY") as caught:
                get("POS Opening Entry", "OPEN")
            self.assertNotIn("4200", str(caught.exception))

    def test_client_get_closing_masks_reconciliation_and_error_only_for_blind_reader(self):
        try:
            import frappe
        except ModuleNotFoundError:
            self.skipTest("Requires the Frappe runtime")

        stored = frappe._dict(doctype="POS Closing Entry", name="CLOSE", pos_profile="Till",
            status="Failed", error_message="Expected 993750", payment_reconciliation=[{"expected_amount": 993750}])
        closing = MagicMock()
        closing.as_dict.return_value = stored
        profile = frappe._dict(custom_blind_cash_count=0)
        with (
            patch.object(frappe, "get_doc", return_value=closing),
            patch.object(frappe, "db", MagicMock()),
            patch.object(frappe, "get_cached_doc", return_value=profile),
            patch.object(frappe, "session", frappe._dict(user="cashier")),
            patch.object(frappe, "get_roles", return_value=["Cashier"]),
            patch("ury.ury_pos.till_controls._", side_effect=str),
        ):
            get = hooked_rpc("frappe.client.get")
            self.assertEqual(get(stored.doctype, stored.name), stored)
            profile.custom_blind_cash_count = 1
            visible = get(stored.doctype, stored.name)
            self.assertEqual(visible["status"], "Failed")
            self.assertNotIn("payment_reconciliation", visible)
            self.assertNotIn("993750", json.dumps(visible))
            self.assertIn("manager", visible["error_message"].lower())
            self.assertEqual(stored.payment_reconciliation[0]["expected_amount"], 993750)
            closing.check_permission.assert_called()

    def test_getdoc_opening_refuses_blind_reader_without_returning_balances_or_history(self):
        try:
            import frappe
        except ModuleNotFoundError:
            self.skipTest("Requires the Frappe runtime")
        from frappe.desk.form import load

        stored = frappe._dict(doctype="POS Opening Entry", name="OPEN", pos_profile="Till",
            balance_details=[{"opening_amount": 993750}])
        response = frappe._dict(docs=[])
        profile = frappe._dict(custom_blind_cash_count=0)

        def native_getdoc(doctype, name):
            response.docs.append(stored.copy())
            response.docinfo = frappe._dict(doctype=doctype, name=name, versions=[{"data": "993750"}],
                assignments=[{"description": "Opening amount 993750"}])
            response._link_titles = {"note": "993750"}

        with (
            patch.object(load, "getdoc", side_effect=native_getdoc),
            patch.object(frappe, "response", response),
            patch.object(frappe, "get_cached_doc", return_value=profile),
            patch.object(frappe, "session", frappe._dict(user="cashier")),
            patch.object(frappe, "get_roles", return_value=["Cashier"]),
            patch.object(frappe, "_", side_effect=str),
            patch.object(frappe, "throw", side_effect=throw_coded),
        ):
            get = desk_method("getdoc")
            get(stored.doctype, stored.name)
            self.assertEqual(response.docs[0], stored)
            self.assertIn("993750", response.docinfo.assignments[0]["description"])
            response.clear()
            response.docs = []
            profile.custom_blind_cash_count = 1
            with self.assertRaisesRegex(frappe.PermissionError, "CLOSE-DESK-READ-ONLY"):
                get(stored.doctype, stored.name)
            self.assertNotIn("993750", json.dumps(response))
            self.assertEqual(stored.balance_details[0]["opening_amount"], 993750)

    def test_resource_opening_filters_financials_in_v1_and_v2(self):
        self.assert_resource_projection("POS Opening Entry", {"balance_details": [{"opening_amount": 993750}]})

    def test_resource_closing_filters_financials_in_v1_and_v2(self):
        self.assert_resource_projection("POS Closing Entry", {"payment_reconciliation": [{"expected_amount": 993750}],
            "pos_invoices": [{"grand_total": 993750}], "taxes": [{"amount": 993750}],
            "grand_total": 993750, "net_total": 993750, "total_quantity": 993750,
            "error_message": "Expected drawer 993750"})

    def assert_resource_projection(self, doctype, financials):
        try:
            import frappe
        except ModuleNotFoundError:
            self.skipTest("Requires the Frappe runtime")
        from erpnext.accounts.doctype.pos_opening_entry.pos_opening_entry import POSOpeningEntry
        from frappe.api import v1, v2
        from frappe.model.document import _get_extended_class
        from frappe.utils.response import json_handler
        from ury.hooks import extend_doctype_class
        from ury.ury.class_overrides.pos_closing_entry import CustomPOSClosingEntry

        profile = frappe._dict(custom_blind_cash_count=0)
        data = dict(name="ENTRY", pos_profile="Till", status="Open", **financials)
        with (
            patch.object(frappe, "get_hooks", return_value=extend_doctype_class),
            patch.object(frappe, "get_attr", side_effect=lambda path: getattr(import_module(
                path.rsplit(".", 1)[0]), path.rsplit(".", 1)[1])),
            patch.object(frappe, "get_cached_doc", return_value=profile),
            patch.object(frappe, "db", MagicMock()),
            patch.object(frappe, "session", frappe._dict(user="cashier")),
            patch.object(frappe, "form_dict", frappe._dict()),
            patch.object(frappe, "get_roles", return_value=["Cashier"]),
            patch("ury.ury_pos.till_controls._", side_effect=str),
        ):
            controller = _get_extended_class(POSOpeningEntry if doctype == "POS Opening Entry"
                                             else CustomPOSClosingEntry, doctype)
            for api in (v1, v2):
                for blind in (False, True):
                    with self.subTest(api=api.__name__, blind=blind):
                        profile.custom_blind_cash_count = int(blind)
                        doc = object.__new__(controller)
                        doc.__dict__.update(data, doctype=doctype, flags=frappe._dict(), _table_fieldnames={},
                                            meta=MagicMock(fields=[]))
                        doc.get_valid_dict = lambda **kwargs: frappe._dict(data)
                        doc.check_permission = MagicMock()
                        doc.mask_fields = MagicMock()
                        with patch.object(frappe, "get_doc", return_value=doc):
                            wire = json.loads(json.dumps(api.read_doc(doctype, doc.name), default=json_handler))
                        doc.check_permission.assert_called_once_with("read")
                        self.assertEqual(wire["name"], "ENTRY")
                        if blind:
                            self.assertNotIn("993750", json.dumps(wire))
                            for field in financials.keys() - {"error_message"}:
                                self.assertNotIn(field, wire)
                        else:
                            for field, value in financials.items():
                                self.assertEqual(wire[field], value)
                        self.assertEqual(doc.get(next(iter(financials))), data[next(iter(financials))])

    def test_opening_savedocs_hides_sidebar_metadata_from_blind_operator(self):
        try:
            import frappe
        except ModuleNotFoundError:
            self.skipTest("Requires the Frappe runtime")
        from frappe.desk.form import save

        opening = dict(doctype="POS Opening Entry", name="OPEN", pos_profile="Till")
        response = frappe._dict(docs=[])
        def save_opening(doc, action):
            response.docs.append(dict(opening, balance_details=[{"opening_amount": 993750}]))
            response.docinfo = frappe._dict(**opening, attachments=[{"file_name": "993750.pdf"}], tags="993750")

        with (
            patch.object(frappe, "response", response),
            patch.object(frappe, "get_cached_doc", return_value=frappe._dict(custom_blind_cash_count=1)),
            patch.object(frappe, "session", frappe._dict(user="cashier")),
            patch.object(save, "savedocs", side_effect=save_opening) as saved,
        ):
            desk_method("savedocs")(doc=json.dumps(opening), action="Save")
            saved.assert_called_once()
            self.assertNotIn("993750", json.dumps(response))
            self.assertEqual(response.docs[0]["name"], opening["name"])

    def test_native_invoice_loader_refuses_blind_profile_before_query(self):
        try:
            import frappe
        except ModuleNotFoundError:
            self.skipTest("Requires the Frappe runtime")
        from erpnext.accounts.doctype.pos_closing_entry import pos_closing_entry as native

        profile = frappe._dict(custom_blind_cash_count=0)
        with (
            patch.object(frappe, "has_permission", return_value=True),
            patch.object(frappe, "db", MagicMock()),
            patch.object(frappe, "get_cached_doc", return_value=profile),
            patch.object(frappe, "session", frappe._dict(user="cashier")),
            patch.object(frappe, "get_roles", return_value=["Cashier"]),
            patch.object(frappe, "_", side_effect=str),
            patch.object(frappe, "throw", side_effect=throw_coded),
            patch.object(native, "get_session_invoices", return_value=[]) as query,
            patch.object(native, "get_payments", return_value=[{"amount": 4200}]),
            patch.object(native, "get_taxes", return_value=[]),
        ):
            get = hooked_rpc(native.__name__ + ".get_invoices")
            args = ("2026-01-01", "2026-01-02", "Till", "cashier")
            self.assertEqual(get(*args)["payments"], [{"amount": 4200}])
            query.reset_mock()
            profile.custom_blind_cash_count = 1
            with self.assertRaisesRegex(frappe.PermissionError, "CLOSE-DESK-READ-ONLY") as caught:
                get(*args)
            query.assert_not_called()
            self.assertNotIn("4200", str(caught.exception))

    def test_initial_getdoc_masks_blind_failure_without_writing_the_closing(self):
        self.assert_masked_getdoc(2, "Failed")

    def test_saved_draft_hides_expected_amounts_without_writing_the_closing(self):
        self.assert_masked_getdoc(0, "Draft")

    def assert_masked_getdoc(self, docstatus, status):
        try:
            import frappe
        except ModuleNotFoundError:
            self.skipTest("Requires the Frappe runtime")
        from frappe.desk.form import load
        from frappe.utils.response import json_handler
        from ury.ury.class_overrides.pos_closing_entry import CustomPOSClosingEntry

        stored = dict(name="CLOSE-1", doctype="POS Closing Entry", pos_profile="Till",
                      docstatus=docstatus, status=status, error_message="Posting failed for 993750" if docstatus else "",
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
        response = frappe._dict(docs=[], docinfo=frappe._dict(
            versions=[{"data": "993750"}], comments=[{"content": "Counted 993750"}],
            assignments=[{"owner": "manager", "description": "Count 993750"}],
        ))
        with (
            patch.object(frappe, "get_doc", side_effect=lambda dt, name: profile if dt == "POS Profile" else doc),
            patch.object(frappe, "get_cached_doc", return_value=profile),
            patch.object(frappe, "can_cache_doc", return_value=False),
            patch.object(frappe, "response", response),
            patch.object(frappe, "session", frappe._dict(user="cashier")),
            patch.object(frappe, "_", side_effect=lambda text: text),
            patch("ury.ury_pos.till_controls._", side_effect=lambda text: text),
            patch.object(load, "get_docinfo"), patch.object(load, "set_link_titles"),
            patch.object(frappe, "db", MagicMock()) as db,
        ):
            desk_method("getdoc")(doc.doctype, doc.name)
            wire = json.dumps(response, default=json_handler)
            self.assertNotIn("993750", wire)
            visible = json.loads(wire)["docs"][0]
            self.assertEqual(visible["docstatus"], docstatus)
            self.assertTrue(visible["__onload"]["ury_blind_close_read_only"])
            if docstatus:
                self.assertIn("manager", visible["error_message"].lower())
            db.set_value.assert_not_called()
            self.assertEqual(doc.error_message, stored["error_message"])
            self.assertEqual(doc.payment_reconciliation, [row])
            profile.custom_blind_cash_count = 0
            with patch.object(frappe, "get_roles", return_value=["Accounts Manager"]):
                desk_method("getdoc")(doc.doctype, doc.name)
            self.assertEqual(response.docs[-1].__json__()["grand_total"], stored["grand_total"])

    def test_masked_draft_cannot_be_saved_by_desk_or_directly(self):
        try:
            import frappe
        except ModuleNotFoundError:
            self.skipTest("Requires the Frappe runtime")
        from frappe.desk.form import load, save
        from frappe.model.document import Document
        from ury.ury.class_overrides.pos_closing_entry import CustomPOSClosingEntry

        stored = {"closing_amount": 4200, "expected_amount": 993750}
        draft = object.__new__(CustomPOSClosingEntry)
        draft.__dict__.update(doctype="POS Closing Entry", name="CLOSE", pos_profile="Till",
                              pos_opening_entry="OPEN", docstatus=0, flags=frappe._dict(), error_message=None,
                              _table_fieldnames={}, payment_reconciliation=[stored.copy()])
        draft.check_permission = draft.run_method = draft.apply_fieldlevel_read_permissions = MagicMock()
        draft.add_viewed = draft.add_seen = MagicMock()
        draft.get_all_children = lambda: []
        response = frappe._dict(docs=[])
        profile = frappe._dict(custom_blind_cash_count=1)
        db = MagicMock()
        db.get_value.return_value = "Till"

        def get_doc(arg, name=None):
            if isinstance(arg, dict):
                draft.payment_reconciliation = arg.get("payment_reconciliation", [])
            return draft

        def persist(doc):
            stored["closing_amount"] = next((r["closing_amount"] for r in doc.payment_reconciliation), 0)

        def refuse(message, exc, **kwargs):
            raise exc(message)

        with (
            patch.object(frappe, "get_doc", side_effect=get_doc),
            patch.object(frappe, "get_cached_doc", return_value=profile),
            patch.object(frappe, "throw", side_effect=refuse),
            patch.object(frappe, "_", side_effect=lambda text: text),
            patch.object(frappe, "session", frappe._dict(user="cashier")),
            patch.object(frappe, "response", response), patch.object(frappe, "db", db),
            patch.object(frappe, "can_cache_doc", return_value=False),
            patch.object(load, "get_docinfo"), patch.object(load, "set_link_titles"),
            patch.object(save, "capture_doc"), patch.object(save, "run_onload"),
            patch.object(save, "send_updated_docs"), patch.object(save, "add_data_to_monitor"),
            patch.object(frappe, "msgprint"), patch.object(Document, "_save", autospec=True, side_effect=persist) as write,
        ):
            desk_method("getdoc")(draft.doctype, draft.name)
            payload = response.docs.pop()
            self.assertNotIn("payment_reconciliation", payload)
            for path in ("savedocs", "direct"):
                with self.subTest(path=path):
                    with self.assertRaisesRegex(frappe.PermissionError, "CLOSE-DESK-READ-ONLY") as caught:
                        if path == "savedocs":
                            desk_method("savedocs")(doc=json.dumps(payload), action="Save")
                        else:
                            get_doc(payload).save()
                    self.assertNotIn("993750", str(caught.exception))
                    self.assertEqual(stored["closing_amount"], 4200)
                    write.assert_not_called()

    def test_savedocs_filters_the_native_document_and_docinfo_before_returning(self):
        try:
            import frappe
        except ModuleNotFoundError:
            self.skipTest("Requires the Frappe runtime")
        from frappe.desk.form import save

        payload = {"doctype": "POS Closing Entry", "name": "CLOSE", "pos_profile": "Till", "docstatus": 0}
        profile = frappe._dict(custom_blind_cash_count=0)
        response = frappe._dict(docs=[])
        db = MagicMock()
        db.get_value.return_value = "Till"

        def native_save(doc, action):
            # A policy change during the native action exercises the independent
            # response boundary even though the pre-save check permitted this call.
            profile.custom_blind_cash_count = 1
            response.docs.append(dict(payload, payment_reconciliation=[{"expected_amount": 993750}]))
            response.docinfo = frappe._dict(doctype=payload["doctype"], name=payload["name"],
                versions=[{"data": "993750"}], assignments=[{"description": "Count 993750"}])

        with (
            patch.object(frappe, "response", response), patch.object(frappe, "db", db),
            patch.object(frappe, "session", frappe._dict(user="cashier")),
            patch.object(frappe, "get_roles", return_value=["Cashier"]),
            patch.object(frappe, "get_cached_doc", return_value=profile),
            patch.object(save, "savedocs", side_effect=native_save) as native,
        ):
            desk_method("savedocs")(doc=json.dumps(payload), action="Save")
            native.assert_called_once()
            self.assertNotIn("993750", json.dumps(response))
            self.assertEqual(response.docs[0]["name"], payload["name"])

    def test_sidebar_docinfo_applies_blind_policy_and_preserves_nonblind_history(self):
        self.assert_sidebar_policy("POS Closing Entry")

    def test_opening_sidebar_masks_versions_and_assignments_for_blind_reader(self):
        self.assert_sidebar_policy("POS Opening Entry")

    def assert_sidebar_policy(self, doctype):
        try:
            import frappe
        except ModuleNotFoundError:
            self.skipTest("Requires the Frappe runtime")
        from frappe.desk.form import load

        profile = frappe._dict(custom_blind_cash_count=1)
        doc = frappe._dict(doctype=doctype, name="ENTRY-1", pos_profile="Till")
        response = frappe._dict()
        db = MagicMock()
        db.get_value.return_value = doc.pos_profile
        with ExitStack() as stack:
            # Exercise the real Desk metadata response builder with site queries stubbed.
            for fn in ("_get_communications", "get_doc_permissions",
                       "get_view_logs", "get_additional_timeline_content", "get_milestones",
                       "is_document_followed", "get_document_email", "update_user_info"):
                stack.enter_context(patch.object(load, fn, return_value=[]))
            stack.enter_context(patch.object(load, "get_tags", return_value="drawer-993750"))
            stack.enter_context(patch.object(load, "get_attachments", return_value=[
                {"file_name": "drawer-993750.pdf", "file_url": "/private/files/drawer-993750.pdf"}]))
            stack.enter_context(patch.object(load, "get_assignments", return_value=[
                {"owner": "manager", "description": "Expected drawer 993750"}]))
            stack.enter_context(patch("frappe.share._get_users", return_value=[]))
            stack.enter_context(patch.object(load, "get_versions", return_value=[{"data": "993750"}]))
            stack.enter_context(patch.object(load, "get_document_comments", return_value=[
                frappe._dict(comment_type="Info", content="Variance 993750")]))
            read = stack.enter_context(patch.object(frappe, "get_lazy_doc", return_value=doc))
            stack.enter_context(patch.object(frappe, "get_cached_doc", return_value=profile))
            stack.enter_context(patch.object(frappe, "get_roles", return_value=["Cashier"]))
            stack.enter_context(patch.object(frappe, "db", db))
            stack.enter_context(patch.object(frappe, "response", response))
            stack.enter_context(patch.object(frappe, "session", frappe._dict(user="cashier")))
            for blind in (False, True):
                profile.custom_blind_cash_count = int(blind)
                desk_method("get_docinfo")(doctype=doc.doctype, name=doc.name)
                wire = json.dumps(response.docinfo)
                if blind:
                    self.assertNotIn("993750", wire)
                else:
                    self.assertIn("993750", wire)
                self.assertEqual(response.docinfo.name, doc.name)
            read.assert_any_call(doc.doctype, doc.name, check_permission=True)

    def test_cancellation_retry_distinguishes_own_open_shift_from_other_open_shift(self):
        try:
            import frappe
        except ModuleNotFoundError:
            self.skipTest("Requires the Frappe runtime")
        from erpnext.accounts.doctype.pos_closing_entry import pos_closing_entry as native
        from ury.ury.class_overrides.pos_closing_entry import CustomPOSClosingEntry
        from ury.ury_pos import till_controls as tc

        opening = frappe._dict(name="OPEN-A", status="Open", pos_profile="Till", docstatus=1)
        profile = frappe._dict(name="Till")
        closing = object.__new__(CustomPOSClosingEntry)
        closing.__dict__.update(name="CLOSE", doctype="POS Closing Entry", pos_profile="Till",
                                pos_opening_entry=opening.name, docstatus=2, status="Failed",
                                owner="cashier", flags=frappe._dict(), error_message="failed")
        closing.check_permission = MagicMock()
        closing._run_consolidation_retry = MagicMock()
        opens = [opening.name]

        def exists(doctype, filters):
            self.assertEqual(doctype, "POS Opening Entry")
            self.assertEqual((filters["pos_profile"], filters["status"]), ("Till", "Open"))
            excluded = filters.get("name", [None, None])[1]
            return next((name for name in opens if name != excluded), None)

        with (
            patch.object(frappe, "session", frappe._dict(user="cashier")),
            patch.object(frappe, "db", MagicMock()) as db,
            patch.object(frappe, "get_doc", side_effect=lambda dt, name, **kw: profile if dt == "POS Profile" else closing),
            patch.object(native, "_", side_effect=lambda text: text),
            patch.object(frappe, "bold", side_effect=str),
            patch.object(frappe, "throw", side_effect=frappe.ValidationError("Open shift")),
            patch.object(tc, "_lock_opening_entry_for_close", return_value=opening),
            patch.object(frappe, "has_permission", return_value=True),
            patch.object(tc, "_require_opening_read"), patch.object(tc, "_require_recovery_operator"),
            patch.object(tc, "_may_retry_till_close", return_value=True),
            patch.object(tc, "_is_blind_masked_for_user", return_value=False),
            patch.object(tc, "_close_status_payload", return_value={}),
            patch("ury.ury_pos.business_date.publish_shift_close"),
        ):
            db.exists.side_effect = exists
            # The native predicate really refuses even the original, still-open shift.
            with self.assertRaises(frappe.ValidationError):
                native.POSClosingEntry.check_pce_is_cancellable(closing)
            opens.append("OPEN-B")
            with self.assertRaises(frappe.ValidationError):
                tc.retry_till_close(opening.name, pos_closing_entry=closing.name)
            closing._run_consolidation_retry.assert_not_called()
            opens.remove("OPEN-B")
            tc.retry_till_close(opening.name, pos_closing_entry=closing.name)
            closing._run_consolidation_retry.assert_called_once_with()
            self.assertEqual(closing.check_permission.call_count, 2)
            closing.check_permission.assert_called_with("cancel")

    def test_retry_permission_denial_masks_private_details_for_opening_only_reader(self):
        try:
            import frappe
        except ModuleNotFoundError:
            self.skipTest("Requires the Frappe runtime")
        from frappe.api import ApiVersion
        from frappe.utils.response import as_json
        from ury.ury_pos import till_controls as tc

        opening = frappe._dict(name="OPEN", status="Open", pos_profile="Till", docstatus=1)
        profile = frappe._dict(name="Till", custom_blind_cash_count=0)
        closing = MagicMock()
        closing.name = "CLOSE"
        closing.pos_opening_entry = opening.name
        closing.owner, closing.docstatus, closing.status = "cashier", 1, "Failed"
        invoice = "PRIVATE-INVOICE-0091"
        denial = frappe.PermissionError(f"Access denied for {invoice}")
        local = frappe._dict(response=frappe._dict(), message_log=[])

        def deny_posting():
            frappe.flags.error_message = str(denial)
            frappe.local.message_log.append({"message": str(denial)})
            raise denial

        closing._run_consolidation_retry.side_effect = deny_posting
        with (
            patch.object(tc, "_lock_opening_entry_for_close", return_value=opening),
            patch.object(tc, "_blocking_closing", return_value=closing),
            patch.object(tc, "_check_profile_access"),
            patch.object(tc, "_", side_effect=str),
            patch.object(frappe, "session", frappe._dict(user=closing.owner)),
            patch.object(frappe, "get_roles", return_value=["URY Cashier"]),
            patch.object(frappe, "get_doc", side_effect=lambda dt, *a, **kw: profile if dt == "POS Profile" else closing),
            patch.object(frappe, "has_permission", side_effect=lambda dt, *a, **kw: dt == "POS Opening Entry"),
            patch.object(frappe, "flags", frappe._dict()), patch.object(frappe, "local", local),
            patch.object(frappe, "debug_log", []), patch.object(frappe, "error_log", []),
            patch("frappe.api.get_api_version", return_value=ApiVersion.V1),
        ):
            with self.assertRaises(frappe.PermissionError) as caught:
                tc.retry_till_close(opening.name)
            closing._run_consolidation_retry.assert_called_once_with()
            surfaces = {
                "exception": str(caught.exception),
                "flag": frappe.flags.error_message,
                "messages": local.message_log,
                "response": as_json().get_data(as_text=True),
            }
            for surface, value in surfaces.items():
                with self.subTest(surface=surface):
                    self.assertNotIn(invoice, str(value))
