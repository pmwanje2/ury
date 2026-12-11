"""Public floor-pad and sign-in context for /pos."""

import importlib
import json
import os
from contextlib import chdir
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import frappe
from jinja2 import Environment
from werkzeug.exceptions import HTTPException
from werkzeug.wrappers import Request

ROOT = Path(__file__).resolve().parents[2]


def _render(**context):
    template = Environment().from_string((ROOT / "pos/index.html").read_text())
    return template.render(csrf_token="session-token", boot='"{}"', frappe=SimpleNamespace(lang="en"), **context)


class TestPosFloorPad(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch("frappe.translate.get_all_translations", return_value={}))

    def test_start_verifies_provider_transport_and_caches_only_selected_state(self):
        controller = importlib.import_module("ury.www.pos")
        from urllib.parse import parse_qs, urlsplit
        for kind, paired, url, allowed, prompt in [
            ("Custom", False, "https://id.test/auth?client_id=pos&state=s", True, ["login"]),
            ("Custom", False, "https://id.test/auth?client_id=pos&state=s&prompt=login", True, ["login"]),
            ("Google", False, "https://id.test/auth?client_id=pos&state=s", True, None),
            ("Google", False, "https://id.test/auth?client_id=pos&state=s&prompt=select_account", True, ["select_account"]),
            ("Custom", False, "http://localhost:9000/auth?client_id=pos&state=s", False, None),
            ("Custom", False, "http://id.test/auth?client_id=pos&state=s", False, None),
            ("Custom", False, "https://id.test/auth", False, None),
            ("Custom", False, "https://id.test/auth?state=s", False, None),
            ("Custom", False, "https://id.test/auth?client_id=%20&state=s", False, None),
            (None, False, "https://id.test/auth?client_id=pos&state=s", False, None),
        ]:
            with (
                self.subTest(kind=kind, paired=paired, url=url),
                patch.object(controller, "frappe", autospec=False) as fw,
                patch("ury.ury_pos.floor_pin.frappe", fw),
                patch("ury.login_policy.frappe", fw),
                patch.object(controller, "_device", return_value=object() if paired else None, create=True),
                patch("frappe.utils.oauth.get_oauth2_authorize_url", return_value=url) as authorize,
            ):
                provider = "google" if kind == "Google" else "maximus"
                fw.ValidationError = frappe.ValidationError
                fw.throw.side_effect = frappe.ValidationError
                fw.conf = {}
                fw.db.get_value.return_value = (kind, "pos") if kind else None
                fw.sessions.get_csrf_token.return_value = "token"
                import inspect
                start = inspect.unwrap(controller.start_floor_sso)
                if allowed:
                    response = start(provider)
                    self.assertEqual(parse_qs(urlsplit(response["auth_url"]).query).get("prompt"), prompt)
                    self.assertEqual(response["previous_session"], controller._receipt_copy_session("token"))
                    authorize.assert_called_once_with(provider, redirect_to="/pos?sso_login=1")
                    args, kwargs = fw.cache.set_value.call_args
                    self.assertEqual((args[0], kwargs), ("ury_floor_sso_state:s", {"expires_in_sec": 600}))
                    self.assertEqual(args[1]["provider"], provider)
                else:
                    with self.assertRaises(frappe.ValidationError):
                        start(provider)
                    fw.cache.set_value.assert_not_called()
                self.assertEqual(fw.db.get_value.call_args.args[:2], ("Social Login Key",
                    {"name": provider, "enable_social_login": 1}))

    def test_configured_client_is_shared_by_frappe_authorization_and_logout(self):
        import inspect
        from urllib.parse import parse_qs, urlsplit
        from frappe.utils import oauth
        from ury.ury_pos import floor_pin
        from ury.www import pos

        fw = MagicMock()
        fw.sessions.get_csrf_token.return_value = "csrf"
        fw.conf = {"maximus_login": {"client_id": "site-client", "client_secret": "fixture"}}
        fw.db.get_value.side_effect = lambda dt, filters, fields: (
            ("https://id.test", "row-client") if fields[0] == "base_url" else ("Custom", "row-client"))
        providers = {"maximus": {"flow_params": {"name": "maximus", "authorize_url": "https://id.test/auth"}}}
        with (
            patch("ury.login_policy.frappe", fw), patch.object(oauth, "frappe", fw), patch.object(pos, "frappe", fw),
            patch.object(floor_pin, "frappe", fw), patch.object(pos, "_device", return_value=None),
            patch.object(oauth, "get_oauth2_providers", return_value=providers),
            patch.object(oauth, "get_redirect_uri", return_value="https://pos.test/login"),
            patch.object(oauth, "create_oauth_state", return_value="nonce"),
        ):
            auth = inspect.unwrap(pos.start_floor_sso)("maximus")["auth_url"]
            logout = floor_pin._idp_logout_url()
            for url in (auth, logout):
                self.assertEqual(parse_qs(urlsplit(url).query)["client_id"], ["site-client"])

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

    def check_navigation(self, path, params, site, *, cookie=None, device=None, client_headers=None):
        from ury.ury_pos import floor_pin

        headers = {"Sec-Fetch-Dest": "document", "Sec-Fetch-Site": site, **(client_headers or {})}
        if cookie:
            headers["Cookie"] = cookie
        request = Request.from_values(path=path, query_string=params, headers=headers)
        with (
            patch.object(floor_pin.frappe, "request", request),
            patch.object(floor_pin.frappe, "form_dict", params),
            patch.object(floor_pin, "_device", return_value=device),
            patch.object(floor_pin.frappe, "get_system_settings", return_value=0),
        ):
            floor_pin.check_social_callback_context()

    def test_paired_callback_renders_recovery_page(self):
        path = "/api/method/frappe.integrations.oauth2_logins.custom/maximus"
        with self.assertRaises(HTTPException) as refused:
            self.check_navigation(path, {"code": "private-code"}, "same-origin", device=object(),
                                  client_headers={"Accept": "text/html"})
        response = refused.exception.get_response()
        self.assertEqual((response.status_code, response.mimetype), (403, "text/html"))
        html = response.get_data(as_text=True)
        for text in ("local POS PIN or password", "ask a POS manager", "/pos", 'href="/login"', "Back to Sign In"):
            self.assertIn(text, html)
        for text in ("Session Expired", "clear site cookies", "private-code"):
            self.assertNotIn(text, html)

    def test_paired_callback_returns_json_to_api_clients(self):
        for headers in ({"Accept": "application/json"}, {"X-Requested-With": "XMLHttpRequest"}):
            with self.subTest(headers=headers):
                with self.assertRaises(HTTPException) as refused:
                    self.check_navigation("/login", {"cmd": "frappe.integrations.oauth2_logins.login_via_google"},
                                          "same-origin", device=object(), client_headers=headers)
                response = refused.exception.get_response()
                self.assertEqual((response.status_code, response.mimetype), (403, "application/json"))
                self.assertIn("URY_FLOOR_SSO_PAIRED_FORBIDDEN", response.get_json()["message"])
                self.assertIn("POS manager", response.get_json()["message"])

    def test_callback_requests_cookie_check_regardless_of_fetch_metadata(self):
        params = {"code": "code", "state": "state"}
        legacy = {**params, "cmd": "frappe.integrations.oauth2_logins.login_via_google"}
        routes = [("/api/method/frappe.integrations.oauth2_logins.custom/id", params),
                  ("/", legacy), ("/login", legacy)]
        for path, args in routes:
            for site in ("cross-site", "none", "same-origin", "same-site"):
                with self.subTest(path=path, site=site):
                    with self.assertRaises(HTTPException) as check:
                        self.check_navigation(path, args, site)
                    response = check.exception.get_response()
                    self.assertEqual(response.status_code, 200)
                    self.assertIn("no-store", response.headers["Cache-Control"])
                    self.assertIn("SameSite=Strict", response.headers["Set-Cookie"])
                    self.assertIn("code=code&amp;state=state", response.get_data(as_text=True))
                    self.assertIn("_ury_cookie_check=1", response.get_data(as_text=True))

    def test_callback_reentry_requires_device_or_probe(self):
        path = "/api/method/frappe.integrations.oauth2_logins.custom/id"
        returned = {"code": "code", "state": "state", "_ury_cookie_check": "1"}
        with self.assertRaises(HTTPException) as refused:
            self.check_navigation(path, returned, "cross-site", device=object())
        self.assertEqual(refused.exception.get_response().status_code, 403)
        self.check_navigation(path, returned, "same-origin", cookie="__Host-ury-social-cookie-check=1")
        with self.assertRaises(frappe.AuthenticationError):
            self.check_navigation(path, returned, "same-origin")

    def test_non_callback_gets_pass_through_without_setting_cookies(self):
        from frappe.auth import CookieManager
        from werkzeug.wrappers import Response
        from ury.ury_pos import floor_pin

        cases = [
            ("/api/method/frappe.auth.get_logged_user", {"Sec-Fetch-Dest": "empty", "Sec-Fetch-Site": "same-origin"}),
            ("/api/resource/POS%20Invoice", {"Authorization": "token test-key:test-secret"}),
            ("/pos", {"Sec-Fetch-Dest": "document", "Sec-Fetch-Site": "cross-site"}),
        ]
        for path, headers in cases:
            with self.subTest(path=path):
                request = Request.from_values(path=path, method="GET", headers=headers)
                cookies = CookieManager()
                framework = SimpleNamespace(request=request, form_dict={}, local=SimpleNamespace(cookie_manager=cookies))
                with patch.object(floor_pin, "frappe", framework):
                    self.assertIsNone(floor_pin.check_social_callback_context())
                response = Response()
                cookies.flush_cookies(response)
                self.assertEqual(response.headers.getlist("Set-Cookie"), [])

    def test_native_login_page_uses_fetch_metadata_for_display(self):
        for site in ("none", "same-origin", "same-site"):
            with self.subTest(site=site):
                self.check_navigation("/login", {}, site)
        with self.assertRaises(HTTPException) as check:
            self.check_navigation("/login", {}, "cross-site")
        self.assertIn("_ury_cookie_check=1", check.exception.get_response().get_data(as_text=True))

    def test_sso_start_is_rate_limited(self):
        import inspect
        controller = importlib.import_module("ury.www.pos")
        self.assertIn("@rate_limit(limit=20, seconds=60)", inspect.getsource(controller.start_floor_sso))

    def test_pos_template_defaults_to_unknown_without_floor_context(self):
        html = _render()
        self.assertIn("window.floor_pad", html)
        self.assertIn('"policy_error": true', html)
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
            patch.object(controller.frappe, "get_system_settings", return_value=1),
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

            with patch.object(controller, "get_floor_pad", side_effect=RuntimeError("policy unavailable")):
                failed = controller.get_context({})
                self.assertIs(failed["floor_pad"]["policy_error"], True)

        self.assertEqual(json.loads(json.loads(context["boot"]))["disable_user_pass_login"], 1)
        self.assertIs(result, context)
        self.assertEqual(context["floor_pad"], {"paired": True, "till_open": True})
        self.assertEqual(set(context["floor_pad"]), {"paired", "till_open"})
        self.assertNotRegex(json.dumps(context["floor_pad"]).lower(), r"pin|hash|device[_ ]?id")
        self.assertEqual(context["csrf_token"], "session-token")


@unittest.skipUnless(os.environ.get("URY_TEST_SITE"), "requires a disposable URY bench site")
class TestPairedCentralSso(unittest.TestCase):
    def test_paired_guest_starts_maximus_with_open_or_closed_till(self):
        from urllib.parse import parse_qs, quote, urlsplit
        from ury.ury_pos import floor_pin
        from ury.www.pos import start_floor_sso

        self.enterContext(chdir(os.environ["FRAPPE_SITES_PATH"]))
        frappe.init(site=os.environ["URY_TEST_SITE"], sites_path=os.environ["FRAPPE_SITES_PATH"])
        self.addCleanup(frappe.destroy)
        frappe.connect()
        self.addCleanup(frappe.db.rollback)
        frappe.set_user("Guest")
        frappe.local.session.data = frappe._dict(csrf_token="test-session")
        frappe.local.request_ip = "127.0.0.1"
        profile = frappe.get_doc({"doctype": "POS Profile", "name": "U2 Test Terminal",
                                 "custom_floor_pin_login": 1})
        profile.db_insert()
        key = frappe.get_doc({"doctype": "Social Login Key", "name": "maximus",
                             "social_login_provider": "Custom", "enable_social_login": 1,
                             "client_id": "test-client", "authorize_url": "https://id.test/authorize"})
        key.db_insert()
        frappe.conf.maximus_login = {"client_id": "test-client", "client_secret": "fixture",
                                     "redirect_uri": "https://pos.test/callback"}
        payload = f"v1|{profile.name}|0123456789abcdef|0|test"
        signature = floor_pin._digest("ury-floor-device-v1", payload)
        frappe.local.request = Request.from_values(method="POST", headers={
            "Cookie": "ury_floor_device=" + quote(f"{payload}|{signature}", safe="")})
        self.assertEqual(floor_pin._device()[0].name, profile.name)
        frappe.db.set_single_value("System Settings", "disable_user_pass_login", 1)
        frappe.local.system_settings = frappe.get_doc("System Settings")
        for till_open in (False, True):
            with self.subTest(till_open=till_open):
                if till_open:
                    frappe.get_doc({"doctype": "POS Opening Entry", "name": "U2 Test Opening",
                                    "status": "Open", "docstatus": 1, "pos_profile": profile.name}).db_insert()
                self.assertEqual(floor_pin._till_open(profile), till_open)
                pad = floor_pin.get_floor_pad()
                self.assertTrue(pad["central_login"])
                self.assertTrue(pad["paired"])
                self.assertTrue(pad["floor_pin_login"])
                self.assertEqual(pad["till_open"], till_open)
                result = start_floor_sso("maximus")
                auth = urlsplit(result["auth_url"])
                self.assertEqual(auth.hostname, "id.test")
                query = parse_qs(auth.query)
                self.assertEqual(query.get("prompt"), ["login"])
                self.assertEqual(query.get("max_age"), ["300"])
                state = query["state"][0]
                self.assertEqual(
                    frappe.cache.get_value(f"ury_floor_sso_state:{state}"),
                    {"provider": "maximus", "paired": True},
                )


if __name__ == "__main__":
    unittest.main()
