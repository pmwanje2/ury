"""Session identity contracts with in-memory framework and document stubs."""

import html
import importlib
import json
import sys
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest


class Doc(SimpleNamespace):
    def get(self, key):
        return getattr(self, key, None)

    def as_dict(self):
        return vars(self).copy()


@pytest.fixture
def services():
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
    with patch.dict(sys.modules, stubs):
        def api(name):
            return importlib.import_module("ury.ury.api." + name)

        yield SimpleNamespace(f=framework, actor=api("session_actor"), batch=api("ury_batch_manufacture_service"),
                              stock=api("ury_stock_service"), kot=api("ury_kot_cancellation_service"),
                              issue=api("ury_issue_authorization"), waste=api("ury_wastage"),
                              controller=importlib.import_module("ury.ury.doctype.ury_wastage.ury_wastage"))


@pytest.mark.parametrize("endpoint", ["start_batch", "receive_batch"])
@pytest.mark.parametrize("delegated", [False, True])
def test_batch_actor(services, monkeypatch, endpoint, delegated):
    s = services
    module = s.batch
    starting = endpoint == "start_batch"
    config = dict(active=1, production_policy=module.PRE_PRODUCED, branch="B", item="item",
                  external_receiving_warehouse="target",
                  sourcing_mode=module.IN_HOUSE if starting else module.EXTERNAL_RECEIPT)
    monkeypatch.setattr(module, "_lock_config", Mock(return_value=config))
    for name in ("_resolve_company", "_resolve_source_warehouse", "_resolve_target_warehouse",
                 "_create_and_submit_work_order", "_work_order_stock_entry_doc", "_find_existing_stock_entry"):
        monkeypatch.setattr(module, name, Mock(return_value=None if name == "_find_existing_stock_entry"
                                               else s.f.get_doc.return_value))
    action = getattr(module, endpoint)
    if not delegated:
        with pytest.raises(PermissionError, match="signed-in user"):
            action("config", 1, actor="Administrator")
        return
    s.f.session.user = "manager"
    action("config", 1, actor="checker")
    s.f.has_permission.assert_called_once_with(module.CONFIG_DOCTYPE, "read", "config", user="checker")
    remarks = (s.f.get_doc.return_value.remarks if starting else s.f.get_doc.call_args.args[0]["remarks"])
    assert "session_user" in remarks and "manager" in remarks and "checker" in remarks


def test_batch_administrator_role_check(services):
    services.f.session.user = "manager"
    with pytest.raises(PermissionError):
        services.batch._authorize_batch_action("Administrator", "config")


@pytest.mark.parametrize("endpoint", ["receive_at_department", "return_to_central_store"])
@pytest.mark.parametrize("delegated", [False, True])
def test_stock_movement_actor(services, monkeypatch, endpoint, delegated):
    s = services
    transfer = Doc(movement_type="Transfer", qty=2, branch="B", company="C")
    s.f.get_doc.return_value = transfer
    movement = Doc(insert=Mock())
    for name, value in (("_load_authorization", {}), ("_resolve_and_validate_scope", ("B", "C")),
                        ("received_qty_for_transfer", 0), ("effective_department_holding", 2),
                        ("_new_movement", movement)):
        monkeypatch.setattr(s.stock, name, Mock(return_value=value))
    action = getattr(s.stock, endpoint)
    if not delegated:
        with pytest.raises(PermissionError, match="signed-in user"):
            action("ref", 1, actor="checker")
        return
    s.f.session.user = "manager"
    action("ref", 1, actor="checker")
    entry, = json.loads(movement.audit_log)
    assert (entry["actor"], entry.get("session_user")) == ("checker", "manager")
    assert s.stock._new_movement.call_args.kwargs["actor"] == "checker"
    s.f.has_permission.assert_called_once_with(s.stock.STOCK_MOVEMENT_DOCTYPE, "create", user="checker")


@pytest.mark.parametrize(("endpoint", "state"), [
    ("cancel_before_start", "QUEUED"), ("cancel_after_start", "IN_PREPARATION"), ("cancel_after_ready", "READY"),
])
@pytest.mark.parametrize("delegated", [False, True])
def test_cancellation_actor(services, monkeypatch, endpoint, state, delegated):
    s = services
    for name, value in (("_require_kot", None), ("_kot_scope", ("B", "C", "unit")),
                        ("_verify_manager_confirmation", "manager"), ("_current_state", (None, state))):
        monkeypatch.setattr(s.kot, name, Mock(return_value=value))
    action = getattr(s.kot, endpoint)
    if not delegated:
        with pytest.raises(PermissionError, match="signed-in user"):
            action("kot", actor="checker")
        return
    s.f.session.user = "manager"
    result = action("kot", actor="checker")
    entry, = json.loads(result["audit_log"])
    assert (entry["actor"], entry.get("session_user")) == ("checker", "manager")


@pytest.mark.parametrize(("flag", "captured_by", "owner"), [
    (False, "maker", "maker"), (True, "WORKER", "maker"), (True, "maker", "Worker"),
])
def test_controller_requires_approval(services, flag, captured_by, owner):
    doc = Doc(flags=SimpleNamespace(wastage_approval=flag), captured_by=captured_by, owner=owner,
              validate_item_stock=Mock())
    with pytest.raises(PermissionError):
        services.controller.URYWastage.before_submit(doc)
    doc.validate_item_stock.assert_not_called()


def test_blank_actor_defaults_to_session(services):
    assert services.actor.resolve_actor("") == "worker"


@pytest.mark.parametrize("enabled_name", [None, "Checker"])
def test_delegation_target(services, enabled_name):
    s = services
    s.f.session.user = "manager"
    s.f.db.get_value.side_effect = None
    s.f.db.get_value.return_value = enabled_name
    if enabled_name:
        assert s.actor.resolve_actor("checker") == enabled_name
    else:
        with pytest.raises(PermissionError):
            s.actor.resolve_actor("checker")
    s.f.db.get_value.assert_called_once_with("User", {"name": "checker", "enabled": 1}, "name")


def disposition(services, monkeypatch, choice, kot=None):
    services.f.session.user = "manager"
    if kot is None:
        kot = Doc(add_comment=Mock(), save=Mock())
    monkeypatch.setattr(services.kot, "_require_kot", Mock())
    monkeypatch.setattr(services.kot, "_resolve_kot_item_row", Mock(return_value=(kot, Doc(quantity=1))))
    monkeypatch.setattr(services.kot, "_kot_scope", Mock(return_value=("B", "C", None)))
    services.kot.resolve_cancellation_disposition("kot", "row<1", choice, 1, actor="checker")
    return kot


def test_kot_wastage_capture_audit(services, monkeypatch):
    disposition(services, monkeypatch, "waste")
    doc = services.f.get_doc.return_value
    entry, = json.loads(doc.get("audit_log") or "[]")
    assert (entry["event"], entry["actor"], entry["session_user"]) == ("captured", "checker", "manager")


@pytest.mark.parametrize(("service", "endpoint", "args"), [
    ("waste", "capture_wastage", ("auth", 1, "Other")),
    ("issue", "create_issue_authorization", ("plan", "dept", "item", 1)),
    ("stock", "transfer_to_department", ("auth", 1)),
])
def test_regression_creation_identity(services, service, endpoint, args):
    with pytest.raises(PermissionError, match="signed-in user"):
        getattr(getattr(services, service), endpoint)(*args, actor="manager")
    services.f.get_doc.assert_not_called()


def test_regression_recorded_capturer(services):
    s = services
    s.f.session.user = "manager"
    doc = s.f.get_doc.return_value
    doc.status, doc.captured_by, doc.owner = "Draft", "checker", "other"
    with pytest.raises(PermissionError):
        s.waste.approve_wastage("doc", actor="checker")
    doc.submit.assert_not_called()


def test_regression_disposition_comment(services, monkeypatch):
    kot = disposition(services, monkeypatch, "return_to_stock")
    comment = kot.add_comment.call_args.args[1]
    assert "row&lt;1" in comment
    assert "row<1" not in comment

@pytest.mark.parametrize(("doctype", "permission"), [("URY KOT", "write"), ("URY Wastage", "create")])
def test_delegated_disposition_permission(services, monkeypatch, doctype, permission):
    kot = Doc(add_comment=Mock(), save=Mock())
    wastage = services.f.get_doc.return_value
    target = kot if doctype == "URY KOT" else wastage

    def permitted(dt, action, *, doc, user):
        return (dt, action, user) != (doctype, permission, "checker") or doc is not target

    services.f.has_permission.side_effect = permitted
    with pytest.raises(PermissionError):
        disposition(services, monkeypatch, "waste", kot)
    services.f.has_permission.assert_any_call(doctype, permission, doc=target, user="checker")
    kot.save.assert_not_called()
    wastage.insert.assert_not_called()
