"""Floor sign-in after the site switches a paired tablet to central login."""

from ury.ury_pos.test_floor_pin import Denied, Doc, FloorPinTestCase, Invalid, Unauthenticated


class TestCentralLogin(FloorPinTestCase):
	def setUp(self):
		super().setUp()
		self.floor = self.pair()
		self.frappe.get_system_settings.side_effect = {"disable_user_pass_login": 1}.__getitem__
		self.frappe.session.data = Doc()

	def test_native_switch_disables_paired_profile(self):
		self.assertIs(self.floor._enabled(self.profile), False)
		self.assertIsNone(self.floor._device())

	def test_login_context_keeps_only_central_provider(self):
		central = {"name": "maximus", "auth_url": "/central"}
		context = {"provider_logins": [central, {"name": "google"}], "social_login": True}
		self.floor.restrict_floor_login_context(context)
		self.assertEqual(context, {"provider_logins": [central], "social_login": True})

	def test_central_callback_needs_no_pairing_probe(self):
		self.frappe.request.path = "/api/method/frappe.integrations.oauth2_logins.custom/maximus"
		self.frappe.request.method = "GET"
		self.floor.check_social_callback_context()

	def test_central_login_accepts_state_started_before_switch(self):
		self.frappe.form_dict["state"] = "previous"
		self.frappe.cache.get_value.return_value = {"provider": "maximus", "paired": True}
		self.frappe.cache.delete.return_value = 1
		self.floor.validate_floor_sso_login(self.user, "maximus", {})

	def test_other_provider_cannot_create_session_even_without_pairing(self):
		self.frappe.request.cookies.clear()
		with self.assertRaises(Unauthenticated):
			self.floor.validate_floor_sso_login(self.user, "google", {})

	def test_cannot_sign_in_with_pin(self):
		self.refused("URY_FLOOR_PIN_CENTRAL", Unauthenticated, self.sign_in)
		self.frappe.local.login_manager.login_as.assert_not_called()
		self.assertNotIn("pin", self.frappe.form_dict)

	def test_manager_cannot_issue_pin(self):
		self.refused("URY_FLOOR_PIN_CENTRAL", Invalid, lambda: self.floor.issue_pin(self.user, self.profile.name))
		self.frappe.db.set_value.assert_not_called()

	def test_pad_offers_only_enabled_central_provider(self):
		rows = [Doc(name="maximus", provider_name="Central", enable_social_login=1),
			Doc(name="google", provider_name="Other", enable_social_login=1)]
		def get_all(doctype, filters, **kwargs):
			self.assertEqual(doctype, "Social Login Key")
			return [r for r in rows if all(r.get(k) == v for k, v in filters.items())]
		self.frappe.get_all.side_effect = get_all
		for enabled in (1, 0):
			with self.subTest(enabled=enabled):
				rows[0].enable_social_login = enabled
				pad = self.floor.get_floor_pad()
				self.assertIs(pad.get("central_login"), True)
				self.assertIs(pad["paired"], False)
				self.assertEqual(pad["social_logins"], [{"name": "maximus", "provider_name": "Central"}] if enabled else [])

	def test_central_unpair_refuses_guest_and_other_profile_writer(self):
		self.frappe.local.cookie_manager.set_cookie.reset_mock()
		self.frappe.has_permission.side_effect = lambda dt, permission, doc: doc == "Other POS"
		for user in ("Guest", self.user):
			with self.subTest(user=user):
				self.frappe.session.user = user
				self.refused("URY_FLOOR_PIN_NOT_PERMITTED", Denied, self.floor.unpair_device)
				self.frappe.local.cookie_manager.set_cookie.assert_not_called()
				self.frappe.local.login_manager.logout.assert_not_called()

	def test_local_mode_retains_floor_pairing(self):
		self.frappe.get_system_settings.side_effect = None
		self.assertTrue(self.floor._enabled(self.profile))
		self.assertEqual(self.floor._device()[0], self.profile)
		self.assertEqual(self.floor.get_floor_pad()["social_logins"], [])

	def test_signed_in_stale_unpair_expires_cookie_audits_and_logs_out(self):
		self.frappe.has_permission.side_effect = lambda dt, permission, doc: doc is self.profile and permission == "write"
		for central, profile_pin in ((1, 1), (0, 0)):
			with self.subTest(central=central, profile_pin=profile_pin):
				self.frappe.get_system_settings.side_effect = None
				self.frappe.get_system_settings.return_value = central
				self.profile.custom_floor_pin_login = profile_pin
				user = self.frappe.session.user
				self.frappe.local.cookie_manager.set_cookie.reset_mock()
				self.frappe.local.login_manager.logout.reset_mock()
				self.audit.reset_mock()
				self.frappe.has_permission.reset_mock()
				self.floor.unpair_device(expected_user=user)
				self.frappe.has_permission.assert_called_once_with("POS Profile", "write", self.profile)
				self.frappe.local.cookie_manager.set_cookie.assert_called_once_with(
					"ury_floor_device", "", max_age=0, httponly=True, secure=True, samesite="Strict")
				self.frappe.local.login_manager.logout.assert_called_once_with()
				self.audit.assert_called_once_with(f"Floor tablet unpaired by {user}", user, operation="Logout")

	def test_manager_can_revoke_legacy_pin_in_central_mode(self):
		result = self.floor.revoke_pin(self.user, self.profile.name)
		self.assertTrue(result["revoked"])
		self.frappe.db.set_value.assert_called_once_with(
			"User", self.user, "custom_floor_pin_hash", None, update_modified=False)

	def test_string_switch_controls_floor_pin(self):
		self.frappe.get_system_settings.side_effect = None
		for value, enabled in (("0", False), ("1", True)):
			with self.subTest(value=value):
				self.frappe.get_system_settings.return_value = value
				self.assertIs(self.floor._central_login_enabled(), enabled)
				self.assertEqual(bool(self.floor._device()), not enabled)

	def test_manager_cannot_pair_device_in_central_mode(self):
		self.refused("URY_FLOOR_PIN_CENTRAL", Invalid, lambda: self.floor.pair_device(self.profile.name, "Tablet"))
