"""Exercise approval against a document stub without starting a Frappe site."""

import importlib.util
import json
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest


@pytest.fixture
def approval():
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
    with patch.dict(sys.modules, {
        "frappe": framework,
        "ury.ury.api.ury_issue_authorization": SimpleNamespace(ISSUE_AUTH_DOCTYPE="URY Issue Authorization"),
    }):
        spec.loader.exec_module(module)
        yield framework, doc, module.approve_wastage


def test_different_actor_refused(approval):
    framework, doc, approve = approval
    framework.session.user = "operator"
    with pytest.raises(PermissionError, match="signed-in user"):
        approve("W1", actor="approver")
    doc.submit.assert_not_called()


def test_capturer_cannot_approve(approval):
    _, doc, approve = approval
    doc.captured_by = "approver"
    with pytest.raises(PermissionError, match="another authorised approver"):
        approve("W1")
    doc.submit.assert_not_called()


@pytest.mark.parametrize("session_user", ["Administrator", "manager"])
def test_delegation_audits_both_users(approval, session_user):
    framework, doc, approve = approval
    framework.session.user = session_user
    approve("W1", actor="approver")
    framework.has_permission.assert_called_once_with("URY Wastage", "write", user="approver")
    entry, = json.loads(doc.audit_log)
    assert entry["actor"] == doc.approved_by == "approver"
    assert entry.get("session_user") == session_user
    doc.submit.assert_called_once()


def test_own_session_approves(approval):
    framework, doc, approve = approval
    approve("W1")
    framework.has_permission.assert_called_once_with("URY Wastage", "write", user="approver")
    assert doc.approved_by == framework.session.user
    assert doc.status == "Authorized"
    assert "session_user" not in json.loads(doc.audit_log)[0]
    doc.submit.assert_called_once()
