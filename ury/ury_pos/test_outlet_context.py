import unittest
from datetime import datetime
from unittest.mock import patch

from ury.ury_pos import test_multi_outlet_switcher as fixtures


class TestShiftState(unittest.TestCase):
    def assert_state(self, now, expected):
        store, frappe, context, _, _ = fixtures.TestMultiOutletSwitcherAndBusinessDate._env(self)
        shift = {"period_start_date": "2026-12-01 10:00:00", "custom_business_date": "2026-12-01"}
        with patch.object(context, "get_profile_active_shift", return_value=shift):
            frappe.utils.now_datetime = lambda: datetime.fromisoformat(now)
            result = context.get_business_date_and_report_meta("Main Grill POS")
        self.assertEqual(result["business_date_state"], expected)
        self.assertEqual(result["expected_business_date"], now[:10])
        self.assertEqual(result["shift_post_until"], "2026-12-02 10:00:00")

    def test_current(self):
        self.assert_state("2026-12-01 23:00:00", "current")

    def test_lagging(self):
        self.assert_state("2026-12-02 09:00:00", "lagging")

    def test_expiring(self):
        self.assert_state("2026-12-02 09:01:00", "expiring")

    def test_expired(self):
        self.assert_state("2026-12-02 10:00:01", "expired")
