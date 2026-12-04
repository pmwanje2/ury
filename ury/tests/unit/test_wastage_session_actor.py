"""Exercise approval against a document stub without starting a Frappe site."""

import importlib.util
import json
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch


class WastageSessionActorTests(TestCase):
    def setUp(self):
        def throw(message, exception):
            raise exception(message)

        framework = SimpleNamespace(
            session=SimpleNamespace(user="approver"),
            whitelist=lambda: lambda fn: fn,
            _=lambda msg: msg,
            PermissionError=PermissionError,
            throw=throw,
            utils=SimpleNamespace(now=lambda: "today"),
            has_permission=Mock(return_value=True),
            get_roles=lambda user: {
                "manager": ["System Manager"],
                "approver": ["Stock Manager"],
            }.get(user, []),
        )
        doc = SimpleNamespace(status="Draft", captured_by="capturer", flags=SimpleNamespace(), submit=Mock())
        doc.get = lambda key: getattr(doc, key, None)
        framework.get_doc = Mock(return_value=doc)
        path = Path(__file__).resolve().parents[2] / "ury/api/ury_wastage.py"
        spec = importlib.util.spec_from_file_location("wastage_under_test", path)
        module = importlib.util.module_from_spec(spec)
        self.enterContext(patch.dict(sys.modules, {
            "frappe": framework,
            "ury.ury.api.ury_issue_authorization": SimpleNamespace(ISSUE_AUTH_DOCTYPE="URY Issue Authorization"),
        }))
        spec.loader.exec_module(module)
        self.approval = framework, doc, module

    def test_different_actor_refused(self):
        framework, doc, module = self.approval
        framework.session.user = "operator"
        with self.assertRaisesRegex(PermissionError, "signed-in user"):
            module.approve_wastage("W1", actor="approver")
        doc.submit.assert_not_called()

    def test_capturer_cannot_approve(self):
        _, doc, module = self.approval
        doc.captured_by = "approver"
        with self.assertRaisesRegex(PermissionError, "another authorised approver"):
            module.approve_wastage("W1")
        doc.submit.assert_not_called()

    def check_signed_in_checker(self, decision, owner, captured, actor):
        framework, doc, module = self.approval
        framework.session.user = "manager"
        doc.owner, doc.captured_by = owner, captured
        doc.save = Mock()
        decide = getattr(module, decision)
        with self.assertRaises(PermissionError):
            decide("W1", actor=actor)
        doc.submit.assert_not_called()
        doc.save.assert_not_called()

    def test_approve_wastage_foreign_actor(self):
        self.check_signed_in_checker('approve_wastage', 'manager', 'manager', 'approver')

    def test_approve_wastage_document_owner(self):
        self.check_signed_in_checker('approve_wastage', 'manager', 'production', None)

    def test_approve_wastage_recorded_capturer(self):
        self.check_signed_in_checker('approve_wastage', 'other', 'MANAGER', None)

    def test_reject_wastage_foreign_actor(self):
        self.check_signed_in_checker('reject_wastage', 'manager', 'manager', 'approver')

    def test_reject_wastage_document_owner(self):
        self.check_signed_in_checker('reject_wastage', 'manager', 'production', None)

    def test_reject_wastage_recorded_capturer(self):
        self.check_signed_in_checker('reject_wastage', 'other', 'MANAGER', None)

    def test_own_session_approves(self):
        framework, doc, module = self.approval
        module.approve_wastage("W1")
        framework.has_permission.assert_called_once_with("URY Wastage", "write", user="approver")
        self.assertEqual(doc.approved_by, framework.session.user)
        self.assertEqual(doc.status, "Authorized")
        self.assertNotIn("session_user", json.loads(doc.audit_log)[0])
        doc.submit.assert_called_once()
        self.assertTrue(doc.flags.wastage_approval)

    def test_blank_actor_approves_as_signed_in_user(self):
        framework, doc, module = self.approval
        module.approve_wastage("W1", actor="")
        self.assertEqual(doc.approved_by, framework.session.user)
        doc.submit.assert_called_once()
