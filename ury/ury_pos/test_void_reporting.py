import importlib
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from ury.ury_pos import test_void_sent_and_cancel as fixture


class TestVoidReporting(unittest.TestCase):
    setUp = fixture.TestSentItemVoidAndCancelOrder.setUp

    def test_desk_cancellation_scope(self):
        path = next(Path(__file__).resolve().parents[1].glob("ury/report/cancelled_kot*/*.json"))
        sql = json.loads(path.read_text())["query"]
        for field in ("'Cancelled'", "'Partially cancelled'", "disposition"):
            self.assertIn(field, sql)
        self.assertNotIn("GROUP BY \n    owner.invoice", sql)

    def test_manager_totals(self):
        from ury.ury.report_api.void_reporting import summarize
        events = [dict(invoice="A", reason_code="R", requested_by="C", approved_by="M",
                       void_type=kind, voided_amount=value, in_sales_ledger=int(kind.startswith("Post")))
                  for kind, value in [("Item Void", 20), ("Cancelled Check", 30),
                                      ("Cancelled Check", 10), ("Post-Close Reversal", 90)]]
        for gross, pct in [(3000, 100 * 20 / 3000), (0, 0)]:
            summary = summarize(events, gross)
            self.assertEqual((summary["count"], summary["total_void_value"], summary["void_pct_gross"]), (2, 60, pct))
            self.assertEqual(summary["post_close_reversal_count"], 1)
            for group in ("by_reason", "by_employee", "by_approver"):
                self.assertEqual(summary[group][0]["value"], 60)

    def test_staff_denied(self):
        from ury.ury.report_api.void_reporting import report
        for role in ("URY Cashier", "URY Captain"):
            with patch.object(self.h.frappe, "get_roles", return_value=[role]):
                for tab in ("voided_items", "cancelled_checks"):
                    with self.assertRaises(self.h.frappe.PermissionError):
                        report("2026-01-01", "2026-01-01", tab=tab)

    def test_review_items_are_advisory(self):
        from ury.ury.report_api.void_reporting import review_items
        items = review_items(dict(count=3, total_void_value=100, manager_pin_count=1), 2, "West", "2026-01-01")
        self.assertEqual([(i["key"], i["count"], i["blocking"]) for i in items],
                         [("void_review", 3, False), ("void_dispositions", 2, False)])
        self.assertTrue(all(i["href"] for i in items))

    def test_check_details_prefer_recorded_approver_and_business_date(self):
        from ury.ury.report_api.void_reporting import check_row
        doc = dict(name="A", custom_business_date="2026-01-01", posting_date="2026-01-02",
                   modified_by="editor", custom_return_approver="manager", grand_total=99)
        lines = [dict(void_type="Cancelled Check", qty_voided=2, voided_amount=40, approved_by="manager")]
        row = check_row(doc, lines)
        self.assertEqual((row["date"], row["cancelled_by"], row["item_count"], row["cancelled_value"]),
                         ("2026-01-01", "manager", 2, 40))

    def test_scoped_report_filters_before_pagination(self):
        from ury.ury.report_api import sales
        void_reporting = importlib.import_module("ury.ury.report_api.void_reporting")
        events = [dict(invoice="A", requested_by=user, approved_by="M", reason_code="R",
                       void_type="Item Void", voided_amount=value, item_name="Soup", qty_before=2, qty_after=1)
                  for user, value in [("Alice", 5), ("Bob", 10), ("Alice", 20)]]
        with patch.object(void_reporting.void_events, "audit_access", return_value=True), \
             patch.object(void_reporting, "validate_date_range"), \
             patch.object(void_reporting, "_read", return_value=(events, [], 500)) as read:
            result = sales.get_cancelled_invoices("2026-01-01", "2026-01-02", "West", page_size=1,
                        tab="voided_items", pos_profile="Bar", reason="R", requester="Alice", search="sOuP")
        read.assert_called_once_with("2026-01-01", "2026-01-02", "West", "Bar")
        self.assertEqual(len(result["rows"]), 1)
        self.assertEqual(result["pagination"]["total_pages"], 2)
        self.assertEqual(result["summary"]["total_void_value"], 25)
        self.assertFalse(result["rows"][0]["reconstructed"])

    def test_close_checklist_includes_nonblocking_reviews_with_no_events(self):
        from ury.ury.report_api import day_close
        void_reporting = importlib.import_module("ury.ury.report_api.void_reporting")
        void_events = importlib.import_module("ury.ury_pos.void_events")
        with patch.object(day_close, "require_manager"), \
             patch.object(void_events, "audit_access", return_value=True), \
             patch.object(self.h.frappe, "has_permission", return_value=True), \
             patch.object(self.h.frappe, "get_all", return_value=[]), \
             patch.object(self.h.frappe.db, "get_value", return_value="URY"), \
             patch.object(self.h.frappe.db, "count", create=True, return_value=0), \
             patch("ury.ury.report_api.void_scope.report_scope", return_value={"branch": ["in", ["West"]]}), \
             patch.object(self.h.frappe.db, "sql", return_value=[[2]]), \
             patch.object(void_reporting, "_read", return_value=([], [], 0)):
            result = day_close.get_close_day_checklist("West", "2026-01-01")
            with patch.object(void_reporting, "day_summary", side_effect=RuntimeError("unavailable")), \
                 patch.object(self.h.frappe,"log_error", create=True):
                degraded = day_close.get_close_day_checklist("West", "2026-01-01")
                advisory = next(i for i in degraded["items"] if i["key"] == "void_review")
                self.assertTrue(advisory["unavailable"])
                self.assertFalse(advisory["blocking"])
        items = {i["key"]: i for i in result["items"]}
        self.assertEqual(items["void_dispositions"]["count"], 2)
        self.assertEqual(items["void_review"]["count"], 0)
        self.assertFalse(items["void_review"]["blocking"] or items["void_dispositions"]["blocking"])

    def test_dashboard_shared_sales_cache_never_shares_audit_metrics(self):
        from datetime import datetime
        utils = importlib.import_module("frappe.utils")
        api = importlib.import_module("ury.ury_pos.api")
        for mod, key in [(utils, "datetime"), (utils, "today"), (api, "getBranch")]:
            self.enterContext(patch.object(mod, key, create=True))
        dashboard = importlib.import_module("ury.ury.api.ury_dashboard")
        events = importlib.import_module("ury.ury_pos.void_events")
        report = importlib.import_module("ury.ury.report_api.void_reporting")
        import sys
        from types import SimpleNamespace
        self.enterContext(patch.dict(sys.modules, {"frappe.permissions": SimpleNamespace(get_user_permissions=lambda user: {})}))
        # Prime both visibility tiers. Advisory data belongs only to eligible
        # viewers and must never be written back into either cached payload.
        self.enterContext(patch.object(self.h.frappe.db, "get_all", create=True,
                                     side_effect=lambda dt, **kw: {"Branch": [SimpleNamespace(name="West", company="A")],
                                         "POS Profile": [SimpleNamespace(name="West Till", branch="West", company="A")]}.get(dt, [])))
        self.enterContext(patch.object(dashboard, "_billing_outlet", return_value={"branch": "West", "pos_profile": "West Till"}))
        cached = {"ury_dashboard_shift_metrics:v3:mgr:'West':'A':None:(('West', 'A'),)": {"sales": 500},
                  "ury_dashboard_shift_metrics:v3:ops:'West':'A':'West Till':(('West', 'A'),)": {"covers": 8}}
        cache = self.enterContext(patch.object(dashboard.frappe, "cache", create=True))
        cache.return_value.get_value.side_effect = cached.get
        roles = self.enterContext(patch.object(dashboard.frappe, "get_roles", return_value=["URY Admin"]))
        self.enterContext(patch.object(dashboard, "getBranch", return_value="West"))
        with patch.object(events, "audit_access", return_value=True), \
             patch.object(report, "_read", return_value=([dict(invoice="A", void_type="Item Void", voided_amount=10)], [], 500)):
            manager = dashboard.get_shift_metrics("West")
            roles.return_value = ["URY Cashier"]
            cashier = dashboard.get_shift_metrics("West")
            roles.return_value = ["URY Admin"]
            with patch.object(report, "day_summary", side_effect=RuntimeError("unavailable")), \
                 patch.object(self.h.frappe, "log_error", create=True):
                self.assertTrue(dashboard.get_shift_metrics("West")["voids_today"]["unavailable"])
        self.assertEqual(manager["voids_today"]["void_pct_gross"], 2)
        self.assertEqual(cashier, {"covers": 8})
        self.assertNotIn("voids_today", cached["ury_dashboard_shift_metrics:v3:mgr:'West':'A':None:(('West', 'A'),)"])


class TestVoidReportingReview(unittest.TestCase):
    def setUp(self):
        import sys
        from types import SimpleNamespace
        from unittest.mock import MagicMock
        fixture.TestSentItemVoidAndCancelOrder.setUp(self)
        self.service = importlib.import_module("ury.ury.report_api.void_reporting")
        self.framework = self.h.frappe
        self.enterContext(patch.object(self.service.void_events, "frappe", self.framework))
        self.role = self.enterContext(patch.object(self.framework, "get_roles", return_value=["Auditor"]))
        self.rules = MagicMock(return_value={})
        self.enterContext(patch.dict(sys.modules, {"frappe.permissions": SimpleNamespace(get_user_permissions=self.rules)}))
        self.list_docs = self.enterContext(patch.object(self.framework, "get_list", create=True, side_effect=AssertionError("raw DocPerm gate")))
        self.enterContext(patch.object(self.framework, "get_meta")).return_value.has_field.return_value = False
        self.enterContext(patch.object(self.framework.db, "get_default", create=True, return_value=None))
        self.enterContext(patch.object(self.service, "validate_date_range"))
        self.queries = []
        self.headers = []
        self.versions = []
        self.events = []
        self.evidence = {}
        self.all = self.enterContext(patch.object(self.framework, "get_all", side_effect=self.fetch))

    def fetch(self, dt, filters=None, **kw):
        self.queries.append((dt, filters))
        class Row(dict):
            __getattr__ = dict.get
        values = {"Branch": [dict(name="West", company="Co")], "Version": self.versions,
                  "POS Invoice": self.headers, **self.evidence}.get(dt, [])
        if dt == "POS Void Event":
            values = self.events
            if kw.get("pluck"):
                return [r[kw["pluck"]] for r in values]
        return [Row(r) for r in values]

    def read(self, branch="West", profile=None):
        return self.service._read("2026-01-01", "2026-01-01", branch, profile)

    def cutover_fixture(self, creation="2026-01-01 05:00:00"):
        cutoff = "2026-01-01 06:46:00"
        self.framework.db.get_default.return_value = cutoff
        self.headers = [dict(name="A", creation=creation, docstatus=0)]
        times = ["2026-01-01 06:00:00", "2026-01-01 06:30:00", cutoff, "2026-01-01 07:00:00"]
        for index, when in enumerate(times):
            before = 5 - index
            item = dict(name="row", item_code="Tea", reservation_line_key="tea", rate=5)
            data = {"removed": [["items", dict(item, qty=before)]],
                    "added": [["items", dict(item, qty=before - 1)]]}
            self.versions.insert(0, dict(docname="A", creation=when, owner="C", data=json.dumps(data)))
            if index in (1, 3):
                self.events.append(dict(invoice="A", event_time=when, void_type="Item Void",
                                        item_code="Tea", line_key="tea", qty_before=before,
                                        qty_after=before - 1, qty_voided=1, voided_amount=5))
        return times

    def test_spanning_check_keeps_only_unrecorded_pre_cutover_reductions(self):
        early, recorded, _, late = self.cutover_fixture()
        result = self.service.report("2026-01-01", "2026-01-01", branch="West", tab="voided_items")
        self.assertEqual([(r["event_time"], r["reconstructed"]) for r in result["rows"]],
                         [(late, False), (recorded, False), (early, True)])

    def test_check_created_at_cutover_reads_only_canonical_events(self):
        self.cutover_fixture(creation="2026-01-01 06:46:00")
        self.events = self.events[-1:]
        self.versions = self.versions[:2]
        rows, _, _ = self.read()
        self.assertEqual(rows, self.events)
        self.assertFalse(any(dt == "Version" for dt, _ in self.queries))

    def test_cutover_day_summary_counts_each_void_once(self):
        self.cutover_fixture()
        summary = self.service.day_summary("West", "2026-01-01")
        self.assertEqual((summary["count"], summary["total_void_value"]), (3, 15))

    def near_cutover(self):
        self.headers = [dict(name="A", creation="2026-01-01 05:00:00", docstatus=0)]
        self.framework.db.get_default.return_value = "2026-01-01 06:00:00"

    def removed(self, time, child, key=None):
        item = dict(name=child, reservation_line_key=key, item_code="Tea", qty=1, rate=5)
        return dict(docname="A", creation="2026-01-01 " + time, owner="C", data={"removed": [["items", item]]})

    def test_cancelled_check_header_value_plus_earlier_reduction(self):
        self.near_cutover()
        self.headers[0].update(docstatus=2, modified="2026-01-01 05:40:00", grand_total=110,
                               posting_date="2026-01-01")
        self.versions = [self.removed("05:30:00", "old")]
        self.evidence["POS Invoice Item"] = [dict(parent="A", name="sale", item_code="Cake", qty=1, rate=100)]
        summary = self.service.day_summary("West", "2026-01-01")
        self.assertEqual((summary["item_void_count"], summary["cancelled_check_count"],
                          summary["total_void_value"]), (1, 1, 115))

    def test_pre_cutover_ticket_survives_nearby_version_on_other_line(self):
        self.near_cutover()
        self.versions = [self.removed("06:00:01", "b", "line-B")]
        self.evidence["URY KOT"] = [dict(invoice="A", name="K", type="Partially cancelled",
                                         creation="2026-01-01 05:59:58")]
        self.evidence["URY KOT Items"] = [dict(parent="K", item="Tea", reservation_line_key="line-A",
                                               cancelled_qty=1)]
        rows, _, _ = self.read()
        self.assertEqual([(r["line_key"], r["kot"]) for r in rows], [("line-A", "K")])

    def test_conflicting_child_ids_do_not_match_across_cutover(self):
        self.near_cutover()
        self.versions = [self.removed("05:59:58", "child-A")]
        self.events = [dict(invoice="A", event_time="2026-01-01 06:00:01", void_type="Item Void",
                            item_code="Tea", invoice_item="child-B", qty_voided=1)]
        rows, _, _ = self.read()
        self.assertCountEqual([r["invoice_item"] for r in rows], ["child-A", "child-B"])

    def test_repeated_reduction_after_restore_matches_its_own_version(self):
        self.near_cutover()
        self.versions = [self.removed("06:00:01", "a", "line-A"),
                         dict(docname="A", creation="2026-01-01 05:59:59", owner="C",
                              data={"added": [["items", dict(name="a", item_code="Tea", qty=1)]]}),
                         self.removed("05:59:58", "a", "line-A")]
        self.events = [dict(invoice="A", event_time="2026-01-01 06:00:01", void_type="Item Void",
                            item_code="Tea", line_key="line-A", qty_voided=1)]
        rows, _, _ = self.read()
        self.assertCountEqual([r["event_time"] for r in rows], ["2026-01-01 05:59:58", "2026-01-01 06:00:01"])

    def test_site_time_and_offset_cutover_equality(self):
        self.near_cutover()
        self.framework.db.get_default.return_value = "2026-01-01 03:00:00+00:00"
        self.versions = [self.removed("06:00:00", "boundary"), self.removed("05:59:00", "recorded"),
                         self.removed("04:58:00+02:00", "earlier")]
        self.events = [dict(invoice="A", event_time="2026-01-01 03:59:00+01:00", void_type="Item Void",
                            item_code="Tea", invoice_item="recorded", qty_voided=1)]
        rows, _, _ = self.read()
        self.assertCountEqual([r["invoice_item"] for r in rows], ["recorded", "earlier"])
        self.assertFalse(self.service.void_events.before_cutover({"creation": "2026-01-01 06:00:00"},
                                                                self.framework.db.get_default.return_value))

    def test_unset_cutover_merges_mixed_and_canonical_only_checks(self):
        self.cutover_fixture()
        self.framework.db.get_default.return_value = None
        self.headers.append(dict(name="B", creation="2026-01-01", docstatus=0))
        self.events.append(dict(invoice="B", void_type="Item Void", item_code="Cake", voided_amount=8))
        rows, _, _ = self.read()
        self.assertCountEqual([(r["invoice"], r.get("source")) for r in rows],
                              [("A", "Legacy Reconstructed")] * 2 + [("A", None)] * 2 + [("B", None)])

    def ticket(self, name, time, count=1):
        self.evidence["URY KOT"] = [dict(invoice="A", name=name, type="Partially cancelled",
                                         creation="2026-01-01 " + time)]
        self.evidence["URY KOT Items"] = [dict(parent=name, item="Tea", cancelled_qty=1) for _ in range(count)]

    def test_later_approved_void_after_restore_preserves_earlier_removal(self):
        self.near_cutover()
        early = self.removed("05:59:58", "child", "tea")
        restored = dict(docname="A", owner="C", creation="2026-01-01 05:59:59",
                        data={"added": early["data"]["removed"]})
        self.versions = [restored, early]
        late = "2026-01-01 06:00:01"
        self.events = [dict(invoice="A", event_time=late, void_type="Item Void", item_code="Tea",
                            invoice_item="child", line_key="tea", qty_voided=1, authorisation_log="LOG")]
        self.evidence["POS Authorisation Log"] = [dict(reference_name="A", name="LOG", event_time=late,
            privilege="void_sent_item", claim_values={"item_code": "Tea"}, approver="M", requester="C")]
        rows, _, _ = self.read()
        self.assertCountEqual([(r["event_time"], r.get("authorisation_log")) for r in rows],
                              [(early["creation"], None), (late, "LOG")])

    def test_day_close_values_canonical_cancel_at_taxed_header_plus_prior_void(self):
        self.near_cutover()
        self.headers[0].update(docstatus=2, grand_total=110, posting_date="2026-01-01",
                               modified="2026-01-01 07:00:00")
        self.versions = [self.removed("05:30:00", "tea")]
        self.events = [dict(invoice="A", event_time="2026-01-01 07:00:00", void_type="Cancelled Check",
                            voided_amount=100, tax_amount=10, qty_voided=1)]
        summary = self.service.day_summary("West", "2026-01-01")
        self.assertEqual((summary["total_void_value"], summary["item_void_count"],
                          summary["cancelled_check_count"], summary["count"]), (115, 1, 1, 2))

    def test_unkeyed_ticket_preserves_unknown_value_and_separate_canonical_ticket(self):
        self.near_cutover()
        for when in ("06:00:01", "05:59:59"):
            with self.subTest(version_time=when):
                removal = self.removed(when, "child-B", "line-B")
                self.versions = [removal]
                self.ticket("K-A", "05:59:58")
                self.events = [dict(invoice="A", event_time=removal["creation"], void_type="Item Void",
                                    item_code="Tea", line_key="line-B", qty_voided=1, voided_amount=5, kot="K-B")]
                rows, _, _ = self.read()
                self.assertCountEqual([(r.get("line_key"), r["kot"], r.get("voided_amount")) for r in rows],
                                      [(None, "K-A", None), ("line-B", "K-B", 5)])

    def test_identical_unkeyed_ticket_items_overlap_two_version_children(self):
        self.near_cutover()
        removal = self.removed("05:30:00", "tea-1")
        removal["data"]["removed"].extend(self.removed("05:30:00", "tea-2")["data"]["removed"])
        self.versions = [removal]
        for ticket_count in (1, 2, 3):
            with self.subTest(ticket_count=ticket_count):
                self.ticket("K", "05:30:01", count=ticket_count)
                rows, _, _ = self.read()
                self.assertCountEqual([(r.get("invoice_item"), r.get("voided_amount")) for r in rows],
                                      [("tea-1", 5), ("tea-2", 5)] + [(None, None)] * max(ticket_count - 2, 0))

                if ticket_count == 1:
                    self.assertFalse(any(r.get("kot") for r in rows))

    def test_canonical_void_owns_approval_logged_before_cutover(self):
        self.near_cutover()
        early = self.removed("05:59:58", "child", "tea")
        restored = dict(docname="A", owner="C", creation="2026-01-01 05:59:59",
                        data={"added": early["data"]["removed"]})
        self.versions = [restored, early]
        late = "2026-01-01 06:00:01"
        self.events = [dict(invoice="A", event_time=late, void_type="Item Void", item_code="Tea",
                            invoice_item="child", line_key="tea", qty_voided=1, authorisation_log="LOG")]
        self.evidence["POS Authorisation Log"] = [
            dict(reference_name="A", name="LOG", event_time=restored["creation"], privilege="void_sent_item",
                 claim_values={"item_code": "Tea"}, approver="M", requester="C")
        ]
        rows, _, _ = self.read()
        self.assertCountEqual([(r["event_time"], r.get("authorisation_log")) for r in rows],
                              [(early["creation"], None), (late, "LOG")])

    def test_ticket_and_version_share_one_explicit_canonical_kot_across_cutover(self):
        self.near_cutover()
        removal = self.removed("06:00:01", "child-B", "line-B")
        self.versions = [removal]
        self.ticket("K-B", "05:59:58")
        self.events = [dict(invoice="A", event_time=removal["creation"], void_type="Item Void", item_code="Tea",
                            line_key="line-B", qty_voided=1, voided_amount=5, kot="K-B")]
        rows, _, _ = self.read()
        self.assertEqual(rows, self.events)

    def test_modifier_removals_under_distinct_parents_do_not_pair(self):
        self.near_cutover()
        removal = self.removed("05:59:57", "modifier-B")
        removal["data"]["removed"][0][1]["custom_parent_line_key"] = "parent-B"
        self.versions = [removal]
        self.ticket("K-A", "05:59:58")
        self.evidence["URY KOT Items"][0]["parent_line_key"] = "parent-A"
        rows, _, _ = self.read()
        self.assertCountEqual([(r["parent_line_key"], r.get("kot"), r.get("invoice_item")) for r in rows],
                              [("parent-A", "K-A", None), ("parent-B", None, "modifier-B")])

    def test_single_line_approval_matches_only_its_claimed_removal(self):
        self.near_cutover()
        self.versions = [self.removed("05:59:58", "B", "b"), self.removed("05:59:56", "A", "a")]
        log = dict(reference_name="A", name="APPROVE-B", event_time="2026-01-01 05:59:58",
                   privilege="void_sent_item", approver="M", requester="C")
        self.evidence["POS Authorisation Log"] = [log]
        for claim, approved in [
            (dict(pos_invoice_item="B", line_key="b"), ["B"]),
            (dict(pos_invoice_item="B"), ["B"]),
            (dict(line_key="b"), ["B"]),
            (dict(pos_invoice_item="A", line_key="b"), []),
            ({}, []),
        ]:
            with self.subTest(claim=claim):
                log["claim_values"] = dict(item_code="Tea", **claim)
                rows, _, _ = self.read()
                self.assertCountEqual([r["invoice_item"] for r in rows], ["A", "B"])
                self.assertCountEqual([(r["invoice_item"], r.get("approved_by")) for r in rows
                                       if r.get("authorisation_log") == "APPROVE-B"], [(i, "M") for i in approved])

    def test_explicit_kot_canonical_quantities_cover_unkeyed_children(self):
        self.near_cutover()
        self.events = [dict(invoice="A", invoice_item=child, kot="K", event_time="2026-01-01 06:00:01",
                            item_code="Tea", void_type="Item Void", qty_voided=1, voided_amount=5)
                       for child in ("B", "C")]
        for quantities in ([1, 1], [1, 1, 1], [3]):
            with self.subTest(quantities=quantities):
                self.ticket("K", "05:59:58", count=len(quantities))
                for item, qty in zip(self.evidence["URY KOT Items"], quantities, strict=True):
                    item["cancelled_qty"] = qty
                rows, _, _ = self.read()
                expected = [("B", 1, 5), ("C", 1, 5)]
                if sum(quantities) > 2:
                    expected.append((None, 1, None))
                self.assertCountEqual([(r.get("invoice_item"), r["qty_voided"], r["voided_amount"]) for r in rows],
                                      expected)

    def test_modifier_parent_coverage_is_independent_of_kot_child_order(self):
        self.near_cutover()
        self.versions = [self.removed("06:00:01", "B")]
        self.events = [dict(invoice="A", invoice_item="B", parent_line_key="parent-B", kot="K",
                            event_time="2026-01-01 06:00:01", item_code="Tea", void_type="Item Void",
                            qty_voided=1, voided_amount=5)]
        for other in ("parent-A", None):
            for parents in ([other, "parent-B"], ["parent-B", other]):
                with self.subTest(parents=parents):
                    self.ticket("K", "05:59:58", count=2)
                    for item, parent in zip(self.evidence["URY KOT Items"], parents, strict=True):
                        item["parent_line_key"] = parent
                    rows, _, _ = self.read()
                    self.assertCountEqual([(r.get("invoice_item"), r.get("parent_line_key"), r["voided_amount"])
                                           for r in rows], [("B", "parent-B", 5), (None, other, None)])

    def approval_for_z(self):
        self.near_cutover()
        removal = self.removed("05:59:58", "Z", "z")
        self.versions = [removal]
        log = dict(reference_name="A", name="LOG-Z", event_time=removal["creation"],
                   privilege="void_sent_item", approver="M", requester="C")
        self.evidence["POS Authorisation Log"] = [log]
        return log

    def test_approval_rejects_contradictory_reduction_quantities(self):
        log = self.approval_for_z()
        for quantities, approved in [
            (dict(before_qty=4, after_qty=0, delta=4), False),
            (dict(old_qty=4), False), (dict(new_qty=1), False),
            (dict(qty_before=4), False), (dict(qty_after=1), False),
            (dict(from_qty=4), False), (dict(to_qty=1), False),
            (dict(qty=2), False), (dict(void_qty=2), False), (dict(delta=-2), False),
            (dict(previous_qty=1, new_qty=0, delta=-1), True),
            (dict(qty=1.0000005), True), (dict(qty=1.000002), False),
        ]:
            with self.subTest(quantities=quantities):
                log["claim_values"] = dict(pos_invoice_item="Z", **quantities)
                rows, _, _ = self.read()
                row, = rows
                self.assertEqual((row.get("authorisation_log"), row.get("approved_by")),
                                 ("LOG-Z", "M") if approved else (None, None))

    def test_items_claim_checks_child_line_and_reduction(self):
        log = self.approval_for_z()
        self.versions.append(self.removed("05:59:56", "Y", "y"))
        entry = dict(item_row_name="Z", line_key="z", item_code="Tea", from_qty=1, to_qty=0, delta=-1)
        for changes, approved in [({}, True), (dict(from_qty=4), False), (dict(delta=-4), False),
                                  (dict(item_row_name="Y"), False)]:
            with self.subTest(changes=changes):
                log["claim_values"] = {"items": [dict(entry, **changes)]}
                rows, _, _ = self.read()
                self.assertCountEqual([row["invoice_item"] for row in rows], ["Y", "Z"])
                self.assertEqual([(r["invoice_item"], r.get("approved_by")) for r in rows
                                  if r.get("authorisation_log") == "LOG-Z"], [("Z", "M")] if approved else [])

    def test_explicit_kot_can_reroute_coverage_to_constrained_parent(self):
        self.near_cutover()
        for qty in (1, 0.375):
            for ticket_parents in ((None, "P"), ("P", None)):
                for event_parents in ((None, "Q"), ("Q", None)):
                    with self.subTest(qty=qty, tickets=ticket_parents, events=event_parents):
                        self.ticket("K", "05:59:58", count=2)
                        for item, parent in zip(self.evidence["URY KOT Items"], ticket_parents, strict=True):
                            item.update(parent_line_key=parent, cancelled_qty=qty)
                        self.events = [dict(invoice="A", kot="K", event_time="2026-01-01 06:00:01",
                                            item_code="Tea", void_type="Item Void", parent_line_key=parent,
                                            qty_voided=qty, voided_amount=5 * qty) for parent in event_parents]
                        rows, _, _ = self.read()
                        self.assertEqual(rows, self.events)

    def test_canonical_void_covers_equal_quantity_kot_child_before_splitting(self):
        self.near_cutover()
        removal = self.removed("05:59:57", "tea-A")
        removal["data"]["removed"].extend(self.removed("05:59:57", "tea-B")["data"]["removed"])
        self.versions = [removal]
        self.events = [dict(invoice="A", event_time="2026-01-01 06:00:01", void_type="Item Void",
                            item_code="Tea", kot="K", qty_voided=2, voided_amount=10)]
        for quantities in ((1, 1, 2), (2, 1, 1), (1, 2, 1)):
            with self.subTest(quantities=quantities):
                self.ticket("K", "05:59:58", count=3)
                for item, qty in zip(self.evidence["URY KOT Items"], quantities, strict=True):
                    item["cancelled_qty"] = qty
                rows, _, _ = self.read()
                self.assertEqual((len(rows), sum(row["qty_voided"] for row in rows)), (3, 4))
                self.assertCountEqual([(r.get("invoice_item"), r["qty_voided"], r.get("source")) for r in rows],
                                      [(None, 2, None), ("tea-A", 1, "Legacy Reconstructed"),
                                       ("tea-B", 1, "Legacy Reconstructed")])

    def test_role_scoped_reader(self):
        for role in ["Accounts Manager", "Accounts User", "Auditor", "System Manager", "Manager", "URY Admin", "URY Manager"]:
            with self.subTest(role=role):
                self.role.return_value = [role]
                self.assertEqual(self.read(), ([], [], 0))
        for role in ["URY Cashier", "URY Captain"]:
            self.role.return_value = [role]
            with self.assertRaises(self.framework.PermissionError):
                self.read()

    def test_permission_intersection(self):
        self.rules.return_value = {key: [dict(doc=value)] for key,value in
                                   [("Branch","West"), ("Company","Co"), ("POS Profile","Bar")]}
        for branch, profile in [("East","Bar"), ("West","Till B")]:
            with self.assertRaises(self.framework.PermissionError):
                self.read(branch, profile)
        self.read()
        for dt, filters in self.queries:
            if dt in ("POS Invoice", "POS Void Event"):
                for key, value in [("branch","West"), ("company","Co"), ("pos_profile","Bar")]:
                    self.assertIn(value, str(filters[key]))

    def test_legacy_batch_reads_only_signalled_checks(self):
        self.list_docs.side_effect = self.fetch
        self.enterContext(patch.object(self.framework,"has_permission",return_value=True))
        self.headers = [dict(name=str(i), creation="2025-01-01", docstatus=0) for i in range(401)]
        self.versions = [dict(docname="3", creation="2025-01-01", owner="C", data=json.dumps({
            "removed":[["items",{"name":"old","item_code":"Tea","qty":2,"rate":5}]]}))]
        self.enterContext(patch.object(self.framework, "get_doc", side_effect=AssertionError("per-document query")))
        rows, _, _ = self.read()
        self.assertEqual([(r["invoice"], r["voided_amount"]) for r in rows], [("3", 10)])
        for table in ("Version","POS Authorisation Log","URY KOT"):
            self.assertEqual(sum(dt == table for dt,_ in self.queries), 1)
        self.assertLessEqual(len(self.queries), 12)

    def test_check_tab_formats_times_and_skips_reconstruction(self):
        self.list_docs.side_effect = self.fetch
        self.enterContext(patch.object(self.framework,"has_permission",return_value=True))
        from datetime import timedelta
        self.headers = [dict(name=str(h), posting_date="2026-01-01", posting_time=timedelta(hours=h,minutes=5),
                             creation="2025-01-01", docstatus=2, grand_total=100) for h in (9,12)]
        result = self.service.report("2026-01-01","2026-01-01",branch="West",page="oops",page_size="bad")
        self.assertEqual([r["time"] for r in result["invoices"]], ["12:05 PM","09:05 AM"])
        self.assertEqual(result["pagination"]["page"], 1)
        self.assertFalse(any(dt in ("Version","POS Authorisation Log","URY KOT") for dt,_ in self.queries))

    def test_desk_install_and_quantity(self):
        from datetime import datetime
        root = Path(__file__).resolve().parents[1]
        doc = json.loads(next(root.glob("ury/report/cancelled_kot*/*.json")).read_text())
        self.assertGreater(datetime.fromisoformat(doc["modified"]), datetime(2026,11,25,23,45))
        self.assertIn("cancelled_qty", doc["query"])
        slug = doc["ref_doctype"].lower().replace(" ", "_")
        meta = json.loads((root / "ury" / "doctype" / slug / (slug+".json")).read_text())
        self.assertTrue({r["role"] for r in doc["roles"]} <= {p["role"] for p in meta["permissions"] if p.get("report")})

    def test_desk_and_pending_bind_profile(self):
        from ury.ury.api import kitchen_ticket_history as kitchen
        self.rules.return_value = {"POS Profile": [dict(doc="Bar")], "Branch":[dict(doc="West")]}
        sql = self.enterContext(patch.object(self.framework.db,"sql",return_value=[[2]]))
        self.assertEqual(kitchen.pending_cancellation_items(self.framework, "West","2026-01-01"),2)
        self.assertIn("Bar", str(sql.call_args.args[1]))
        doc = self.enterContext(patch.object(self.framework,"get_doc")).return_value
        doc.query = "SELECT * FROM b WHERE {cancellation_scope}"
        self.enterContext(patch.object(kitchen,"ticket_owner_query",side_effect=lambda f,q,p:(q,p)))
        kitchen.run_ticket_report("Cancelled KOT's", {"branch":"West"})
        self.assertIn("Bar",str(doc.execute_query_report.call_args))
        with self.assertRaises(self.framework.PermissionError):
            kitchen.run_ticket_report("Cancelled KOT's", {"branch":"East"})

    def test_percentage_and_breakdowns_match_pos(self):
        class Row(dict):
            __getattr__ = dict.get
        rows = [Row(void_type=k, invoice="A", requested_by="C", voided_amount=v, in_sales_ledger=l)
                for k,v,l in [("Error Correct",7,0),("Item Void",10,0),("Cancelled Check",20,0),("Post-Close Reversal",9,1)]]
        self.all.side_effect = None
        self.all.return_value = rows[:3]
        pos = self.service.void_events._aggregate({},[Row(docstatus=1,grand_total=100)],True)
        summary = self.service.summarize(rows,100)
        self.assertEqual(summary["void_pct_gross"],pos["percent_of_gross"])
        self.assertEqual(summary["by_employee"],[dict(name="C",count=2,value=30)])

    def test_shift_breakdowns_skip_error_corrects_and_label_missing_names(self):
        self.all.side_effect = None
        self.all.return_value = [
            fixture.Doc(void_type="Item Void", voided_amount=10, approval_mode=None, reason_code="", requested_by=None, approved_by=""),
            fixture.Doc(void_type="Error Correct", voided_amount=50, reason_code="Typo", requested_by="C", approved_by="M"),
        ]
        result = self.service.void_events._aggregate({}, [], audit=True)
        for group in ("top_reasons", "by_employee", "by_approver"):
            with self.subTest(group=group):
                self.assertEqual(result[group], [dict(name="Unspecified", count=1, value=10)])
