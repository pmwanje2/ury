"""Session identity contracts with in-memory framework and document stubs."""

import html
import importlib
import json
import sys
from contextlib import nullcontext
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch


class Doc(SimpleNamespace):
    def get(self, key):
        return getattr(self, key, None)

    def as_dict(self):
        return vars(self).copy()


class ActionSessionActorTests(TestCase):
    def setUp(self):
        def throw(message, exception):
            raise exception(message)

        utils = SimpleNamespace(now=lambda: "today", flt=float, escape_html=html.escape,
                                get_datetime=Mock(), now_datetime=Mock())
        framework = SimpleNamespace(
            session=SimpleNamespace(user="worker"), utils=utils, PermissionError=PermissionError,
            ValidationError=ValueError, throw=throw, _=lambda msg: msg, whitelist=lambda: lambda fn: fn,
            get_roles=lambda user: {"manager": ["System Manager"], "checker": ["Stock Manager"]}.get(user, []),
            has_permission=Mock(return_value=True), db=Mock(),
        )
        framework.db.get_value.side_effect = lambda dt, filters, field: filters["name"] if dt == "User" else None
        framework.get_doc = Mock(return_value=Doc(name="doc", insert=Mock(), submit=Mock(), save=Mock()))
        stubs = {
            "frappe": framework, "frappe.utils": utils,
            "frappe.model.document": SimpleNamespace(Document=object),
            "erpnext.stock.utils": SimpleNamespace(get_incoming_rate=Mock()),
            "erpnext.manufacturing.doctype.work_order.work_order": SimpleNamespace(make_stock_entry=Mock()),
            "ury.ury.api.ury_stock_check": SimpleNamespace(get_available_stock=Mock()),
            "ury.ury.api.ury_batch_work_order_adapter": SimpleNamespace(_resolve_active_bom=Mock()),
            "ury.ury.api.ury_fulfilment_posting_service": SimpleNamespace(_service_mutation=nullcontext),
            "ury.ury.api.ury_reservation_service": SimpleNamespace(),
            "ury.ury.report_api.utils": SimpleNamespace(user_has_branch_access=Mock()),
        }
        self.enterContext(patch.dict(sys.modules, stubs))
        def api(name):
            return importlib.import_module("ury.ury.api." + name)

        self.services = SimpleNamespace(f=framework, actor=api("session_actor"), batch=api("ury_batch_manufacture_service"),
                              stock=api("ury_stock_service"), kot=api("ury_kot_cancellation_service"),
                              issue=api("ury_issue_authorization"), waste=api("ury_wastage"),
                              controller=importlib.import_module("ury.ury.doctype.ury_wastage.ury_wastage"))

    def patch_object(self, obj, name, replacement):
        self.enterContext(patch.object(obj, name, replacement))

    def check_batch_actor(self, endpoint, delegated):
        s = self.services
        module = s.batch
        starting = endpoint == "start_batch"
        config = dict(active=1, production_policy=module.PRE_PRODUCED, branch="B", item="item",
                      external_receiving_warehouse="target",
                      sourcing_mode=module.IN_HOUSE if starting else module.EXTERNAL_RECEIPT)
        self.patch_object(module, "_lock_config", Mock(return_value=config))
        for name in ("_resolve_company", "_resolve_source_warehouse", "_resolve_target_warehouse",
                     "_create_and_submit_work_order", "_work_order_stock_entry_doc", "_find_existing_stock_entry"):
            self.patch_object(module, name, Mock(return_value=None if name == "_find_existing_stock_entry"
                                                   else s.f.get_doc.return_value))
        action = getattr(module, endpoint)
        if not delegated:
            with self.assertRaisesRegex(PermissionError, "signed-in user"):
                action("config", 1, actor="Administrator")
            return
        s.f.session.user = "manager"
        action("config", 1, actor="checker")
        s.f.has_permission.assert_called_once_with(module.CONFIG_DOCTYPE, "read", "config", user="checker")
        remarks = (s.f.get_doc.return_value.remarks if starting else s.f.get_doc.call_args.args[0]["remarks"])
        self.assertIn("session_user", remarks)
        self.assertIn("manager", remarks)
        self.assertIn("checker", remarks)

    def test_start_batch_foreign_actor(self):
        self.check_batch_actor('start_batch', False)

    def test_start_batch_delegated(self):
        self.check_batch_actor('start_batch', True)

    def test_receive_batch_foreign_actor(self):
        self.check_batch_actor('receive_batch', False)

    def test_receive_batch_delegated(self):
        self.check_batch_actor('receive_batch', True)

    def test_batch_administrator_role_check(self):
        self.services.f.session.user = "manager"
        with self.assertRaises(PermissionError):
            self.services.batch._authorize_batch_action("Administrator", "config")

    def check_stock_movement_actor(self, endpoint, delegated):
        s = self.services
        transfer = Doc(movement_type="Transfer", qty=2, branch="B", company="C")
        s.f.get_doc.return_value = transfer
        movement = Doc(insert=Mock())
        for name, value in (("_load_authorization", {}), ("_resolve_and_validate_scope", ("B", "C")),
                            ("received_qty_for_transfer", 0), ("effective_department_holding", 2),
                            ("_new_movement", movement)):
            self.patch_object(s.stock, name, Mock(return_value=value))
        action = getattr(s.stock, endpoint)
        if not delegated:
            with self.assertRaisesRegex(PermissionError, "signed-in user"):
                action("ref", 1, actor="checker")
            return
        s.f.session.user = "manager"
        action("ref", 1, actor="checker")
        entry, = json.loads(movement.audit_log)
        self.assertEqual((entry["actor"], entry.get("session_user")), ("checker", "manager"))
        self.assertEqual(s.stock._new_movement.call_args.kwargs["actor"], "checker")
        s.f.has_permission.assert_called_once_with(s.stock.STOCK_MOVEMENT_DOCTYPE, "create", user="checker")

    def test_receive_at_department_foreign_actor(self):
        self.check_stock_movement_actor('receive_at_department', False)

    def test_receive_at_department_delegated(self):
        self.check_stock_movement_actor('receive_at_department', True)

    def test_return_to_central_store_foreign_actor(self):
        self.check_stock_movement_actor('return_to_central_store', False)

    def test_return_to_central_store_delegated(self):
        self.check_stock_movement_actor('return_to_central_store', True)

    def check_cancellation_actor(self, endpoint, state, delegated):
        s = self.services
        for name, value in (("_require_kot", None), ("_kot_scope", ("B", "C", "unit")),
                            ("_verify_manager_confirmation", "manager"), ("_current_state", (None, state))):
            self.patch_object(s.kot, name, Mock(return_value=value))
        action = getattr(s.kot, endpoint)
        if not delegated:
            with self.assertRaisesRegex(PermissionError, "signed-in user"):
                action("kot", actor="checker")
            return
        s.f.session.user = "manager"
        result = action("kot", actor="checker")
        entry, = json.loads(result["audit_log"])
        self.assertEqual((entry["actor"], entry.get("session_user")), ("checker", "manager"))

    def test_cancel_before_start_foreign_actor(self):
        self.check_cancellation_actor('cancel_before_start', 'QUEUED', False)

    def test_cancel_before_start_delegated(self):
        self.check_cancellation_actor('cancel_before_start', 'QUEUED', True)

    def test_cancel_after_start_foreign_actor(self):
        self.check_cancellation_actor('cancel_after_start', 'IN_PREPARATION', False)

    def test_cancel_after_start_delegated(self):
        self.check_cancellation_actor('cancel_after_start', 'IN_PREPARATION', True)

    def test_cancel_after_ready_foreign_actor(self):
        self.check_cancellation_actor('cancel_after_ready', 'READY', False)

    def test_cancel_after_ready_delegated(self):
        self.check_cancellation_actor('cancel_after_ready', 'READY', True)

    def check_controller_requires_approval(self, flag, captured_by, owner):
        doc = Doc(flags=SimpleNamespace(wastage_approval=flag), captured_by=captured_by, owner=owner,
                  validate_item_stock=Mock())
        with self.assertRaises(PermissionError):
            self.services.controller.URYWastage.before_submit(doc)
        doc.validate_item_stock.assert_not_called()

    def test_submit_requires_approval(self):
        with self.assertRaisesRegex(PermissionError, "Wastage page"):
            self.services.controller.URYWastage.before_submit(Doc(flags=SimpleNamespace()))

    def test_submit_requires_distinct_checker_from_capturer(self):
        self.check_controller_requires_approval(True, 'WORKER', 'maker')

    def test_submit_requires_distinct_checker_from_owner(self):
        self.check_controller_requires_approval(True, 'maker', 'Worker')

    def test_blank_actor_defaults_to_session(self):
        self.assertEqual(self.services.actor.resolve_actor(""), "worker")

    def check_delegation_target(self, enabled_name):
        s = self.services
        s.f.session.user = "manager"
        s.f.db.get_value.side_effect = None
        s.f.db.get_value.return_value = enabled_name
        if enabled_name:
            self.assertEqual(s.actor.resolve_actor("checker"), enabled_name)
        else:
            with self.assertRaises(PermissionError):
                s.actor.resolve_actor("checker")
        s.f.db.get_value.assert_called_once_with("User", {"name": "checker", "enabled": 1}, "name")

    def test_missing_target(self):
        self.check_delegation_target(None)

    def test_canonical_target(self):
        self.check_delegation_target('Checker')

    def disposition(self, choice, kot=None):
        self.services.f.session.user = "manager"
        if kot is None:
            kot = Doc(add_comment=Mock(), save=Mock())
        self.patch_object(self.services.kot, "_require_kot", Mock())
        self.patch_object(self.services.kot, "_resolve_kot_item_row", Mock(return_value=(kot, Doc(quantity=1))))
        self.patch_object(self.services.kot, "_kot_scope", Mock(return_value=("B", "C", None)))
        self.services.kot.resolve_cancellation_disposition("kot", "row<1", choice, 1, actor="checker")
        return kot

    def test_kot_wastage_capture_audit(self):
        self.disposition("waste")
        doc = self.services.f.get_doc.return_value
        entry, = json.loads(doc.get("audit_log") or "[]")
        self.assertEqual((entry["event"], entry["actor"], entry["session_user"]), ("captured", "checker", "manager"))

    def check_regression_creation_identity(self, service, endpoint, args):
        with self.assertRaisesRegex(PermissionError, "signed-in user"):
            getattr(getattr(self.services, service), endpoint)(*args, actor="manager")
        self.services.f.get_doc.assert_not_called()

    def test_capture_wastage(self):
        self.check_regression_creation_identity('waste', 'capture_wastage', ('auth', 1, 'Other'))

    def test_create_issue_authorization(self):
        self.check_regression_creation_identity('issue', 'create_issue_authorization', ('plan', 'dept', 'item', 1))

    def test_transfer_to_department(self):
        self.check_regression_creation_identity('stock', 'transfer_to_department', ('auth', 1))

    def test_regression_recorded_capturer(self):
        s = self.services
        s.f.session.user = "manager"
        doc = s.f.get_doc.return_value
        doc.status, doc.captured_by, doc.owner = "Draft", "checker", "other"
        with self.assertRaises(PermissionError):
            s.waste.approve_wastage("doc", actor="checker")
        doc.submit.assert_not_called()

    def test_regression_disposition_comment(self):
        kot = self.disposition("return_to_stock")
        comment = kot.add_comment.call_args.args[1]
        self.assertIn("row&lt;1", comment)
        self.assertNotIn("row<1", comment)

    def check_delegated_disposition_permission(self, doctype, permission):
        kot = Doc(add_comment=Mock(), save=Mock())
        wastage = self.services.f.get_doc.return_value
        target = kot if doctype == "URY KOT" else wastage

        def permitted(dt, action, *, doc, user):
            return (dt, action, user) != (doctype, permission, "checker") or doc is not target

        self.services.f.has_permission.side_effect = permitted
        with self.assertRaises(PermissionError):
            self.disposition("waste", kot)
        self.services.f.has_permission.assert_any_call(doctype, permission, doc=target, user="checker")
        kot.save.assert_not_called()
        wastage.insert.assert_not_called()

    def test_disposition_requires_ury_kot_write(self):
        self.check_delegated_disposition_permission('URY KOT', 'write')

    def test_disposition_requires_ury_wastage_create(self):
        self.check_delegated_disposition_permission('URY Wastage', 'create')
