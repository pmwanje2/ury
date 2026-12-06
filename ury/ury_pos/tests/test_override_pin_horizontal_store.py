import unittest
from unittest.mock import Mock, patch

from ury.ury_pos import test_override as fixture


class TestHorizontalStore(unittest.TestCase):
    def setUp(self):
        self.case = fixture.TestOverrideContract()
        self.addCleanup(self.case.doCleanups)
        self.case.setUp()
        self.api = self.case.api()
        self.frappe = self.case.frappe
        self.manager = "manager@example.test"
        self.case.store.approval_limits["Hotel Co"] = fixture.Doc(
            custom_floor_override_approver_roles="URY Manager", custom_floor_override_max_amount=50
        )
        self.pins = {}
        self.proof = False

        def setter():
            if self.frappe.db.get_single_value("System Settings", "disable_user_pass_login"):
                if not self.proof:
                    raise fixture.Invalid("[SITEOPS-DOA-STEPUP-REQUIRED]")
                self.proof = False
            self.pins[self.frappe.session.user] = self.frappe.local.form_dict["pin"]
            self.frappe.response["message"] = {"ok": 1}

        self.case.install_horizontal_store(setter, verifier=False)
        self.frappe.db.get_single_value.return_value = 0
        status = self.api._floor_script("siteops_doa.my_floor_pin_status")
        status.execute_method.side_effect = lambda: self.frappe.response.update(
            message={"store": "siteops_floor_pin", "has_pin": self.frappe.session.user in self.pins}
        )
        authority = self.api._floor_script("siteops_doa.verify_floor_authority")

        def verify():
            form = self.frappe.local.form_dict
            if self.pins.get(form.approver) != form.pin:
                raise fixture.Invalid("[SITEOPS-DOA-PIN] Invalid approver PIN.")
            self.frappe.response["message"] = {"ok": 1, "approver": form.approver}

        authority.execute_method.side_effect = verify
        original = self.frappe.get_all.side_effect

        def get_all(dt, *args, **kwargs):
            if dt == "Role":
                return [role for role in kwargs["filters"]["name"][1] if role in {"URY Manager", "Other Manager"}]
            if dt == "DefaultValue":
                filters = kwargs["filters"]
                self.assertEqual(filters["parenttype"], "SiteOps Floor PIN")
                self.assertEqual(kwargs["pluck"], "parent")
                return list(self.pins) if filters["defkey"] == "siteops_floor_pin_hash" else []
            return original(dt, *args, **kwargs)

        self.frappe.get_all.side_effect = get_all

    def test_shared_pin_enrollment_and_approval(self):
        self.api.set_my_pin("secret-pass-1", "3579")
        self.assertEqual(self.pins, {self.manager: "3579"})
        self.assertTrue(self.api.my_pin_status()["has_pin"])
        self.assertIsNone(self.case.store.get_auth_hash("POS Override PIN", self.manager, "pin_hash"))
        self.frappe.session.user = "cashier@example.test"
        self.assertEqual([row["user"] for row in self.api.list_approvers("Main Till", "void_sent_item")], [self.manager])
        args = ("Main Till", "void_sent_item", self.manager)
        ref = ("POS Invoice", "POS-INV-100", {"qty": 1, "reason": "Guest changed mind"})
        with self.assertRaisesRegex(fixture.Invalid, "POS-AUTH-PIN"):
            self.api.authorise(*args, "1234", *ref)
        self.assertEqual(self.api.authorise(*args, "3579", *ref)["approver"], self.manager)

    def test_central_enrollment_requires_proof(self):
        self.frappe.db.get_singles_dict.return_value = {"disable_user_pass_login": "1"}
        self.frappe.db.get_single_value.return_value = 1
        with patch.object(self.api, "_check_password") as password:
            with self.assertRaisesRegex(fixture.Invalid, "URY-PIN-STEPUP-REQUIRED"):
                self.api.set_my_pin("secret-pass-1", "3579")
            password.assert_not_called()
            with self.assertRaisesRegex(fixture.Invalid, "POS-AUTH-REAUTH"):
                self.api.set_my_pin(pin_secret="3579")
            self.proof = True
            self.assertTrue(self.api.set_my_pin(pin_secret="3579")["ok"])
            self.assertFalse(self.proof)
            password.assert_not_called()

    def test_missing_floor_reauth_descriptor_fails_closed(self):
        self.frappe.db.get_singles_dict.return_value = {"disable_user_pass_login": "1"}
        self.frappe.db.get_single_value.return_value = 1
        self.case.descriptor["purpose"] = "other"
        self.assertFalse(self.api.my_pin_status()["can_manage_here"])
        with self.assertRaisesRegex(fixture.Invalid, "URY-PIN-STEPUP-REQUIRED"):
            self.api.set_my_pin(pin_secret="3579")
        self.assertFalse(self.pins)

    def test_zero_enrolled_managers(self):
        self.frappe.session.user = "cashier@example.test"
        self.assertEqual(self.api.list_approvers("Main Till", "void_sent_item"), [])
        self.assertEqual(self.frappe.response["approver_status"], "no_eligible_approvers")

    def test_password_needs_explicit_raw_disabled_value(self):
        raw = self.frappe.db.get_singles_dict
        with patch.object(self.api, "_check_password") as password:
            for settings in ({}, {"disable_user_pass_login": None}, {"disable_user_pass_login": ""},
                             {"disable_user_pass_login": "invalid"}, {"disable_user_pass_login": "1"},
                             RuntimeError("unreadable")):
                with self.subTest(settings=settings):
                    raw.side_effect = [settings]
                    with self.assertRaisesRegex(fixture.Invalid, "URY-PIN-STEPUP-REQUIRED"):
                        self.api.set_my_pin("secret-pass-1", "3579")
                    password.assert_not_called()
                    self.assertFalse(self.pins)

    def test_floor_role_and_amount_filter_direct_candidates(self):
        self.pins[self.manager] = "3579"
        self.frappe.session.user = "cashier@example.test"
        for roles, amount, eligible in (("Other Manager", 10, False), ("URY Manager", 51, False),
                                        ("Other Manager,\nURY Manager", 50, True)):
            with self.subTest(roles=roles, amount=amount):
                self.case.store.approval_limits["Hotel Co"].custom_floor_override_approver_roles = roles
                rows = self.api.list_approvers("Main Till", "void_sent_item", amount=amount)
                self.assertEqual([row["user"] for row in rows], [self.manager] if eligible else [])
                self.assertEqual(self.frappe.response["approver_status"],
                                 "available" if eligible else "no_eligible_approvers")

    def install_legacy_kamra(self):
        manager = Mock(return_value={"has_pin": True})
        self.case.install_external_pin_hooks(manager)
        path = "kamra.authz.verify_pos_override_pin"
        self.case.hooks["pos_override_pin_verifier"] = path
        self.case.hooks[f"__attr__:{path}"] = Mock()
        self.case.hooks["pos_override_pin_enrolled_users"] = "kamra.enrolled"
        self.case.hooks["__attr__:kamra.enrolled"] = lambda: [self.manager]
        return manager

    def test_legacy_manager_owns_status_and_enrollment(self):
        manager = self.install_legacy_kamra()
        status = self.api._floor_status_script()
        status.execute_method.side_effect = lambda: self.frappe.response.update(message={"store": "cashier_pin"})
        for script in (None, status):
            with self.subTest(script=script), patch.object(self.api, "_floor_status_script", return_value=script):
                self.assertTrue(self.api.my_pin_status()["has_pin"])
                self.api.set_my_pin("secret-pass-1", "3579")
                manager.assert_called_with("set", user=self.manager, pin="3579")
                self.assertFalse(self.pins)

    def test_legacy_provider_candidates_survive_without_horizontal_hashes(self):
        self.install_legacy_kamra()
        self.frappe.session.user = "cashier@example.test"
        with patch.object(self.api, "_floor_status_script", return_value=None):
            rows = self.api.list_approvers("Main Till", "void_sent_item")
        self.assertEqual([row["user"] for row in rows], [self.manager])

    def test_explicit_disabled_values_allow_password(self):
        for disabled in (0, "0", False):
            with self.subTest(disabled=disabled):
                self.frappe.db.get_singles_dict.return_value = {"disable_user_pass_login": disabled}
                self.assertTrue(self.api.set_my_pin("secret-pass-1", "3579")["ok"])

    def test_indeterminate_policy_refuses_passwordless_enrollment_before_setter(self):
        setter = self.api._floor_script("siteops_doa.set_my_floor_pin").execute_method
        for settings in ({}, {"disable_user_pass_login": None}, {"disable_user_pass_login": ""},
                         {"disable_user_pass_login": "invalid"}, RuntimeError("unreadable")):
            with self.subTest(settings=settings):
                self.frappe.db.get_singles_dict.side_effect = [settings]
                with self.assertRaisesRegex(fixture.Invalid, "URY-PIN-STEPUP-REQUIRED"):
                    self.api.set_my_pin(pin_secret="3579")
                setter.assert_not_called()

    def test_direct_listing_excludes_tracker_and_database_lockouts(self):
        self.pins[self.manager] = "3579"
        self.frappe.session.user = "cashier@example.test"
        for allowed, failures in ((False, 0), (True, 5), (True, 4)):
            tracker = Mock()
            tracker.is_user_allowed.return_value = allowed
            with self.subTest(allowed=allowed, failures=failures), (
                patch.object(self.api, "_pin_tracker", return_value=(tracker, 5, 15))
            ), patch.object(self.api, "_db_failed_pin_count", return_value=failures) as db_count:
                rows = self.api.list_approvers("Main Till", "void_sent_item")
                eligible = allowed and failures < 5
                self.assertEqual([row["user"] for row in rows], [self.manager] if eligible else [])
                self.assertEqual(self.frappe.response["approver_status"],
                                 "available" if eligible else "no_eligible_approvers")
                if allowed:
                    db_count.assert_called_once_with(self.manager, "Main Till", 15)

    def test_horizontal_status_uses_returned_store_despite_legacy_comment(self):
        manager = self.install_legacy_kamra()
        status = self.api._floor_status_script()
        status.script = "# Migrated from Cashier PIN"
        self.assertFalse(self.api.my_pin_status()["has_pin"])
        self.api.set_my_pin("secret-pass-1", "3579")
        self.assertEqual(self.pins, {self.manager: "3579"})
        manager.assert_not_called()

    def test_invalid_store_refuses_status_and_enrollment_without_delegation(self):
        manager = self.install_legacy_kamra()
        setter = self.api._floor_script("siteops_doa.set_my_floor_pin").execute_method
        status = self.api._floor_status_script()
        for state in ({}, {"store": None}, {"store": ""}, {"store": "unknown_store"}):
            status.execute_method.side_effect = lambda state=state: self.frappe.response.update(message=state)
            for endpoint, args in ((self.api.my_pin_status, ()), (self.api.set_my_pin, ("secret-pass-1", "3579"))):
                with self.subTest(state=state, endpoint=endpoint.__name__):
                    with self.assertRaisesRegex(fixture.Invalid, "POS-AUTH-UNAVAILABLE"):
                        endpoint(*args)
                    manager.assert_not_called()
                    setter.assert_not_called()
