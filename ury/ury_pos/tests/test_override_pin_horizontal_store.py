import unittest
from unittest.mock import patch

from ury.ury_pos import test_override as fixture


class TestHorizontalStore(unittest.TestCase):
    def setUp(self):
        self.case = fixture.TestOverrideContract()
        self.case.setUp()
        self.addCleanup(self.case.doCleanups)
        self.api = self.case.api()
        self.frappe = self.case.frappe
        self.manager = "manager@example.test"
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
