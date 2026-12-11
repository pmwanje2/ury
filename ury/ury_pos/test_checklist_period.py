"""Site-less tests for checklist period date using shift business date (U-MIDNIGHT-1)."""

from __future__ import annotations

import importlib.util
import sys
import unittest
from datetime import date, datetime
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[2]


class Record(dict):
    __getattr__ = dict.get
    __setattr__ = dict.__setitem__


def _load_module(name: str, rel_path: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / rel_path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


class TestChecklistPeriodUsesBusinessDate(unittest.TestCase):
    def setUp(self):
        self.clock = SimpleNamespace(now=datetime(2026, 12, 11, 0, 15, 0))
        self.has_business_date_field = True
        self.openings = []
        self.queried_fields = []
        self.quality_reviews = set()

        fw = ModuleType("frappe")
        fw.ValidationError = type("ValidationError", (Exception,), {})
        fw.PermissionError = type("PermissionError", (Exception,), {})
        fw._ = lambda msg: msg
        fw.whitelist = lambda *a, **kw: (lambda fn: fn)
        fw.session = SimpleNamespace(user="cashier@example.test")
        fw.flags = SimpleNamespace()
        fw.cache = MagicMock()
        fw.defaults = MagicMock()
        fw.throw = lambda msg, exc=None: (_ for _ in ()).throw((exc or fw.ValidationError)(msg))

        def _get_meta(dt):
            m = SimpleNamespace()
            m.has_field = lambda fn: dt == "POS Opening Entry" and fn == "custom_business_date" and self.has_business_date_field
            return m

        fw.get_meta = _get_meta

        def _get_all(dt, filters=None, fields=None, **kw):
            if dt == "POS Opening Entry":
                requested = list(fields or [])
                self.queried_fields.append(requested)
                return [Record({f: row.get(f) for f in requested}) for row in self.openings]
            return []

        def _db_exists(filt):
            if isinstance(filt, dict) and filt.get("doctype") == "Quality Review":
                return (str(filt.get("date")), filt.get("owner")) in self.quality_reviews
            return False

        fw.get_all = _get_all
        fw.get_value = lambda dt, filters=None, fieldname=None: "Till A" if dt == "POS Profile" else None
        fw.get_doc = lambda dt, name=None: (
            Record(roles=[Record(role="URY Cashier")])
            if dt == "User"
            else Record(name="Till A", dependent_checklist=[Record(role="URY Cashier", goal="Opening Goal")])
        )
        fw.db = SimpleNamespace(exists=_db_exists, get_value=lambda *a, **kw: None)

        utils = ModuleType("frappe.utils")
        utils.cint = lambda v: int(v or 0)
        utils.flt = lambda v, p=None: round(float(v or 0), p) if p is not None else float(v or 0)
        utils.today = lambda: self.clock.now.date().isoformat()
        utils.getdate = lambda v=None: (
            v if isinstance(v, date) and not isinstance(v, datetime)
            else datetime.fromisoformat(str(v)).date() if v
            else self.clock.now.date()
        )
        utils.nestedset = MagicMock()
        utils.validate_phone_number = MagicMock()
        fw.utils = utils

        self.fw = fw
        self.enterContext(patch.dict(sys.modules, {
            "frappe": fw,
            "frappe.utils": utils,
        }))
        sys.modules.pop("ury.ury_pos.api", None)
        sys.modules.pop("ury.ury.hooks.check_list", None)
        self.pos_api = _load_module("ury.ury_pos.api", "ury/ury_pos/api.py")
        self.pos_api.getBranch = lambda: "Branch A"
        self.check_list = _load_module("ury.ury.hooks.check_list", "ury/ury/hooks/check_list.py")

    def test_checklist_period_uses_business_date(self):
        """Both _checklist_period_date and check_list.checklist prefer custom_business_date over posting_date,
        and stay meta-guarded when POS Opening Entry has no custom_business_date column."""
        # Shift opened after midnight on calendar 2026-12-11, still on business date 2026-12-10
        self.openings = [
            Record(
                name="POS-OPE-MID-1",
                branch="Branch A",
                posting_date="2026-12-11",
                custom_business_date="2026-12-10",
                docstatus=1,
                status="Open",
            )
        ]
        self.quality_reviews = {("2026-12-10", "cashier@example.test")}

        with self.subTest("api_checklist_period_date_prefers_custom_business_date"):
            self.queried_fields.clear()
            self.assertEqual(self.pos_api._checklist_period_date("Branch A"), "2026-12-10")
            self.assertIn("custom_business_date", self.queried_fields[-1])

        with self.subTest("check_list_hook_prefers_custom_business_date"):
            self.queried_fields.clear()
            res = self.check_list.checklist()
            self.assertEqual(res["pos_open"], 1)
            self.assertEqual(res["pos_posting_date"], "2026-12-10")
            self.assertEqual(res["checklist"], 1)
            self.assertIn("custom_business_date", self.queried_fields[-1])

        with self.subTest("fallback_to_posting_date_when_custom_business_date_blank"):
            self.openings[0]["custom_business_date"] = None
            self.quality_reviews = {("2026-12-11", "cashier@example.test")}
            self.assertEqual(self.pos_api._checklist_period_date("Branch A"), "2026-12-11")
            res = self.check_list.checklist()
            self.assertEqual(res["pos_posting_date"], "2026-12-11")
            self.assertEqual(res["checklist"], 1)

        with self.subTest("meta_guarded_when_custom_business_date_column_absent"):
            self.has_business_date_field = False
            self.openings[0]["custom_business_date"] = "2026-12-10"
            self.queried_fields.clear()
            self.assertEqual(self.pos_api._checklist_period_date("Branch A"), "2026-12-11")
            self.assertNotIn("custom_business_date", self.queried_fields[-1])

            self.queried_fields.clear()
            res = self.check_list.checklist()
            self.assertEqual(res["pos_posting_date"], "2026-12-11")
            self.assertNotIn("custom_business_date", self.queried_fields[-1])

        with self.subTest("no_open_shift_uses_site_date"):
            self.openings = []
            self.assertEqual(self.pos_api._checklist_period_date("Branch A"), date(2026, 12, 11))
            self.assertEqual(self.check_list.checklist(), {"pos_open": 0})


if __name__ == "__main__":
    unittest.main()
