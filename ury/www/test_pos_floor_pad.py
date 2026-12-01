"""Public floor-pad and sign-in context for /pos."""

import importlib
import json
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import frappe
from jinja2 import Environment

ROOT = Path(__file__).resolve().parents[2]


def _render(**context):
    template = Environment().from_string((ROOT / "pos/index.html").read_text())
    return template.render(csrf_token="session-token", boot='"{}"', frappe=SimpleNamespace(lang="en"), **context)


class TestPosFloorPad(unittest.TestCase):
    def test_start_verifies_provider_transport_and_caches_only_selected_state(self):
        controller = importlib.import_module("ury.www.pos")
        from urllib.parse import parse_qs, urlsplit
        for kind, paired, url, allowed, prompt in [
            ("Custom", False, "https://id.test/auth?state=s", True, None),
            ("Google", False, "https://id.test/auth?state=s", True, None),
            ("Custom", False, "http://localhost:9000/auth?state=s", True, None),
            ("Custom", False, "http://id.test/auth?state=s", False, None),
            ("Custom", False, "https://id.test/auth", False, None),
            (None, False, "https://id.test/auth?state=s", False, None),
        ]:
            with (
                self.subTest(kind=kind, paired=paired, url=url),
                patch.object(controller, "frappe", autospec=False) as fw,
                patch.object(controller, "_device", return_value=object() if paired else None, create=True),
                patch("frappe.utils.oauth.get_oauth2_authorize_url", return_value=url) as authorize,
            ):
                fw.ValidationError = frappe.ValidationError
                fw.throw.side_effect = frappe.ValidationError
                fw.db.get_value.return_value = kind
                fw.sessions.get_csrf_token.return_value = "token"
                import inspect
                start = inspect.unwrap(controller.start_floor_sso)
                if allowed:
                    response = start("company")
                    self.assertEqual(parse_qs(urlsplit(response["auth_url"]).query).get("prompt"), prompt)
                    self.assertEqual(response["previous_session"], controller._receipt_copy_session("token"))
                    authorize.assert_called_once_with("company", redirect_to="/pos?sso_login=1")
                    args, kwargs = fw.cache.set_value.call_args
                    self.assertEqual((args[0], kwargs), ("ury_floor_sso_state:s", {"expires_in_sec": 600}))
                    self.assertEqual(args[1]["provider"], "company")
                else:
                    with self.assertRaises(frappe.ValidationError):
                        start("company")
                    fw.cache.set_value.assert_not_called()
                fw.db.get_value.assert_called_once_with("Social Login Key",
                    {"name": "company", "enable_social_login": 1}, "social_login_provider")

    def test_paired_start_refuses_before_minting_provider_state(self):
        import inspect
        controller = importlib.import_module("ury.www.pos")
        with (
            patch.object(controller, "_device", return_value=object()),
            patch.object(controller.frappe, "db", MagicMock()),
            patch("frappe.utils.oauth.get_oauth2_authorize_url", return_value="https://id.test/?state=s") as authorize,
        ):
            with self.assertRaisesRegex(frappe.PermissionError, "URY_FLOOR_SSO_PAIRED_FORBIDDEN"):
                inspect.unwrap(controller.start_floor_sso)("company")
            authorize.assert_not_called()

    def test_cross_site_native_callback_rechecks_device_before_code_exchange(self):
        from werkzeug.exceptions import HTTPException
        from werkzeug.test import EnvironBuilder
        from werkzeug.wrappers import Request
        from ury.ury_pos import floor_pin
        path = "/api/method/frappe.integrations.oauth2_logins.custom/id"
        params = {"code": "code", "state": "state"}
        def check_return(path, params, headers):
            request = Request(EnvironBuilder(path=path, query_string=params, headers=headers).get_environ())
            with (
                patch.object(floor_pin.frappe, "request", request),
                patch.object(floor_pin.frappe, "form_dict", params),
                patch.object(floor_pin, "_device", return_value=None),
            ):
                floor_pin.check_social_callback_context()

        for url, args in [(path, params), ("/", {**params, "cmd": "frappe.integrations.oauth2_logins.login_via_google"})]:
            with self.subTest(url=url), self.assertRaises(HTTPException) as check:
                check_return(url, args, {"Sec-Fetch-Site": "cross-site"})
            response = check.exception.get_response()
            self.assertEqual(response.status_code, 200)
            self.assertIn("no-store", response.headers["Cache-Control"])
            self.assertIn("SameSite=Strict", response.headers["Set-Cookie"])
            self.assertIn("code=code&amp;state=state", response.get_data(as_text=True))
            self.assertIn("_ury_cookie_check=1", response.get_data(as_text=True))
        returned = {**params, "_ury_cookie_check": "1"}
        check_return(path, returned, {"Sec-Fetch-Site": "same-origin", "Sec-Fetch-Dest": "document"})
        check_return(path, returned, {"Cookie": "__Host-ury-social-cookie-check=1"})
        with self.assertRaises(frappe.AuthenticationError):
            check_return(path, returned, {})

    def test_sso_start_is_rate_limited(self):
        import inspect
        controller = importlib.import_module("ury.www.pos")
        self.assertIn("@rate_limit(limit=20, seconds=60)", inspect.getsource(controller.start_floor_sso))

    def test_pos_template_defaults_to_unpaired_without_floor_context(self):
        html = _render()
        self.assertIn("window.floor_pad", html)
        self.assertIn('"paired": false', html)
        self.assertIn('"till_open": false', html)
        self.assertNotRegex(html.lower(), r'"(?:pin|hash|device[_ ]?id)"\s*:')

    def test_pos_template_exposes_floor_pad_context(self):
        html = _render(floor_pad={"paired": True, "till_open": True})
        self.assertIn("window.floor_pad", html)
        self.assertIn('"paired": true', html)
        self.assertIn('"till_open": true', html)

    def test_pos_context_contains_floor_pad_from_floor_pin_seam(self):
        controller = importlib.import_module("ury.www.pos")
        self.assertTrue(hasattr(controller, "get_floor_pad"), "ury/www/pos.py must read the floor_pin seam")
        context = {}
        with (
            patch.object(controller, "get_floor_pad", return_value={"paired": True, "till_open": True}),
            patch.object(controller.frappe, "get_cached_doc", return_value=SimpleNamespace(app_name=None, app_logo=None, favicon=None)),
            patch.object(controller.frappe, "get_hooks", return_value={}),
            patch("frappe.website.doctype.website_theme.website_theme.get_active_theme", return_value=None),
            patch.object(controller.frappe.sessions, "get_csrf_token", return_value="session-token"),
            patch.object(controller.frappe, "db", MagicMock()),
            patch.object(controller.frappe, "session", SimpleNamespace(user="Guest")),
            patch.object(controller.frappe.website.utils, "get_boot_data", return_value={}),
            # Site-free: frappe.conf is a werkzeug local proxy that is unbound without frappe.init.
            patch.object(controller.frappe, "conf", frappe._dict()),
            patch.object(controller.frappe.utils, "get_build_version", return_value="build"),
        ):
            result = controller.get_context(context)

        self.assertIs(result, context)
        self.assertEqual(context["floor_pad"], {"paired": True, "till_open": True})
        self.assertEqual(set(context["floor_pad"]), {"paired", "till_open"})
        self.assertNotRegex(json.dumps(context["floor_pad"]).lower(), r"pin|hash|device[_ ]?id")
        self.assertEqual(context["csrf_token"], "session-token")


if __name__ == "__main__":
    unittest.main()
