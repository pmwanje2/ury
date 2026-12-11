import inspect
import unittest
from urllib.parse import parse_qs, urlsplit
from unittest.mock import MagicMock, patch

import frappe
from ury.www import mosaic
from ury.ury_pos import floor_pin


class MosaicCentralSSO(unittest.TestCase):
    def setUp(self):
        self.policy = self.enterContext(patch.object(mosaic, "central_login_policy", return_value=True))
        self.enterContext(patch("frappe.translate.get_all_translations", return_value={}))
        self.start = inspect.unwrap(mosaic.start_central_sso)

    def test_native_authorization_and_callback(self):
        with patch.object(frappe, "db", MagicMock()) as db, patch.object(frappe, "conf", {}), \
             patch("frappe.utils.oauth.get_oauth2_authorize_url",
                   return_value="https://id.test/auth?client_id=kds&state=fresh") as authorize, \
             patch.object(frappe, "cache", MagicMock()) as cache, patch.object(frappe, "request", MagicMock()) as request, \
             patch.object(frappe, "form_dict", {"state": "fresh"}), patch.object(frappe, "flags", MagicMock()) as flags, \
             patch.object(floor_pin, "_central_login_enabled", return_value=True):
            db.get_value.return_value = ("Custom", "kds")
            result = self.start()
            authorize.assert_called_once_with("maximus", redirect_to="/mosaic")
            self.assertEqual(parse_qs(urlsplit(result["auth_url"]).query)["prompt"], ["login"])
            cache.set_value.assert_not_called()
            cache.get_value.return_value = None
            request.path = "/api/method/frappe.integrations.oauth2_logins.custom/maximus"
            request.method = "GET"
            request.cookies = {"__Host-ury-social-cookie-check": "1"}
            floor_pin.check_social_callback_context()
            floor_pin.validate_floor_sso_login("kitchen", "maximus", {})
            self.assertIsNone(flags.floor_sso_state)

    def test_requires_central_policy(self):
        for value in (False, None):
            self.policy.return_value = value
            with self.assertRaises(frappe.PermissionError):
                self.start()

    def test_rejects_invalid_destinations(self):
        for path in ("//evil.com", "https://x", "/app", "\\x", "/pos", "/mosaic/../app",
                     "/mosaic/%2e%2e/pos", "/mosaical", "/mosaic?next=javascript:foo"):
            with self.subTest(path=path), self.assertRaises(frappe.ValidationError):
                self.start(path)
