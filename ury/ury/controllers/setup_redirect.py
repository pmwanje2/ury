import posixpath
from urllib.parse import unquote

import frappe

# Paths that must keep working during setup (wizard SPA, APIs, static files, login).
_SKIP_PREFIXES = ("ury", "api", "assets", "files", "private", "login")

# Desk / default landing paths that should send an incomplete site to the URY wizard.
# PathResolver strips leading slashes, so these are first-segment matches.
_REDIRECT_PREFIXES = ("", "app", "desk", "apps", "setup-wizard")

# Frappe's installer points the Desk home page at its setup wizard and only
# moves it on in the final "Wrapping up" stage. A stage that fails before that
# leaves the page behind, while earlier stages' implicit DDL commits keep the
# completion flags they already wrote -- so setup reads as complete.
_WIZARD_HOME_PAGE = "setup-wizard"
_DESK_HOME_PAGE = "Workspaces"

# Role-based landing page routing applied after setup is complete.
# A user qualifies for a restricted landing only when they hold the
# matching role but do NOT hold any of the elevated roles that grant
# full Desk access.
_ELEVATED_ROLES = {"URY Manager", "URY Admin", "System Manager", "Administrator"}
_CASHIER_ROLES = {"URY Cashier"}
_CAPTAIN_ROLES = {"URY Captain"}
_CASHIER_HOME = "/pos"
_CAPTAIN_HOME = "/ury/serve"

# Boots arrive in parallel, and every one of them sees the same stale pair.
# Without a claim they all attempt the same write and deadlock each other on
# tabDefaultValue's SELECT ... FOR UPDATE. The claim expires so that a repair
# that dies mid-flight is retried rather than blocked forever.
_REPAIR_LOCK_KEY = "ury_setup_repair_in_flight"
_REPAIR_LOCK_TTL = 60

# Floor sessions (PIN and Phase 2 paired MAX\MUS SSO) are restricted to floor surfaces
# and cannot reach Desk routes or Desk APIs.
_FLOOR_SESSION_METHODS = frozenset({"pin", "floor_sso"})
_FLOOR_FORBIDDEN_FIRST_SEGMENTS = frozenset({"app", "desk", "apps", "setup-wizard"})
_FLOOR_FORBIDDEN_METHOD_PREFIXES = ("frappe.desk.", "frappe.apps.")
_FLOOR_ALLOWED_DESK_METHODS = frozenset({
    "frappe.desk.doctype.notification_log.notification_log.mark_as_read",
})
_FLOOR_DESK_FORBIDDEN_MESSAGE = (
    "Floor tablet sessions cannot access Desk. Sign in on an unpaired workstation."
)


def _is_setup_complete_safe():
    """`frappe.is_setup_complete()` without letting a boot-time failure raise."""
    try:
        return bool(frappe.is_setup_complete())
    except Exception:
        return False


def is_ury_setup_complete():
    """Return True only once both Frappe's own setup wizard AND URY's Step 2
    (branch/rooms/tables/menu/payment/users) have completed.

    Frappe's `setup_complete()` flips `System Settings.setup_complete` to 1 at
    the end of Step 1, before Step 2 has run -- so that flag alone is not a
    trustworthy signal that URY is actually ready to use. A Branch record only
    exists once Step 2's `submit_configure_data` has finished, so require both.
    """
    if not _is_setup_complete_safe():
        return False
    return bool(frappe.db.exists("Branch", {}))


def _setup_wizard_target():
    """Which wizard step to send the user back to.

    If a Company already exists (Step 1 done) but no Branch exists yet (Step 2
    not done), resume at Step 2 -- resubmitting Step 1 throws "Setup already
    completed". Otherwise start at Step 0.
    """
    if frappe.db.exists("Company", {}) and not frappe.db.exists("Branch", {}):
        return "/ury/setup-wizard/1"
    return "/ury/setup-wizard/0"


def _normalize_path(path):
    return (path or "").strip("/")


def _first_segment(path):
    normalized = _normalize_path(path)
    return normalized.split("/")[0] if normalized else ""


def _should_redirect_to_ury_setup(path):
    """True when a logged-in user on a Desk/landing path should be sent to the URY wizard."""
    if frappe.session.user == "Guest":
        return False
    if is_ury_setup_complete():
        return False

    first = _first_segment(path)
    if first in _SKIP_PREFIXES:
        return False
    return first in _REDIRECT_PREFIXES


def website_path_resolver(path):
    """Send incomplete sites to the URY wizard before Desk is rendered.

    Used as the `website_path_resolver` hook so the redirect happens inside
    PathResolver (which handles frappe.Redirect) rather than before_request
    (which ignores frappe.local.response type=redirect on page GETs).
    """
    from frappe.website.path_resolver import resolve_path
    import werkzeug.routing.exceptions

    if _should_redirect_to_ury_setup(path):
        frappe.local.flags.redirect_location = _setup_wizard_target()
        raise frappe.Redirect(302)

    try:
        return resolve_path(path)
    except werkzeug.routing.exceptions.RequestRedirect as e:
        frappe.flags.redirect_location = e.new_url
        raise frappe.Redirect(e.code)


def _role_based_home_page():
    """Return a restricted landing URL for cashier / captain-only users.

    Returns ``None`` when the user holds an elevated role (URY Manager,
    URY Admin, System Manager) or when no restricted rule applies, so
    that callers can fall through to the standard Desk home page.
    """
    if frappe.session.user in ("Guest", "Administrator"):
        return None
    roles = set(frappe.get_roles())
    if roles & _ELEVATED_ROLES:
        return None
    if roles & _CASHIER_ROLES:
        return _CASHIER_HOME
    if roles & _CAPTAIN_ROLES:
        return _CAPTAIN_HOME
    return None


def _is_floor_session():
    session = getattr(frappe, "session", None)
    if not session or getattr(session, "user", None) in (None, "Guest"):
        return False
    data = getattr(session, "data", None)
    if not isinstance(data, dict):
        return False
    return data.get("floor_auth_method") in _FLOOR_SESSION_METHODS


def _normalized_request_path(path):
    if not isinstance(path, str):
        return "/"
    raw = unquote(path)
    if "\\" in raw or "\x00" in raw:
        return None
    norm = posixpath.normpath(raw or "/")
    return norm if norm.startswith("/") else "/" + norm


def _extract_api_methods(norm_path, cmd=None):
    methods = []
    if "/method/" in norm_path:
        tail = norm_path.split("/method/", 1)[1].strip("/")
        if tail:
            methods.append(tail)
    if isinstance(cmd, str) and cmd.strip():
        methods.append(cmd.strip())
    return methods


def _is_desk_request(path, cmd=None):
    norm = _normalized_request_path(path)
    if norm is None:
        return True
    stripped = norm.strip("/")
    first = stripped.split("/", 1)[0].lower() if stripped else ""
    if first in _FLOOR_FORBIDDEN_FIRST_SEGMENTS:
        return True
    for method in _extract_api_methods(norm, cmd):
        lowered = method.lower()
        if lowered in _FLOOR_ALLOWED_DESK_METHODS:
            continue
        if any(lowered.startswith(prefix) for prefix in _FLOOR_FORBIDDEN_METHOD_PREFIXES):
            return True
    return False


def guard_floor_request_user():
    """Reject mismatched floor requests and keep floor sessions off Desk routes and APIs."""
    request = getattr(frappe.local, "request", None)
    if request is None:
        return
    expected = request.headers.get("X-URY-Floor-User")
    if not expected and (request.path == "/printview" or request.path.startswith("/api/method/ury.ury.api.ury_print.")):
        expected = request.args.get("ury_floor_print_user")
    if isinstance(expected, str) and expected and (expected != frappe.session.user or expected == "Guest"):
        frappe.local.response_headers["X-URY-Floor-Error"] = "URY_FLOOR_SESSION_MISMATCH"
        # Session resume may already have queued Set-Cookie headers. A late
        # mismatch response must not overwrite a newer login in another tab.
        manager = frappe.local.cookie_manager
        identity_cookies = {"sid", "user_id", "full_name", "user_image", "user_lang", "system_user"}
        for key in identity_cookies:
            manager.cookies.pop(key, None)
        manager.to_delete = [key for key in manager.to_delete if key not in identity_cookies]
        # AuthenticationError would requeue deletions in Frappe's error handler.
        frappe.local.response["floor_error"] = "URY_FLOOR_SESSION_MISMATCH"
        raise frappe.PermissionError("URY_FLOOR_SESSION_MISMATCH")

    if _is_floor_session():
        form_dict = getattr(frappe, "form_dict", None)
        cmd = form_dict.get("cmd") if isinstance(form_dict, dict) else None
        if not cmd:
            args = getattr(request, "args", None)
            if args is not None and hasattr(args, "get"):
                raw_cmd = args.get("cmd")
                cmd = raw_cmd if isinstance(raw_cmd, str) else None
        if _is_desk_request(getattr(request, "path", None), cmd=cmd):
            frappe.local.response_headers["X-URY-Floor-Error"] = "URY_FLOOR_DESK_FORBIDDEN"
            frappe.local.response["floor_error"] = "URY_FLOOR_DESK_FORBIDDEN"
            raise frappe.PermissionError(
                f"URY_FLOOR_DESK_FORBIDDEN: {frappe._(_FLOOR_DESK_FORBIDDEN_MESSAGE)}"
            )


def on_session_creation(login_manager=None):
    """Hint login toward the wizard on incomplete sites.

    Role-restricted landings (/pos, /ury/serve) are handled by the JS
    bootinfo redirect in setup_redirect.js, not here, because setting
    home_page to a full URL path causes the Desk SPA to attempt a
    Frappe Page DocType lookup which raises DoesNotExistError.
    """
    # Bind the API response to the account Frappe authenticated after alias and OTP resolution.
    request = getattr(frappe.local, "request", None)
    if login_manager and request and request.path == "/api/method/login" and login_manager.user != "Guest":
        frappe.local.response["authenticated_user"] = login_manager.user
    if not is_ury_setup_complete():
        frappe.local.response["message"] = "Logged In"
        frappe.local.response["home_page"] = _setup_wizard_target()


def _has_stale_wizard_home_page():
    """True when setup reads as complete but Desk still lands on the wizard.

    Desk cannot resolve that pair: it opens `home_page`, the wizard page sees
    `setup_complete` and bounces straight back to /app, forever.
    """
    if not _is_setup_complete_safe():
        return False
    return frappe.db.get_default("desktop:home_page") == _WIZARD_HOME_PAGE


def _claim_repair():
    """Take the single-flight claim for the repair, or report it is taken."""
    try:
        return bool(
            frappe.cache.set(
                frappe.cache.make_key(_REPAIR_LOCK_KEY), 1, nx=True, ex=_REPAIR_LOCK_TTL
            )
        )
    except Exception:
        # No cache to coordinate through: skip the write rather than race it.
        return False


def repair_interrupted_setup():
    """Finish the wrap-up a failed setup stage skipped.

    A stage that raises rolls back, but DDL run by earlier stages has already
    committed implicitly -- including the Installed Application rows that make
    `frappe.is_setup_complete()` true. Frappe's final stage never runs, so the
    Desk home page keeps pointing at the wizard and Desk loops between /app and
    the wizard page with no way out through the UI.

    Running Frappe's own wrap-up is the repair: it is what the missing stage
    would have done, and it is idempotent.
    """
    from frappe.desk.page.setup_wizard.setup_wizard import disable_future_access

    if not _has_stale_wizard_home_page():
        return False

    if frappe.local.flags.read_only or getattr(frappe.local, "request", None) is None:
        # Nothing to write into: leave the boot-time override to unwedge Desk,
        # and repair on the next writable request.
        return False

    if not _claim_repair():
        return False

    try:
        disable_future_access()
        frappe.db.commit()  # nosemgrep -- boot path; the repair must outlive this request
    except frappe.QueryDeadlockError:
        # Someone else is writing the same row. Their repair stands; this boot
        # still gets the override below, so nothing is left wedged.
        frappe.db.rollback()
        return False

    return True


def extend_bootinfo(bootinfo):
    """Expose URY setup status for the Desk JS fallback redirect.

    Do not fake bootinfo.setup_complete — sessions.py overwrites that flag
    after extend_bootinfo runs.
    """
    complete = is_ury_setup_complete()
    bootinfo.ury_setup_complete = complete
    if not complete:
        bootinfo.ury_setup_wizard_target = _setup_wizard_target()

    if frappe.session.user == "Guest":
        return

    try:
        repaired = repair_interrupted_setup()
    except Exception:
        # Never let a repair attempt break the boot the user is waiting on.
        frappe.log_error(title="URY setup repair failed")
        repaired = False

    # Whether or not the stored default could be rewritten, this boot must not
    # hand Desk the pair it loops on. A cached boot carries the stale value too.
    if (repaired or bootinfo.get("home_page") == _WIZARD_HOME_PAGE) and _is_setup_complete_safe():
        bootinfo["home_page"] = _DESK_HOME_PAGE

    # Role-restricted landing for cashier / captain-only users.
    if complete:
        restricted = _role_based_home_page()
        if restricted:
            bootinfo["ury_role_home_page"] = restricted
