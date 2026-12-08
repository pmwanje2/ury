import frappe
from ury.ury.tests.dashboard_fixtures import mock_branch_companies
from frappe.tests.utils import FrappeTestCase
from unittest.mock import patch, MagicMock
from datetime import datetime, timedelta
from ury.ury.api.ury_service_line import (
    get_service_line,
    get_running_low,
    _bin_actual_qty,
)


class TestGetServiceLine(FrappeTestCase):

    def setUp(self):
        mock_branch_companies(self, {"URY Branch": "A"})

    @patch("ury.ury.api.ury_service_line.frappe.cache")
    def test_cache_hit_returns_immediately(self, mock_cache_obj):
        mock_cache_instance = MagicMock()
        mock_cache_obj.return_value = mock_cache_instance
        cached_data = [{"table": "Table 1", "stage": "open", "minutes": None}]
        mock_cache_instance.get_value.side_effect = [None, cached_data]

        result = get_service_line(branch="URY Branch")

        self.assertEqual(result, cached_data)
        mock_cache_instance.get_value.assert_called_with("ury_dashboard_service_line:mgr:'URY Branch':'A':None:(('URY Branch', 'A'),):(None,)")

    @patch("ury.ury.api.ury_service_line.frappe.cache")
    @patch("ury.ury.api.ury_service_line.frappe.get_all")
    def test_unoccupied_table_stage_open(self, mock_get_all, mock_cache_obj):
        mock_cache_instance = MagicMock()
        mock_cache_obj.return_value = mock_cache_instance
        mock_cache_instance.get_value.return_value = None

        mock_get_all.return_value = [
            frappe._dict({
                "name": "Table 1",
                "occupied": 0,
                "latest_invoice_time": None,
                "is_take_away": 0,
            })
        ]

        result = get_service_line(branch="URY Branch")

        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["table"], "Table 1")
        self.assertEqual(result[0]["stage"], "open")
        self.assertIsNone(result[0]["minutes"])

    @patch("ury.ury.api.ury_service_line.frappe.cache")
    @patch("ury.ury.api.ury_service_line.frappe.db.sql")
    @patch("ury.ury.api.ury_service_line.frappe.get_all")
    @patch("ury.ury.api.ury_service_line.get_datetime")
    def test_occupied_table_stage_fired_when_kot_not_served(self, mock_get_datetime, mock_get_all, mock_sql, mock_cache_obj):
        mock_cache_instance = MagicMock()
        mock_cache_obj.return_value = mock_cache_instance
        mock_cache_instance.get_value.return_value = None

        now = datetime(2026, 8, 19, 14, 30, 0)
        # get_datetime() is called twice in source with different args: once
        # bare for "now", once with invoice.creation to normalize it.
        # A plain return_value would collapse both calls to the same value
        # and always yield a zero minute delta, so use side_effect to mimic
        # real get_datetime's passthrough-on-datetime-arg behavior.
        mock_get_datetime.side_effect = lambda *args: now if not args else args[0]

        mock_get_all.return_value = [
            frappe._dict({
                "name": "Table 2",
                "occupied": 1,
                "branch": "URY Branch",
                "seating_checks": "[]",
                "latest_invoice_time": datetime(2026, 8, 19, 14, 0, 0),
                "is_take_away": 0,
            })
        ]

        mock_sql.return_value = [frappe._dict({"name": "INV-001", "creation": datetime(2026, 8, 19, 14, 0)})]
        self.enterContext(patch("ury.ury.api.ury_service_line.owned_kots", return_value=[frappe._dict({"order_status": "Ready For Prepare"})]))

        result = get_service_line(branch="URY Branch")

        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["stage"], "fired")
        self.assertEqual(result[0]["minutes"], 30)

    @patch("ury.ury.api.ury_service_line.frappe.cache")
    @patch("ury.ury.api.ury_service_line.frappe.db.sql")
    @patch("ury.ury.api.ury_service_line.frappe.get_all")
    @patch("ury.ury.api.ury_service_line.get_datetime")
    def test_occupied_table_stage_served_when_kot_served(self, mock_get_datetime, mock_get_all, mock_sql, mock_cache_obj):
        mock_cache_instance = MagicMock()
        mock_cache_obj.return_value = mock_cache_instance
        mock_cache_instance.get_value.return_value = None

        now = datetime(2026, 8, 19, 14, 30, 0)
        mock_get_datetime.return_value = now

        mock_get_all.return_value = [
            frappe._dict({
                "name": "Table 3",
                "occupied": 1,
                "branch": "URY Branch",
                "seating_checks": "[]",
                "latest_invoice_time": datetime(2026, 8, 19, 14, 0, 0),
                "is_take_away": 0,
            })
        ]

        mock_sql.return_value = [frappe._dict({"name": "INV-002", "creation": datetime(2026, 8, 19, 14, 0)})]
        self.enterContext(patch("ury.ury.api.ury_service_line.owned_kots", return_value=[frappe._dict({"order_status": "Served"})]))

        result = get_service_line(branch="URY Branch")

        self.assertEqual(result[0]["stage"], "served")

    @patch("ury.ury.api.ury_service_line.frappe.cache")
    @patch("ury.ury.api.ury_service_line.frappe.db.sql")
    @patch("ury.ury.api.ury_service_line.frappe.get_all")
    @patch("ury.ury.api.ury_service_line.get_datetime")
    def test_occupied_table_stage_seated_when_no_invoice(self, mock_get_datetime, mock_get_all, mock_sql, mock_cache_obj):
        mock_cache_instance = MagicMock()
        mock_cache_obj.return_value = mock_cache_instance
        mock_cache_instance.get_value.return_value = None

        now = datetime(2026, 8, 19, 14, 30, 0)
        mock_get_datetime.return_value = now

        mock_get_all.return_value = [
            frappe._dict({
                "name": "Table 4",
                "occupied": 1,
                "branch": "URY Branch",
                "seating_checks": "[]",
                "latest_invoice_time": datetime(2026, 8, 19, 14, 15, 0),
                "is_take_away": 0,
            })
        ]

        mock_sql.return_value = []

        result = get_service_line(branch="URY Branch")

        self.assertEqual(result[0]["stage"], "seated")

    @patch("ury.ury.api.ury_service_line.frappe.cache")
    @patch("ury.ury.api.ury_service_line.frappe.db.sql")
    @patch("ury.ury.api.ury_service_line.frappe.get_all")
    @patch("ury.ury.api.ury_service_line.get_datetime")
    def test_take_away_table_is_skipped(self, mock_get_datetime, mock_get_all, mock_sql, mock_cache_obj):
        mock_cache_instance = MagicMock()
        mock_cache_obj.return_value = mock_cache_instance
        mock_cache_instance.get_value.return_value = None

        now = datetime(2026, 8, 19, 14, 30, 0)
        mock_get_datetime.return_value = now

        mock_get_all.return_value = [
            frappe._dict({
                "name": "Take Away Table",
                "occupied": 1,
                "branch": "URY Branch",
                "seating_checks": "[]",
                "latest_invoice_time": datetime(2026, 8, 19, 14, 0, 0),
                "is_take_away": 1,
            })
        ]

        result = get_service_line(branch="URY Branch")

        self.assertEqual(len(result), 0)
        mock_sql.assert_not_called()

    @patch("ury.ury.api.ury_service_line.frappe.cache")
    @patch("ury.ury.api.ury_service_line.frappe.db.sql")
    @patch("ury.ury.api.ury_service_line.frappe.get_all")
    @patch("ury.ury.api.ury_service_line.get_datetime")
    def test_table_stage_over_when_minutes_exceed_75(self, mock_get_datetime, mock_get_all, mock_sql, mock_cache_obj):
        mock_cache_instance = MagicMock()
        mock_cache_obj.return_value = mock_cache_instance
        mock_cache_instance.get_value.return_value = None

        now = datetime(2026, 8, 19, 15, 45, 0)
        mock_get_datetime.side_effect = lambda *args: now if not args else args[0]

        mock_get_all.return_value = [
            frappe._dict({
                "name": "Table 5",
                "occupied": 1,
                "branch": "URY Branch",
                "seating_checks": "[]",
                "latest_invoice_time": datetime(2026, 8, 19, 14, 0, 0),
                "is_take_away": 0,
            })
        ]

        mock_sql.return_value = [frappe._dict({"name": "INV-003", "creation": datetime(2026, 8, 19, 14, 0)})]
        self.enterContext(patch("ury.ury.api.ury_service_line.owned_kots", return_value=[frappe._dict({"order_status": "Served"})]))

        result = get_service_line(branch="URY Branch")

        self.assertEqual(result[0]["stage"], "over")
        self.assertEqual(result[0]["minutes"], 105)


class TestGetRunningLow(FrappeTestCase):

    def setUp(self):
        self.enterContext(patch("frappe.get_all", return_value=["Kitchen - U"]))
        mock_branch_companies(self, {"URY Branch": "A"})

    @patch("ury.ury.api.ury_service_line.frappe.cache")
    def test_cache_hit_returns_immediately(self, mock_cache_obj):
        mock_cache_instance = MagicMock()
        mock_cache_obj.return_value = mock_cache_instance
        cached_data = [
            {
                "item_code": "ITEM1",
                "item_name": "Item One",
                "remaining": 50,
                "qty_sold_today": 10,
                "eta_minutes": 300,
                "data_quality_issue": False,
            }
        ]
        mock_cache_instance.get_value.return_value = cached_data

        result = get_running_low(branch="URY Branch")

        self.assertEqual(result, cached_data)
        mock_cache_instance.get_value.assert_called_once()

    @patch("ury.ury.api.ury_service_line._bin_actual_qty")
    @patch("ury.ury.api.ury_service_line.frappe.cache")
    @patch("ury.ury.api.ury_service_line.frappe.db.get_value")
    @patch("ury.ury.api.ury_service_line.frappe.db.sql")
    @patch("ury.ury.api.ury_service_line.get_datetime")
    @patch("ury.ury.api.ury_service_line._business_day_bounds")
    def test_running_low_with_items(self, mock_bounds, mock_get_datetime, mock_sql, mock_get_value, mock_cache_obj, mock_bin_qty):
        mock_cache_instance = MagicMock()
        mock_cache_obj.return_value = mock_cache_instance
        mock_cache_instance.get_value.return_value = None

        shift_start = datetime(2026, 8, 19, 0, 0, 0)
        current_time = datetime(2026, 8, 19, 4, 0, 0)
        mock_get_datetime.return_value = current_time
        mock_bounds.return_value = (shift_start, datetime(2026, 8, 20))

        mock_sql.return_value = [
            frappe._dict({
                "item_code": "ITEM1",
                "item_name": "Item One",
                "qty_sold": 10,
            })
        ]

        mock_get_value.return_value = "Kitchen - U"
        mock_bin_qty.return_value = 50

        result = get_running_low(branch="URY Branch")

        self.assertGreater(len(result), 0)
        first_item = result[0]
        self.assertEqual(first_item["item_code"], "ITEM1")
        self.assertEqual(first_item["remaining"], 50)
        self.assertEqual(first_item["qty_sold_today"], 10)
        self.assertIsNotNone(first_item["eta_minutes"])
        self.assertGreater(first_item["eta_minutes"], 0)
        self.assertFalse(first_item["data_quality_issue"])

    @patch("ury.ury.api.ury_service_line._bin_actual_qty")
    @patch("ury.ury.api.ury_service_line.frappe.cache")
    @patch("ury.ury.api.ury_service_line.frappe.db.get_value")
    @patch("ury.ury.api.ury_service_line.frappe.db.sql")
    @patch("ury.ury.api.ury_service_line.get_datetime")
    @patch("ury.ury.api.ury_service_line._business_day_bounds")
    def test_running_low_negative_stock_flags_data_quality(self, mock_bounds, mock_get_datetime, mock_sql, mock_get_value, mock_cache_obj, mock_bin_qty):
        mock_cache_instance = MagicMock()
        mock_cache_obj.return_value = mock_cache_instance
        mock_cache_instance.get_value.return_value = None

        shift_start = datetime(2026, 8, 19, 0, 0, 0)
        current_time = datetime(2026, 8, 19, 2, 0, 0)
        mock_get_datetime.return_value = current_time
        mock_bounds.return_value = (shift_start, datetime(2026, 8, 20))

        mock_sql.return_value = [
            frappe._dict({
                "item_code": "ITEM2",
                "item_name": "Item Two",
                "qty_sold": 5,
            })
        ]

        mock_get_value.return_value = "Kitchen - U"
        mock_bin_qty.return_value = -20

        result = get_running_low(branch="URY Branch")

        first_item = result[0]
        self.assertTrue(first_item["data_quality_issue"])
        self.assertEqual(first_item["remaining"], 0)

    @patch("ury.ury.api.ury_service_line.frappe.cache")
    @patch("ury.ury.api.ury_service_line.frappe.db.get_value")
    @patch("ury.ury.api.ury_service_line.frappe.db.sql")
    @patch("ury.ury.api.ury_service_line.get_datetime")
    @patch("ury.ury.api.ury_service_line._business_day_bounds")
    def test_running_low_no_items_sold(self, mock_bounds, mock_get_datetime, mock_sql, mock_get_value, mock_cache_obj):
        mock_cache_instance = MagicMock()
        mock_cache_obj.return_value = mock_cache_instance
        mock_cache_instance.get_value.return_value = None

        shift_start = datetime(2026, 8, 19, 0, 0, 0)
        current_time = datetime(2026, 8, 19, 2, 0, 0)
        mock_get_datetime.return_value = current_time
        mock_bounds.return_value = (shift_start, datetime(2026, 8, 20))

        mock_sql.return_value = []

        result = get_running_low(branch="URY Branch")

        self.assertEqual(result, [])
        mock_get_value.assert_not_called()

    @patch("ury.ury.api.ury_service_line._bin_actual_qty")
    @patch("ury.ury.api.ury_service_line.frappe.cache")
    @patch("ury.ury.api.ury_service_line.frappe.db.get_value")
    @patch("ury.ury.api.ury_service_line.frappe.db.sql")
    @patch("ury.ury.api.ury_service_line.get_datetime")
    @patch("ury.ury.api.ury_service_line._business_day_bounds")
    def test_running_low_no_branch(self, mock_bounds, mock_get_datetime, mock_sql, mock_get_value, mock_cache_obj, mock_bin_qty):
        mock_cache_instance = MagicMock()
        mock_cache_obj.return_value = mock_cache_instance
        mock_cache_instance.get_value.return_value = None

        shift_start = datetime(2026, 8, 19, 0, 0, 0)
        current_time = datetime(2026, 8, 19, 3, 0, 0)
        mock_get_datetime.return_value = current_time
        mock_bounds.return_value = (shift_start, datetime(2026, 8, 20))

        mock_sql.return_value = [
            frappe._dict({
                "item_code": "ITEM3",
                "item_name": "Item Three",
                "sell_rate": 5,
                "qty_sold": 20,
            })
        ]

        # branch=None skips the POS Profile warehouse lookup entirely (see
        # `if branch:` guard in get_running_low), so only the per-item Bin
        # lookup fires — a single call, not two.
        mock_bin_qty.return_value = 100

        result = get_running_low(branch=None)

        self.assertGreater(len(result), 0)
        first_item = result[0]
        self.assertEqual(first_item["item_code"], "ITEM3")
        self.assertEqual(first_item["remaining"], 100)
        mock_get_value.assert_not_called()
        mock_bin_qty.assert_called_once_with("ITEM3", None)


class TestBinActualQty(FrappeTestCase):

    @patch("ury.ury.api.ury_service_line.frappe.get_all")
    def test_sums_with_warehouse(self, mock_get_all):
        mock_get_all.return_value = [10, 5.5, -2]
        self.assertEqual(_bin_actual_qty("ITEM1", "Kitchen - U"), 13.5)
        mock_get_all.assert_called_once_with(
            "Bin", filters={"item_code": "ITEM1", "warehouse": "Kitchen - U"}, pluck="actual_qty"
        )

    @patch("ury.ury.api.ury_service_line.frappe.get_all")
    def test_sums_without_warehouse(self, mock_get_all):
        mock_get_all.return_value = []
        self.assertEqual(_bin_actual_qty("ITEM1"), 0.0)
        mock_get_all.assert_called_once_with(
            "Bin", filters={"item_code": "ITEM1"}, pluck="actual_qty"
        )


class TestServiceLineRealPermissionBoundary(FrappeTestCase):
	"""Exercise both panels with real login roles and a branch-assigned cashier."""

	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		from ury.ury.tests.factories import make_user, make_branch

		cls.no_role_user = make_user(
			email="p4r3-serviceline-norole@ury.test", first_name="Employee", roles=[]
		).name
		cls.cashier_user = make_user(
			email="p4r3-serviceline-cashier@ury.test", first_name="Cashier", roles=["URY Cashier"]
		).name
		company = "Service Panel Test Co"
		if not frappe.db.exists("Company", company):
			frappe.get_doc(dict(doctype="Company", name=company, company_name=company, abbr="SPTC",
			                    default_currency="USD", country="Uganda")).db_insert()
		make_branch(branch="Dashboard service test", company=company, user=[{"user": cls.cashier_user}])
		profile = frappe.get_doc(dict(doctype="POS Profile", name="Service Panel Till", disabled=0,
		                              branch="Dashboard service test", company=company, currency="USD"))
		profile.db_insert()

	def tearDown(self):
		frappe.set_user("Administrator")

	def test_get_service_line_rejects_user_without_manager_role(self):
		frappe.set_user(self.no_role_user)
		with self.assertRaises(frappe.PermissionError):
			get_service_line()

	def test_get_running_low_rejects_user_without_manager_role(self):
		frappe.set_user(self.no_role_user)
		with self.assertRaises(frappe.PermissionError):
			get_running_low()

	def test_get_service_line_allows_cashier_user(self):
		frappe.set_user(self.cashier_user)
		result = get_service_line()
		self.assertIsInstance(result, list)

	def test_get_running_low_allows_cashier_user(self):
		frappe.set_user(self.cashier_user)
		result = get_running_low()
		self.assertIsInstance(result, list)
