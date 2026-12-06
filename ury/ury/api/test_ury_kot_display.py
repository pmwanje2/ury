import frappe
from frappe.tests.utils import FrappeTestCase
from unittest.mock import patch, MagicMock
from datetime import datetime
from ury.ury.api.ury_kot_display import (
    confirm_cancel_kot,
    serve_kot,
    _get_cancel_confirmed_original_kots,
)


class TestServeKotBlocksCancelled(FrappeTestCase):

    @patch("ury.ury.api.ury_kot_display.frappe.db.set_value")
    @patch("ury.ury.api.ury_kot_display.frappe.has_permission")
    @patch("ury.ury.api.ury_kot_display.frappe.get_doc")
    @patch("ury.ury.api.ury_kot_display.frappe.request", None)
    def test_serve_rejects_cancelled_kot(self, mock_get_doc, mock_has_permission, mock_set_value):
        mock_doc = MagicMock()
        mock_doc.type = "Cancelled"
        mock_get_doc.return_value = mock_doc
        mock_has_permission.return_value = True

        with self.assertRaisesRegex(frappe.ValidationError, "KOT has been cancelled and cannot be served"):
            serve_kot("KOT-001")

        mock_set_value.assert_not_called()
        mock_doc.db_set.assert_not_called()

    @patch("ury.ury.api.ury_kot_display.frappe.db.set_value")
    @patch("ury.ury.api.ury_kot_display.frappe.has_permission")
    @patch("ury.ury.api.ury_kot_display.frappe.get_doc")
    @patch("ury.ury.api.ury_kot_display.frappe.request", None)
    def test_serve_rejects_partially_cancelled_kot(self, mock_get_doc, mock_has_permission, mock_set_value):
        mock_doc = MagicMock()
        mock_doc.type = "Partially cancelled"
        mock_get_doc.return_value = mock_doc
        mock_has_permission.return_value = True

        with self.assertRaisesRegex(frappe.ValidationError, "KOT has been cancelled and cannot be served"):
            serve_kot("KOT-001")

        mock_set_value.assert_not_called()
        mock_doc.db_set.assert_not_called()

    @patch("ury.ury.api.ury_kot_display.get_datetime")
    @patch("ury.ury.api.ury_kot_display.frappe.db.set_value")
    @patch("ury.ury.api.ury_kot_display.frappe.has_permission")
    @patch("ury.ury.api.ury_kot_display.frappe.get_doc")
    @patch("ury.ury.api.ury_kot_display.frappe.request", None)
    def test_serve_allows_non_cancelled_kot(self, mock_get_doc, mock_has_permission, mock_set_value, mock_get_datetime):
        mock_doc = MagicMock()
        mock_doc.type = "New Order"
        mock_doc.creation = datetime(2024, 1, 1)
        mock_get_doc.return_value = mock_doc
        mock_get_datetime.return_value = datetime(2024, 1, 1, 0, 5)
        mock_has_permission.return_value = True

        serve_kot("KOT-001")

        # One document write (db_set) so Value Change notifications and on_change run.
        mock_doc.db_set.assert_called_once()
        self.assertEqual(mock_doc.db_set.call_args.args[0]["order_status"], "Served")
        mock_set_value.assert_not_called()


class TestGetCancelConfirmedOriginalKots(FrappeTestCase):

    @patch("ury.ury.api.ury_kot_display.frappe.get_all")
    def test_collects_and_splits_original_kot_names(self, mock_get_all):
        mock_get_all.return_value = [
            {"original_kot": "KOT-001,KOT-002"},
            {"original_kot": "KOT-003"},
            {"original_kot": None},
        ]

        result = _get_cancel_confirmed_original_kots("Branch A")

        self.assertEqual(result, {"KOT-001", "KOT-002", "KOT-003"})
        filters = mock_get_all.call_args.kwargs["filters"]
        self.assertEqual(filters["branch"], "Branch A")
        self.assertNotIn("verified", filters)
        self.assertEqual(filters["type"], ["in", ["Cancelled", "Partially cancelled"]])

    @patch("ury.ury.api.ury_kot_display.frappe.get_all")
    def test_no_cancel_confirmed_kots_returns_empty_set(self, mock_get_all):
        mock_get_all.return_value = []

        result = _get_cancel_confirmed_original_kots("Branch A")

        self.assertEqual(result, set())


class TestURYKOTDisplaySEC06(FrappeTestCase):
    def setUp(self):
        super().setUp()
        exists = patch("ury.ury.api.ury_kot_display.frappe.db.exists", return_value=True)
        exists.start()
        self.addCleanup(exists.stop)


    @patch("ury.ury.api.ury_kot_display.frappe.db.set_value")
    @patch("ury.ury.api.ury_kot_display.getBranch")
    @patch("ury.ury.api.ury_kot_display.frappe.has_permission")
    @patch("ury.ury.api.ury_kot_display.frappe.get_doc")
    @patch("ury.ury.api.ury_kot_display.frappe.get_roles")
    @patch("ury.ury.api.ury_kot_display.frappe.session")
    def test_normal_user_without_manager_role(self, mock_session, mock_get_roles, mock_get_doc, mock_has_permission, mock_get_branch, mock_set_value):
        mock_session.user = "normal_user@test.com"
        mock_get_roles.return_value = ["Cashier"]
        
        with self.assertRaisesRegex(frappe.PermissionError, "Only a manager can confirm a cancelled KOT"):
            confirm_cancel_kot("KOT-001")

    @patch("ury.ury.api.ury_kot_display.frappe.db.set_value")
    @patch("ury.ury.api.ury_kot_display.getBranch")
    @patch("ury.ury.api.ury_kot_display.frappe.has_permission")
    @patch("ury.ury.api.ury_kot_display.frappe.get_doc")
    @patch("ury.ury.api.ury_kot_display.frappe.get_roles")
    @patch("ury.ury.api.ury_kot_display.frappe.session")
    def test_manager_success(self, mock_session, mock_get_roles, mock_get_doc, mock_has_permission, mock_get_branch, mock_set_value):
        mock_session.user = "manager@test.com"
        mock_get_roles.return_value = ["URY Manager"]
        
        mock_doc = MagicMock()
        mock_doc.branch = "Branch A"
        mock_get_doc.return_value = mock_doc
        
        mock_has_permission.return_value = True
        mock_get_branch.return_value = "Branch A"
        
        confirm_cancel_kot("KOT-001")
        
        # Verify set_value was called to set verified and verified_by
        self.assertEqual(mock_set_value.call_count, 2)
        mock_set_value.assert_any_call("URY KOT", "KOT-001", "verified", 1)
        mock_set_value.assert_any_call("URY KOT", "KOT-001", "verified_by", "manager@test.com")

    @patch("ury.ury.api.ury_kot_display.frappe.db.set_value")
    @patch("ury.ury.api.ury_kot_display.getBranch")
    @patch("ury.ury.api.ury_kot_display.frappe.has_permission")
    @patch("ury.ury.api.ury_kot_display.frappe.get_doc")
    @patch("ury.ury.api.ury_kot_display.frappe.get_roles")
    @patch("ury.ury.api.ury_kot_display.frappe.session")
    def test_document_permission_fails(self, mock_session, mock_get_roles, mock_get_doc, mock_has_permission, mock_get_branch, mock_set_value):
        mock_session.user = "manager@test.com"
        mock_get_roles.return_value = ["URY Manager"]
        
        mock_doc = MagicMock()
        mock_get_doc.return_value = mock_doc
        
        mock_has_permission.return_value = False # Document permission denied
        
        with self.assertRaisesRegex(frappe.PermissionError, "You do not have permission to modify this KOT"):
            confirm_cancel_kot("KOT-001")

    @patch("ury.ury.api.ury_kot_display.frappe.db.set_value")
    @patch("ury.ury.api.ury_kot_display.getBranch")
    @patch("ury.ury.api.ury_kot_display.frappe.has_permission")
    @patch("ury.ury.api.ury_kot_display.frappe.get_doc")
    @patch("ury.ury.api.ury_kot_display.frappe.get_roles")
    @patch("ury.ury.api.ury_kot_display.frappe.session")
    def test_branch_permission_fails(self, mock_session, mock_get_roles, mock_get_doc, mock_has_permission, mock_get_branch, mock_set_value):
        mock_session.user = "manager@test.com"
        mock_get_roles.return_value = ["URY Manager"]
        
        mock_doc = MagicMock()
        mock_doc.branch = "Branch B"
        mock_get_doc.return_value = mock_doc
        
        mock_has_permission.return_value = True
        mock_get_branch.return_value = "Branch A" # Mismatched branch
        
        with self.assertRaisesRegex(frappe.PermissionError, "You do not have permission to modify KOTs from other branches"):
            confirm_cancel_kot("KOT-001")

    @patch("ury.ury.api.ury_kot_display.frappe.db.set_value")
    @patch("ury.ury.api.ury_kot_display.getBranch")
    @patch("ury.ury.api.ury_kot_display.frappe.has_permission")
    @patch("ury.ury.api.ury_kot_display.frappe.get_doc")
    @patch("ury.ury.api.ury_kot_display.frappe.get_roles")
    @patch("ury.ury.api.ury_kot_display.frappe.session")
    def test_administrator_bypasses_branch(self, mock_session, mock_get_roles, mock_get_doc, mock_has_permission, mock_get_branch, mock_set_value):
        mock_session.user = "Administrator"
        mock_get_roles.return_value = ["Administrator"]
        
        mock_doc = MagicMock()
        mock_doc.branch = "Branch C"
        mock_get_doc.return_value = mock_doc
        
        mock_has_permission.return_value = True
        mock_get_branch.side_effect = frappe.ValidationError("No branch")
        
        confirm_cancel_kot("KOT-001")
        
        # Verify set_value was called to set verified and verified_by
        self.assertEqual(mock_set_value.call_count, 2)
        mock_set_value.assert_any_call("URY KOT", "KOT-001", "verified", 1)
        mock_set_value.assert_any_call("URY KOT", "KOT-001", "verified_by", "Administrator")


class TestLegacyStationSettings(FrappeTestCase):
    def test_legacy_department_does_not_block_valid_device_update(self):
        from ury.ury.api import ury_kot_display as api
        unit = frappe.get_doc({"doctype": "URY Production Unit", "name": "Kitchen", "branch": "East",
                               "company": "Alpha", "production": "Kitchen"})
        with patch.object(api.frappe, "request", None), patch.object(api.frappe, "get_doc", return_value=unit), patch.object(api.frappe, "has_permission", return_value=True), patch.object(api, "is_kitchen_admin", return_value=True), patch.object(api.frappe.db, "get_value", return_value="Alpha"), patch.object(api, "_extract_station_device_config"), patch.object(unit, "save", side_effect=unit._validate_mandatory):
            api.save_station_device_config("Kitchen", {"enabled": True, "printer": "Kitchen", "printFormat": "KOT"})
            self.assertEqual(unit.custom_primary_printer, "Kitchen")
            child = MagicMock()
            child._get_missing_mandatory_fields.return_value = [("custom_required", "Missing required child field")]
            with patch.object(unit, "get_all_children", return_value=[child]), self.assertRaisesRegex(frappe.MandatoryError, "custom_required"):
                api.save_station_device_config("Kitchen", {})

    def test_restricted_kitchen_admin_cannot_read_or_write_legacy_station_of_other_company(self):
        from ury.ury.api import ury_kot_display as api
        unit = MagicMock(branch="East", company=None, department="Kitchen")
        unit.get.side_effect = lambda key: getattr(unit, key, None)
        permissions = {"Company": [frappe._dict(doc="Beta", applicable_for=None)]}
        with patch("frappe.core.doctype.user_permission.user_permission.get_user_permissions", return_value=permissions), patch.object(api.frappe, "get_doc", return_value=unit), patch.object(api.frappe.db, "get_value", return_value="Alpha"), patch.object(api.frappe, "has_permission", return_value=True), patch.object(api, "is_kitchen_admin", return_value=True), patch.object(api, "_extract_station_device_config"):
            for operation in [lambda: api.get_station_device_config("Kitchen"), lambda: api.save_station_device_config("Kitchen", {})]:
                with self.subTest(operation=operation), self.assertRaises(frappe.PermissionError):
                    operation()

    def test_legacy_command_mode_is_read_as_standard(self):
        from ury.ury.api import ury_kot_display as api
        with patch.object(frappe, "get_meta") as meta, patch.object(
            frappe.db, "get_value", return_value={"custom_command_mode": "old-driver"}
        ):
            meta.return_value.has_field.return_value = False
            self.assertEqual(api._extract_station_device_config("Kitchen")["commandMode"], "standard")

    def test_optional_output_queue_controls_station_printing(self):
        from ury.ury.api import ury_kot_display as api

        for installed, queue in [(False, ""), (True, ""), (True, "KITCHEN-Q")]:
            with self.subTest(installed=installed, queue=queue), patch.object(frappe, "get_meta") as meta:
                meta.return_value.has_field.return_value = installed
                row = {"custom_device_mode": "Network Printer", "custom_primary_printer": "KOT Printer"}
                if installed:
                    row["custom_output_queue"] = queue
                with patch.object(frappe.db, "get_value", return_value=row) as read:
                    config = api._extract_station_device_config("Kitchen")
                self.assertEqual("custom_output_queue" in read.call_args.args[2], installed)
                self.assertEqual(config["output_queue"], queue)
                self.assertEqual(config["enabled"], not queue)

    def test_disabling_network_printer_returns_disabled_station(self):
        from ury.ury.api import ury_kot_display as api

        unit = frappe.get_doc({
            "doctype": "URY Production Unit", "name": "Kitchen", "branch": "East",
            "production": "Kitchen", "custom_device_mode": "Network Printer",
            "custom_primary_printer": "Kitchen RAW",
        })
        with (
            patch.object(frappe, "request", None),
            patch.object(frappe, "get_doc", return_value=unit),
            patch.object(api, "_require_station_scope"),
            patch.object(frappe, "has_permission", return_value=True),
            patch.object(api, "is_kitchen_admin", return_value=True),
            patch.object(unit, "save_device_settings") as save,
            patch.object(frappe, "get_meta"),
            patch.object(frappe.db, "get_value", side_effect=lambda *args, **kwargs: unit.as_dict()),
        ):
            result = api.save_station_device_config("Kitchen", {"enabled": False, "printer": "Kitchen RAW"})
        save.assert_called_once()
        self.assertIs(result["enabled"], False)
        self.assertEqual(result["device_mode"], "KDS Display")

    def _revision_station(self):
        from hashlib import sha256

        station = "SaveFence-" + frappe.generate_hash(length=16)
        branch = frappe.get_doc({"doctype": "Branch", "name": station, "branch": station, "company": station})
        unit = frappe.get_doc({
            "doctype": "URY Production Unit", "name": station, "production": station, "branch": station,
            "custom_device_mode": "Network Printer", "custom_primary_printer": "Kitchen RAW",
        })

        def cleanup():
            frappe.db.rollback()
            parent = "__ury_station_save_rev:" + sha256(station.encode()).hexdigest()
            frappe.db.delete("DefaultValue", {"parent": parent})
            frappe.db.delete("DefaultValue", {"parent": "__ury_station_save_revisions", "defkey": station})
            frappe.db.delete("URY Production Unit", {"name": station})
            frappe.db.delete("Branch", {"name": station})
            frappe.db.commit()

        self.addCleanup(cleanup)
        branch.db_insert()
        unit.db_insert()
        return station

    def test_committed_disable_supersedes_delayed_enable_under_station_lock(self):
        from ury.ury.api import ury_kot_display as api

        station = self._revision_station()

        def save(enabled, revision):
            return frappe.call(
                api.save_station_device_config, production_unit=station, client_session_id="S1",
                save_revision=revision, config={"enabled": enabled, "printer": "Kitchen RAW", "printFormat": "KOT"},
            )

        with patch.object(frappe, "request", None):
            disabled = save(False, 2)
            self.assertIs(disabled["enabled"], False)
            frappe.db.commit()
            with patch.object(frappe.db, "sql", wraps=frappe.db.sql) as sql:
                late = save(True, 1)
            self.assertIs(late.get("superseded"), True)
            self.assertIs(late["enabled"], False)
            queries = [str(c.args[0]).upper() for c in sql.call_args_list if c.args]
            self.assertTrue(any("TABURY PRODUCTION UNIT" in q and "FOR UPDATE" in q for q in queries))
            self.assertFalse(any(q.lstrip().startswith(("INSERT ", "UPDATE ", "DELETE ")) for q in queries))
            self.assertIs(save(True, 2).get("superseded"), True)
            frappe.db.commit()
            self.assertEqual(api.get_station_device_config(station), disabled)
            self.assertNotIn("S1", str(disabled))

    def test_disable_revision_survives_33_intervening_editors(self):
        from ury.ury.api import ury_kot_display as api

        station = self._revision_station()
        disabled = {"enabled": False, "printer": "Kitchen RAW", "printFormat": "KOT"}
        with patch.object(frappe, "request", None):
            api.save_station_device_config(station, disabled, "S1", 2)
            frappe.db.commit()
            for i in range(33):
                api.save_station_device_config(station, disabled, f"other-{i}", 1)
                frappe.db.commit()
            late = api.save_station_device_config(station, {**disabled, "enabled": True}, "S1", 1)
            frappe.db.commit()
        self.assertIs(late.get("superseded"), True)
        self.assertIs(late["enabled"], False)
        self.assertIs(api.get_station_device_config(station)["enabled"], False)

    def test_pre_upgrade_revision_remains_effective(self):
        from ury.ury.api import ury_kot_display as api

        station = self._revision_station()
        frappe.db.set_default(station, '{"S1":2}', parent="__ury_station_save_revisions")
        frappe.db.commit()
        disabled = {"enabled": False, "printer": "Kitchen RAW", "printFormat": "KOT"}
        with patch.object(frappe, "request", None):
            api.save_station_device_config(station, disabled, "new-editor", 1)
            late = api.save_station_device_config(station, {**disabled, "enabled": True}, "S1", 1)
        self.assertIs(late.get("superseded"), True)
        self.assertIs(late["enabled"], False)

    def test_checkread_propagates_with_enclosing_rollback_callbacks(self):
        from frappe.utils import CallbackManager

        from ury.ury.api import ury_kot_display as api

        conflict = frappe.QueryDeadlockError()
        conflict.__cause__ = Exception(1020, "Record has changed since last read")
        for hook in ("before_rollback", "after_rollback"):
            callback = MagicMock()
            callbacks = CallbackManager()
            callbacks.add(callback)
            with (
                self.subTest(hook=hook),
                patch.object(frappe, "request", None),
                patch.object(frappe, "get_doc", side_effect=conflict) as lock,
                patch.object(frappe.db, "transaction_writes", 0),
                patch.object(frappe.db, "before_commit", CallbackManager()),
                patch.object(frappe.db, "after_commit", CallbackManager()),
                patch.object(frappe.db, hook, callbacks),
                patch.object(frappe.db, "rollback", side_effect=callbacks.run) as rollback,
            ):
                with self.assertRaises(frappe.QueryDeadlockError) as raised:
                    api.save_station_device_config("Kitchen", {"enabled": False}, "S1", 1)
                self.assertIs(raised.exception, conflict)
                rollback.assert_not_called()
                callback.assert_not_called()
                lock.assert_called_once()
