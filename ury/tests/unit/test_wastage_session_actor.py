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
        yield framework, doc, module


def test_different_actor_refused(approval):
    framework, doc, module = approval
    framework.session.user = "operator"
    with pytest.raises(PermissionError, match="signed-in user"):
        module.approve_wastage("W1", actor="approver")
    doc.submit.assert_not_called()


def test_capturer_cannot_approve(approval):
    _, doc, module = approval
    doc.captured_by = "approver"
    with pytest.raises(PermissionError, match="another authorised approver"):
        module.approve_wastage("W1")
    doc.submit.assert_not_called()


@pytest.mark.parametrize("decision", ["approve_wastage", "reject_wastage"])
@pytest.mark.parametrize(("owner", "captured", "actor"), [
    ("manager", "manager", "approver"),
    ("manager", "production", None),
    ("other", "MANAGER", None),
])
def test_signed_in_checker(approval, decision, owner, captured, actor):
    framework, doc, module = approval
    framework.session.user = "manager"
    doc.owner, doc.captured_by = owner, captured
    doc.save = Mock()
    decide = getattr(module, decision)
    with pytest.raises(PermissionError):
        decide("W1", actor=actor)
    doc.submit.assert_not_called()
    doc.save.assert_not_called()


def test_own_session_approves(approval):
    framework, doc, module = approval
    module.approve_wastage("W1")
    framework.has_permission.assert_called_once_with("URY Wastage", "write", user="approver")
    assert doc.approved_by == framework.session.user
    assert doc.status == "Authorized"
    assert "session_user" not in json.loads(doc.audit_log)[0]
    doc.submit.assert_called_once()
    assert doc.flags.wastage_approval
