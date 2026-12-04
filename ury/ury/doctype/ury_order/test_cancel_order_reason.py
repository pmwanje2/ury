"""Void-reason regression tests; database and table/KOT writes are isolated.

Site-less: a stdlib stub stands in for frappe only while ury_order is
imported. Ported from the Maximus fork #2 (9dcd3126), #19 (dfe89af4) and #67
(a6923e82, 7fb8f5f6, 59e5cd67). Each refusal is a ``ValidationError`` that
carries a stable ``URY_VOID_REASON_*`` id; denials stay ``PermissionError``.
"""

import sys
import unittest
from types import ModuleType, SimpleNamespace
from unittest.mock import MagicMock, patch


def _site_less_frappe():
    """The modules ury_order imports at load time. No bench and no frappe."""
    framework = MagicMock()
    framework.PermissionError = type("PermissionError", (Exception,), {})
    framework.ValidationError = type("ValidationError", (Exception,), {})
    framework._ = lambda *messages: messages[0]
    framework.whitelist = lambda *args, **kwargs: (lambda function: function)
    framework.cache = MagicMock()
    exceptions = ModuleType("frappe.exceptions")
    exceptions.ValidationError = framework.ValidationError
    framework.exceptions = exceptions

    def throw(message, exception=None, **kwargs):
        raise (exception or framework.ValidationError)(message)

    framework.throw = throw

    utils = ModuleType("frappe.utils")
    utils.cint = lambda value: int(value or 0)
    utils.flt = lambda value: float(value or 0)
    utils.get_datetime = lambda value: value
    utils.get_system_timezone = lambda: "Africa/Kampala"
    utils.now_datetime = lambda: None
    document = ModuleType("frappe.model.document")
    document.Document = object
    model = ModuleType("frappe.model")
    model.document = document
    queries = ModuleType("erpnext.controllers.queries")
    queries.item_query = MagicMock()
    controllers = ModuleType("erpnext.controllers")
    controllers.queries = queries
    erpnext = ModuleType("erpnext")
    erpnext.controllers = controllers
    pos_api = ModuleType("ury.ury_pos.api")
    pos_api.getBranch = MagicMock(return_value="Branch A")
    pos_api.getBranchRoom = MagicMock(return_value="Main Hall")
    pos_api.getRoom = MagicMock(return_value=[{"name": "Main Hall"}])
    pos_api.posOpening = MagicMock(return_value=0)
    kot = ModuleType("ury.ury.api.ury_kot_generate")
    kot._execute_kot = MagicMock()
    kot.process_items_for_cancel_kot = MagicMock()
    # version-16 ury_order imports these at load time.
    reservations = ModuleType("ury.ury.api.ury_order_reservation_service")
    for attribute in ("_line_key", "_line_ref", "reconcile_order_reservations", "release_order_reservations",
                      "resolve_production_context", "_warehouse_for_context"):
        setattr(reservations, attribute, MagicMock())
    stock_policy = ModuleType("ury.ury.api.ury_stock_policy")
    stock_policy.get_branch_stock_policy = MagicMock()
    alerts = ModuleType("ury.ury.doctype.alert_settings.alert_settings")
    alerts.get_alert_rule = MagicMock(return_value=None)
    notifications = ModuleType("ury.ury.api.ury_kot_notification")
    notifications.create_system_notification = MagicMock()
    notifications.get_users_with_role = MagicMock(return_value=[])
    default_customer = ModuleType("ury.ury_pos.default_customer")
    default_customer.get_default_customer_config = MagicMock(return_value={})
    default_customer.resolve_default_customer = MagicMock()
    modules = {
        "frappe": framework,
        "frappe.exceptions": exceptions,
        "frappe.utils": utils,
        "frappe.model": model,
        "frappe.model.document": document,
        "erpnext": erpnext,
        "erpnext.controllers": controllers,
        "erpnext.controllers.queries": queries,
        "ury.ury_pos.api": pos_api,
        "ury.ury.api.ury_kot_generate": kot,
        "ury.ury.api.ury_order_reservation_service": reservations,
        "ury.ury.api.ury_stock_policy": stock_policy,
        "ury.ury.doctype.alert_settings.alert_settings": alerts,
        "ury.ury.api.ury_kot_notification": notifications,
        "ury.ury_pos.default_customer": default_customer,
    }
    return framework, modules


_framework, _modules = _site_less_frappe()
with patch.dict(sys.modules, _modules):
    from ury.ury_pos import void_events
    from ury.ury.api import table_lifecycle
    from ury.ury.doctype.ury_order import ury_order

# Tests assert these exception types. They are the stub, never installed frappe.
frappe = _framework


class TestCancelOrderReason(unittest.TestCase):
    def setUp(self):
        self.invoice = MagicMock()
        self.invoice.name = "POS-INV-001"
        self.invoice.branch = "Test Branch"
        self.invoice.restaurant_table = "T1"
        self.invoice.docstatus = 0
        self.invoice.get = lambda key, default=None: vars(self.invoice).get(key, default)
        self.framework = MagicMock()
        self.framework.PermissionError = frappe.PermissionError
        self.framework.get_doc.return_value = self.invoice
        self.framework.has_permission.return_value = True
        self.framework.session.user = "manager@example.com"
        self.framework.throw.side_effect = self.throw
        self.set_cancel_reason_field(length=0)
        self.release = MagicMock()
        self.kot = MagicMock()
        self.reservations = MagicMock()
        self.count_delta = MagicMock()
        availability = ModuleType("ury.ury.api.ury_availability")
        availability.apply_count_delta = self.count_delta
        self.enterContext(patch.dict(sys.modules, {
            availability.__name__: availability, table_lifecycle.__name__: table_lifecycle,
            void_events.__name__: void_events,
        }))
        self.enterContext(patch.object(ury_order._void_ops, "has_sent_kot_for_invoice", return_value=False))
        self.enterContext(patch.object(ury_order._void_ops, "_active_pos_reasons", return_value=[]))
        self.enterContext(patch.object(table_lifecycle, "table_policy", return_value={}))
        for target, replacement in (
            ("frappe", self.framework),
            ("_", lambda message: message),
            ("getBranch", lambda: "Test Branch"),
            ("release_merge_cluster_tables", self.release),
            ("cancel_kot", self.kot),
            ("release_order_reservations", self.reservations),
            ("get_alert_rule", lambda *args, **kwargs: None),
        ):
            self.enterContext(patch.object(ury_order, target, replacement))


    def set_cancel_reason_field(self, length=0, missing=False, broken=False):
        self.framework.get_meta.side_effect = None
        if broken:
            self.framework.get_meta.side_effect = RuntimeError("meta unavailable")
            return
        field = None if missing else SimpleNamespace(length=length)
        meta = MagicMock()

        def get_field(name):
            if name != "cancel_reason":
                return None
            return field

        meta.get_field.side_effect = get_field
        self.framework.get_meta.return_value = meta

    @staticmethod
    def throw(message, exception=frappe.ValidationError, **kwargs):
        raise exception(message)

    def assert_no_mutation(self):
        self.release.assert_not_called()
        self.kot.assert_not_called()
        self.reservations.assert_not_called()
        self.count_delta.assert_not_called()
        self.assertEqual(self.invoice.method_calls, [])
        # Reading the configured list is not a table, KOT, or invoice write.
        db_writes = [call[0] for call in self.framework.db.method_calls if call[0] != "get_value"]
        self.assertEqual(db_writes, [])

    def set_void_reasons(self, raw):
        self.invoice.pos_profile = "Till A"
        self.framework.db.get_value.side_effect = None
        self.framework.db.get_value.return_value = raw

    def assert_invalid_reasons(self, reasons):
        for reason in reasons:
            with self.subTest(reason=reason):
                self.release.reset_mock()
                self.reservations.reset_mock()
                self.count_delta.reset_mock()
                self.kot.reset_mock()
                self.invoice.reset_mock()
                self.framework.db.reset_mock()
                try:
                    with self.assertRaisesRegex(
                        frappe.ValidationError, "URY_VOID_REASON_TOO_SHORT.*at least 4 characters"
                    ):
                        ury_order.cancel_order(self.invoice.name, reason)
                finally:
                    # Even a thrown error is too late if the release already committed.
                    self.assert_no_mutation()

    def test_blank_reason_is_refused_before_release(self):
        self.assert_invalid_reasons(("", " ", "\t\r\n"))

    def test_short_trimmed_reason_is_refused_before_release(self):
        self.assert_invalid_reasons(("a", "ab", "abc", "  abc \t"))

    def test_non_string_reason_is_refused_before_release(self):
        self.assert_invalid_reasons((None, 1234, False, [], {}, b"Wrong order"))

    def test_submitted_invoice_is_refused_and_must_use_return(self):
        self.invoice.docstatus = 1
        with self.assertRaisesRegex(frappe.ValidationError, "POS-VOID-CLOSED-USE-RETURN"):
            ury_order.cancel_order(self.invoice.name, "Void")
        self.assert_no_mutation()

    def test_walk_in_invoice_also_requires_a_reason(self):
        self.invoice.restaurant_table = None
        self.assert_invalid_reasons(("abc",))

    def test_four_trimmed_characters_are_accepted_and_stored(self):
        self.invoice.docstatus = 0
        self.invoice.reset_mock()
        self.release.reset_mock()
        self.reservations.reset_mock()
        ury_order.cancel_order(self.invoice.name, " \tVoid\n ")
        self.invoice.db_set.assert_called_with("cancel_reason", "Void")
        self.release.assert_called_once_with("T1", commit=False)

    def test_cancel_permission_denial_precedes_reason_validation(self):
        self.framework.has_permission.return_value = False
        with self.assertRaises(frappe.PermissionError):
            ury_order.cancel_order(self.invoice.name, "x")
        self.framework.has_permission.assert_called_once_with("POS Invoice", "cancel", doc=self.invoice)
        self.assert_no_mutation()

    def test_branch_denial_precedes_reason_validation(self):
        self.invoice.branch = "Other Branch"
        with self.assertRaises(frappe.PermissionError):
            ury_order.cancel_order(self.invoice.name, "x")
        self.assert_no_mutation()

    def test_reason_longer_than_the_field_is_refused_before_any_side_effect(self):
        cases = (
            {"length": 12, "reason": "x" * 13, "limit": 12},
            {"length": 0, "reason": "x" * 141, "limit": 140},
            {"missing": True, "reason": "x" * 141, "limit": 140},
            {"broken": True, "reason": "x" * 141, "limit": 140},
            {"length": 140, "reason": "  " + ("x" * 141) + "\n", "limit": 140},
            {"length": 0, "reason": "x" * 141, "limit": 140, "table": None},
        )
        for case in cases:
            with self.subTest(**case):
                self.release.reset_mock()
                self.reservations.reset_mock()
                self.kot.reset_mock()
                self.invoice.reset_mock()
                self.framework.db.reset_mock()
                self.invoice.docstatus = case.get("docstatus", 0)
                self.invoice.restaurant_table = case.get("table", "T1")
                self.set_cancel_reason_field(
                    length=case.get("length", 0),
                    missing=case.get("missing", False),
                    broken=case.get("broken", False),
                )
                try:
                    with self.assertRaisesRegex(
                        frappe.ValidationError,
                        f"URY_VOID_REASON_TOO_LONG.*cannot be longer than {case['limit']} characters",
                    ):
                        ury_order.cancel_order(self.invoice.name, case["reason"])
                finally:
                    self.assert_no_mutation()

    def test_reason_at_the_field_length_is_accepted_and_stored(self):
        cases = (
            {"length": 12, "reason": "  " + ("y" * 12) + "\t", "stored": "y" * 12},
            {"length": 0, "reason": "z" * 140, "stored": "z" * 140},
            {"missing": True, "reason": "\n" + ("z" * 140) + " ", "stored": "z" * 140},
        )
        for case in cases:
            with self.subTest(**case):
                self.invoice.docstatus = 0
                self.invoice.restaurant_table = "T1"
                self.invoice.reset_mock()
                self.release.reset_mock()
                self.reservations.reset_mock()
                self.kot.reset_mock()
                self.set_cancel_reason_field(
                    length=case.get("length", 0),
                    missing=case.get("missing", False),
                )
                ury_order.cancel_order(self.invoice.name, case["reason"])
                self.invoice.db_set.assert_called_with("cancel_reason", case["stored"])
                self.release.assert_called_once_with("T1", commit=False)
                self.framework.get_meta.assert_called_with("POS Invoice")


    def test_unlisted_reason_is_refused_before_table_or_kot(self):
        self.set_void_reasons("Guest changed mind\nKitchen error\n")
        for reason in ("Not a listed reason", "kitchen error", None, "Other:abc"):
            with self.subTest(reason=reason):
                self.release.reset_mock()
                self.reservations.reset_mock()
                self.kot.reset_mock()
                self.invoice.reset_mock()
                self.framework.db.reset_mock()
                self.set_void_reasons("Guest changed mind\nKitchen error\n")
                try:
                    with self.assertRaisesRegex(frappe.ValidationError, "URY_VOID_REASON_NOT_CONFIGURED"):
                        ury_order.cancel_order(self.invoice.name, reason)
                finally:
                    self.assert_no_mutation()

    def test_listed_reason_is_accepted_and_stored_exactly(self):
        cases = (
            ("Bad", "Bad"),
            ("  Kitchen error  ", "Kitchen error"),
        )
        for submitted, stored in cases:
            with self.subTest(submitted=submitted):
                self.invoice.docstatus = 0
                self.invoice.restaurant_table = "T1"
                self.invoice.reset_mock()
                self.release.reset_mock()
                self.reservations.reset_mock()
                self.kot.reset_mock()
                self.framework.db.reset_mock()
                self.set_void_reasons("  Kitchen error  \nBad\n")
                ury_order.cancel_order(self.invoice.name, submitted)
                self.framework.db.get_value.assert_called_with(
                    "POS Profile", "Till A", "custom_void_reasons"
                )
                self.invoice.db_set.assert_called_with("cancel_reason", stored)
                self.release.assert_called_once_with("T1", commit=False)

    def test_other_without_a_note_is_refused_before_release(self):
        for reason in ("Other", "Other:", "Other: ", "Other: abc", "Other:\tabc", "Other:late order", "Other:ab"):
            with self.subTest(reason=reason):
                self.release.reset_mock()
                self.reservations.reset_mock()
                self.kot.reset_mock()
                self.invoice.reset_mock()
                self.framework.db.reset_mock()
                self.set_void_reasons("Kitchen error")
                try:
                    with self.assertRaisesRegex(frappe.ValidationError, "URY_VOID_REASON_NOT_CONFIGURED"):
                        ury_order.cancel_order(self.invoice.name, reason)
                finally:
                    self.assert_no_mutation()

    def test_other_with_a_note_is_accepted_and_stored_exactly(self):
        self.invoice.reset_mock()
        self.release.reset_mock()
        self.reservations.reset_mock()
        self.set_void_reasons("Kitchen error")
        ury_order.cancel_order(self.invoice.name, "  Other: late order  ")
        self.invoice.db_set.assert_called_with("cancel_reason", "Other: late order")
        self.release.assert_called_once_with("T1", commit=False)

    def test_empty_list_keeps_the_four_character_rule(self):
        for raw in ("", " \n\t", None):
            with self.subTest(raw=raw):
                self.release.reset_mock()
                self.reservations.reset_mock()
                self.count_delta.reset_mock()
                self.kot.reset_mock()
                self.invoice.reset_mock()
                self.framework.db.reset_mock()
                self.set_void_reasons(raw)
                try:
                    with self.assertRaisesRegex(frappe.ValidationError, "URY_VOID_REASON_TOO_SHORT.*at least 4 characters"):
                        ury_order.cancel_order(self.invoice.name, "abc")
                finally:
                    self.assert_no_mutation()
                self.invoice.reset_mock()
                self.release.reset_mock()
                self.reservations.reset_mock()
                ury_order.cancel_order(self.invoice.name, " Void ")
                self.invoice.db_set.assert_called_with("cancel_reason", "Void")

    def set_void_reason_field_present(self, present):
        invoice_meta = self.framework.get_meta.return_value
        profile_meta = MagicMock()
        profile_meta.has_field.return_value = present

        def get_meta(doctype, *args, **kwargs):
            if doctype == "POS Profile":
                return profile_meta
            return invoice_meta

        self.framework.get_meta.side_effect = get_meta
        return profile_meta

    def test_missing_void_reason_field_keeps_the_four_character_rule(self):
        self.invoice.pos_profile = "Till A"
        profile_meta = self.set_void_reason_field_present(False)
        with self.assertRaisesRegex(frappe.ValidationError, "URY_VOID_REASON_TOO_SHORT.*at least 4 characters"):
            ury_order.cancel_order(self.invoice.name, "abc")
        self.assert_no_mutation()
        self.framework.get_meta.assert_any_call("POS Profile")
        profile_meta.has_field.assert_called_with("custom_void_reasons")
        self.framework.db.get_value.assert_not_called()
        self.invoice.reset_mock()
        self.release.reset_mock()
        self.reservations.reset_mock()
        ury_order.cancel_order(self.invoice.name, "Void")
        self.invoice.db_set.assert_called_with("cancel_reason", "Void")
        self.release.assert_called_once_with("T1", commit=False)

    def test_void_reason_read_error_is_not_treated_as_free_text(self):
        self.invoice.pos_profile = "Till A"
        self.set_void_reason_field_present(True)
        self.framework.db.get_value.side_effect = RuntimeError("database unavailable")
        with self.assertRaises(RuntimeError):
            ury_order.cancel_order(self.invoice.name, "Void")
        self.assert_no_mutation()

    def test_refusal_names_the_configured_reasons(self):
        self.set_void_reasons("Guest changed mind\nKitchen error\n")
        with self.assertRaises(frappe.ValidationError) as caught:
            ury_order.cancel_order(self.invoice.name, "Not a listed reason")
        message = str(caught.exception)
        self.assertIn("URY_VOID_REASON_NOT_CONFIGURED", message)
        self.assertIn("Guest changed mind", message)
        self.assertIn("Kitchen error", message)
        self.assert_no_mutation()

    def test_permission_refusal_still_precedes_void_reason_lookup(self):
        self.set_void_reasons("Kitchen error")
        self.framework.has_permission.return_value = False
        with self.assertRaises(frappe.PermissionError):
            ury_order.cancel_order(self.invoice.name, "Not a listed reason")
        self.framework.db.get_value.assert_not_called()
        self.assert_no_mutation()
