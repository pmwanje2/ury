"""Site-less tests for cross-midnight main-cashier opening checks (U-MIDNIGHT-1)."""

from __future__ import annotations

import importlib.util
import sys
import unittest
from datetime import date, datetime, time, timedelta
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[3]


class Record(dict):
    __getattr__ = dict.get
    __setattr__ = dict.__setitem__


class _NoBusinessDateReadDoc(Record):
    """Sub-cashier POS Opening Entry before Before Insert server script stamps custom_business_date (T6)."""

    def __getattr__(self, name):
        if name == "custom_business_date":
            raise AssertionError("main_pos_open_check must not read doc.custom_business_date (T6)")
        return super().__getattr__(name)

    def get(self, key, default=None):
        if key == "custom_business_date":
            raise AssertionError("main_pos_open_check must not read doc.custom_business_date (T6)")
        return super().get(key, default)

    def __getitem__(self, key):
        if key == "custom_business_date":
            raise AssertionError("main_pos_open_check must not read doc.custom_business_date (T6)")
        return super().__getitem__(key)


def _load_module(name: str, rel_path: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / rel_path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def _parse_time(value):
    if isinstance(value, time):
        return value
    if isinstance(value, timedelta):
        total = int(value.total_seconds()) % (24 * 3600)
        return time(total // 3600, (total % 3600) // 60, total % 60)
    parts = [int(p) for p in str(value).split(":")]
    while len(parts) < 3:
        parts.append(0)
    return time(parts[0], parts[1], parts[2])


def _parse_datetime(value):
    if isinstance(value, datetime):
        return value
    if isinstance(value, date):
        return datetime(value.year, value.month, value.day)
    return datetime.fromisoformat(str(value))


class TestMainCashierOpenShiftAcrossMidnight(unittest.TestCase):
    def setUp(self):
        self.clock = SimpleNamespace(now=datetime(2026, 12, 11, 0, 6, 0))
        self.hotel_property = "Hotel A"
        self.hotel_business_date = "2026-12-10"
        self.profile_cutoff = None
        self.night_audits = []
        self.openings = []
        self.profile = Record(
            name="Till A",
            branch="Branch A",
            company="Hotel Co",
            custom_enable_multiple_cashier=1,
            custom_business_day_start=None,
            applicable_for_users=[
                Record(user="main@example.test", custom_main_cashier=1),
                Record(user="sub@example.test", custom_main_cashier=0),
            ],
        )

        fw = ModuleType("frappe")
        fw.ValidationError = type("ValidationError", (Exception,), {})
        fw.PermissionError = type("PermissionError", (Exception,), {})
        fw._ = lambda msg: msg
        fw.whitelist = lambda *a, **kw: (lambda fn: fn)
        fw.session = SimpleNamespace(user="sub@example.test", sid="sid-1")
        fw.flags = SimpleNamespace()
        fw.cache = MagicMock()
        fw.defaults = MagicMock()

        def _throw(msg, exc=None, title=None):
            raise (exc or fw.ValidationError)(msg)

        fw.throw = _throw

        def _get_meta(dt):
            fields = {
                ("POS Opening Entry", "custom_business_date"),
                ("POS Profile", "custom_business_day_start"),
                ("Branch", "custom_property"),
                ("Property", "business_date"),
                ("Property", "company"),
                ("Night Audit Run", "finished_at"),
            }
            m = SimpleNamespace()
            m.has_field = lambda fn: (dt, fn) in fields
            return m

        fw.get_meta = _get_meta

        def _matches_filters(row, filters):
            if not isinstance(filters, dict):
                return True
            for key, expected in filters.items():
                actual = row.get(key)
                if isinstance(expected, (list, tuple)) and len(expected) == 2 and expected[0] == "in":
                    if actual not in expected[1]:
                        return False
                elif str(actual) != str(expected):
                    return False
            return True

        def _get_all(dt, filters=None, fields=None, pluck=None, **kw):
            if dt == "POS Opening Entry":
                rows = [r for r in self.openings if _matches_filters(r, filters)]
                if pluck:
                    return [r.get(pluck) for r in rows]
                if fields:
                    return [Record({f: r.get(f) for f in fields}) for r in rows]
                return rows
            if dt == "Property":
                if self.hotel_property:
                    return [self.hotel_property] if pluck else [Record(name=self.hotel_property)]
                return []
            return []

        def _exists(dt, filt=None):
            if dt == "DocType":
                return filt in ("Property", "Night Audit Run")
            if dt == "POS Opening Entry" and isinstance(filt, dict):
                rows = [r for r in self.openings if _matches_filters(r, filt)]
                return rows[0]["name"] if rows else None
            return None

        def _get_value(dt, filters=None, fieldname=None, as_dict=False, **kw):
            if dt == "POS Profile" and filters == "Till A":
                if fieldname == "custom_business_day_start":
                    return self.profile_cutoff
                return self.profile.get(fieldname)
            if dt == "Branch" and filters == "Branch A" and fieldname == "custom_property":
                return self.hotel_property
            if dt == "Property" and filters == self.hotel_property and fieldname == "business_date":
                return self.hotel_business_date
            if dt == "Night Audit Run" and isinstance(filters, dict):
                for row in self.night_audits:
                    if (
                        row.get("property") == filters.get("property")
                        and str(row.get("business_date")) == str(filters.get("business_date"))
                        and row.get("status") in ("Completed", "Completed with Warnings")
                    ):
                        return row
                return None
            return None

        fw.db = SimpleNamespace(
            exists=_exists,
            get_value=_get_value,
            sql=lambda *a, **kw: [],
            count=lambda *a, **kw: 0,
        )
        fw.get_cached_value = _get_value
        fw.get_all = _get_all
        fw.get_doc = lambda dt, name=None: self.profile if dt == "POS Profile" and name == "Till A" else Record(name=name)
        fw.get_roles = lambda user=None: ["URY Cashier"]
        fw.has_permission = lambda *a, **kw: True

        utils = ModuleType("frappe.utils")
        utils.cint = lambda v: int(v or 0)
        utils.flt = lambda v, p=None: round(float(v or 0), p) if p is not None else float(v or 0)
        utils.today = lambda: self.clock.now.date().isoformat()
        utils.now = lambda: self.clock.now.strftime("%Y-%m-%d %H:%M:%S")
        utils.now_datetime = lambda: self.clock.now
        utils.get_datetime = _parse_datetime
        utils.get_time = _parse_time
        utils.getdate = lambda v=None: _parse_datetime(v).date() if v else self.clock.now.date()
        utils.nestedset = MagicMock()
        utils.validate_phone_number = MagicMock()
        fw.utils = utils

        self.fw = fw
        self.enterContext(patch.dict(sys.modules, {
            "frappe": fw,
            "frappe.utils": utils,
        }))
        sys.modules.pop("ury.ury_pos.business_date", None)
        sys.modules.pop("ury.ury_pos.outlet_context", None)
        sys.modules.pop("ury.ury_pos.api", None)
        sys.modules.pop("ury.ury.hooks.ury_pos_opening_entry", None)
        self.business_date = _load_module("ury.ury_pos.business_date", "ury/ury_pos/business_date.py")
        self.outlet_context = _load_module("ury.ury_pos.outlet_context", "ury/ury_pos/outlet_context.py")
        self.opening_hook = _load_module("ury.ury.hooks.ury_pos_opening_entry", "ury/ury/hooks/ury_pos_opening_entry.py")
        self.pos_api = _load_module("ury.ury_pos.api", "ury/ury_pos/api.py")

    def test_main_cashier_open_shift_across_midnight(self):
        """Main cashier shift opened on 12-10 remains valid after 00:00 while business day 12-10 is open;
        closed or expired shifts are refused, and doc.custom_business_date is never read (T6)."""
        self.openings = [
            Record(
                name="POS-OPE-MAIN-1",
                branch="Branch A",
                pos_profile="Till A",
                user="main@example.test",
                posting_date="2026-12-10",
                period_start_date="2026-12-10 07:00:00",
                custom_business_date="2026-12-10",
                docstatus=1,
                status="Open",
            )
        ]
        sub_doc = _NoBusinessDateReadDoc(
            name="POS-OPE-SUB-1",
            branch="Branch A",
            pos_profile="Till A",
            user="sub@example.test",
            posting_date="2026-12-11",
        )

        # 1. Cross-midnight at 00:06 with hotel business_date still 2026-12-10 -> ALLOWED
        self.clock.now = datetime(2026, 12, 11, 0, 6, 0)
        self.hotel_business_date = "2026-12-10"
        with self.subTest("main_pos_open_check_cross_midnight"):
            self.assertEqual(self.opening_hook.main_pos_open_check(sub_doc, "before_save"), 0)
        with self.subTest("get_main_cashier_status_cross_midnight"):
            status = self.pos_api._get_main_cashier_status("Till A")
            self.assertTrue(status["enabled"])
            self.assertTrue(status["main_cashier_configured"])
            self.assertTrue(status["main_cashier_open"])

        # 2. Night audit rolled hotel business_date to 2026-12-11 -> REFUSED (business_date_state == "closed")
        self.clock.now = datetime(2026, 12, 11, 2, 0, 0)
        self.hotel_business_date = "2026-12-11"
        with self.subTest("closed_business_date_refused"):
            with self.assertRaisesRegex(self.fw.ValidationError, "Main Cashier POS must be open"):
                self.opening_hook.main_pos_open_check(sub_doc, "before_save")
            self.assertFalse(self.pos_api._get_main_cashier_status("Till A")["main_cashier_open"])

        # 3. Cutoff site (04:00, no hotel): active at 02:00, expired at 04:05
        self.hotel_property = None
        self.hotel_business_date = None
        self.profile_cutoff = "04:00:00"
        self.openings[0]["custom_business_date"] = None
        self.openings[0]["period_start_date"] = "2026-12-10 18:00:00"

        with self.subTest("cutoff_active_before_deadline"):
            self.clock.now = datetime(2026, 12, 11, 2, 0, 0)
            self.assertEqual(self.opening_hook.main_pos_open_check(sub_doc, "before_save"), 0)
            self.assertTrue(self.pos_api._get_main_cashier_status("Till A")["main_cashier_open"])

        with self.subTest("cutoff_expired_after_deadline"):
            self.clock.now = datetime(2026, 12, 11, 4, 5, 0)
            with self.assertRaisesRegex(self.fw.ValidationError, "Main Cashier POS must be open"):
                self.opening_hook.main_pos_open_check(sub_doc, "before_save")
            self.assertFalse(self.pos_api._get_main_cashier_status("Till A")["main_cashier_open"])

        # 4. Unconfigured site (no cutoff, no hotel) after midnight -> expired -> REFUSED
        with self.subTest("unconfigured_after_midnight_refused"):
            self.profile_cutoff = None
            self.clock.now = datetime(2026, 12, 11, 0, 6, 0)
            with self.assertRaisesRegex(self.fw.ValidationError, "Main Cashier POS must be open"):
                self.opening_hook.main_pos_open_check(sub_doc, "before_save")
            self.assertFalse(self.pos_api._get_main_cashier_status("Till A")["main_cashier_open"])


if __name__ == "__main__":
    unittest.main()
