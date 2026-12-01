import unittest
from datetime import datetime
from unittest.mock import patch

from ury.ury_pos import test_multi_outlet_switcher as fixtures


class TestShiftState(unittest.TestCase):
    def assert_state(self, now, expected, cutoff=None, pinned="2026-12-01", deadline="2026-12-02 00:00:00"):
        store, frappe, context, _, _ = fixtures.TestMultiOutletSwitcherAndBusinessDate._env(self)
        shift = {"period_start_date": "2026-12-01 10:00:00", "custom_business_date": pinned}
        with patch.object(context, "get_profile_active_shift", return_value=shift):
            frappe.utils.now_datetime = lambda: datetime.fromisoformat(now)
            if cutoff:
                frappe.get_meta = lambda dt: fixtures.Row(has_field=lambda key: key == "custom_business_day_start")
                frappe.db.get_value = lambda *args: cutoff
                frappe.utils.get_time = lambda value: datetime.fromisoformat("2026-12-01 " + value).time()
            result = context.get_business_date_and_report_meta("Main Grill POS")
        self.assertEqual(result["business_date_state"], expected)
        self.assertEqual(result["expected_business_date"], "2026-12-01" if cutoff and now[11:19] < cutoff else now[:10])
        self.assertEqual(result["shift_post_until"], deadline)

    def test_current(self):
        self.assert_state("2026-12-01 23:00:00", "current")

    def test_lagging(self):
        self.assert_state("2026-12-01 12:00:00", "lagging", pinned="2026-11-30")

    def test_expiring(self):
        self.assert_state("2026-12-01 23:01:00", "expiring")

    def test_expired(self):
        self.assert_state("2026-12-02 00:00:01", "expired")

    def test_exact_native_boundary(self):
        self.assert_state("2026-12-02 00:00:00", "expired")

    def test_cutoff_boundary(self):
        self.assert_state("2026-12-02 04:00:01", "expired", cutoff="04:00:00", deadline="2026-12-02 04:00:00")
