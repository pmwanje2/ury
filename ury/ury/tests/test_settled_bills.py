"""Closed checks are searchable with read permission and no POS opening."""
import unittest
from unittest.mock import Mock, patch

import frappe
from ury.ury_pos import api


class SettledBills(unittest.TestCase):
    def setUp(self):
        self.f = self.enterContext(patch.object(api, 'frappe'))
        self.enterContext(patch('ury.ury_pos.void_events.frappe', self.f))
        self.f.db.get_default.return_value = None
        self.f.get_roles.return_value = ['URY Cashier']
        self.f.session.user = 'cashier@example.test'
        self.f.ValidationError = frappe.ValidationError
        self.f.get_meta.return_value.get_field.return_value.options = 'Sales Invoice Payment'
        self.f.get_all.return_value = []
        self.f.PermissionError = PermissionError
        self.f.throw.side_effect = lambda message, exc=ValueError: (_ for _ in ()).throw(exc(message))
        self.enterContext(patch.object(api, 'getBranch', return_value='West'))
        self.f.has_permission.side_effect = lambda dt, perm, **kw: perm == 'read'
        self.f.get_list.return_value = [frappe._dict(name='INV-1')]
        self.doc = frappe._dict(name='INV-1', branch='West', docstatus=1, status='Unpaid',
                                pos_profile='Bar', restaurant_table='1', cashier=self.f.session.user, outstanding_amount=25,
                                items=[dict(item_name='Soup', qty=1, amount=25)], taxes=[],
                                payments=[dict(mode_of_payment='Card', amount=0)])
        self.f.get_doc.return_value = self.doc
        self.enterContext(patch('ury.ury.doctype.ury_order.ury_order._enforce_order_access'))

    def endpoint(self, name):
        fn = getattr(api, name, None)
        self.assertTrue(callable(fn), f'Missing closed-bill API: {name}')
        return fn

    def test_spanning_check_detail_and_settled_search(self):
        from ury.ury_pos.void_events import get_check_void_lines

        self.doc.creation = "2026-01-01 05:00:00"
        self.f.db.get_default.return_value = "2026-01-01 06:00:00"
        version = frappe._dict(docname=self.doc.name, owner="C", creation="2026-01-01 05:30:00",
                               data={"removed": [["items", dict(name="row", item_code="Tea", qty=1, rate=5)]]})
        event = frappe._dict(invoice=self.doc.name, void_type="Item Void", item_code="Soup",
                             event_time="2026-01-01 07:00:00", voided_amount=10)
        self.f.get_all.side_effect = lambda dt, **kw: {"Version": [version], "POS Void Event": [event]}.get(dt, [])
        for endpoint, lines in (
            ("check lines", get_check_void_lines(self.doc.name)),
            ("closed check", api.get_closed_check(self.doc.name)["voided_items"]),
            ("settled search", api.search_settled_bills()[0]["voided_items"]),
        ):
            with self.subTest(endpoint=endpoint):
                self.assertCountEqual([row["item_code"] for row in lines], ["Tea", "Soup"])

    def test_previous_shift_and_on_account(self):
        rows = self.endpoint('search_settled_bills')(branch='West', date_from='2026-11-01',
            date_to='2026-11-07', bill_no='INV', table='1', pos_profile='Bar')
        filters = self.f.get_list.call_args.kwargs['filters']
        self.assertEqual(filters['docstatus'], 1)
        self.assertEqual(
            set(filters['status'][1]),
            {'Paid', 'Consolidated', 'Return', 'Partly Paid', 'Unpaid', 'Overdue', 'Credit Note Issued'},
        )
        self.assertEqual(filters['posting_date'][0], 'between')
        for key, value in [('branch','West'), ('restaurant_table','1'), ('pos_profile','Bar')]:
            self.assertEqual(filters[key], value)
        self.assertIn('INV', filters['name'][1])
        self.assertEqual(rows[0]['outstanding_amount'], 25)
        self.assertEqual(rows[0]['payments'][0]['mode_of_payment'], 'Card')
        self.assertEqual(rows[0]['items'][0]['item_name'], 'Soup')
        self.f.db.exists.assert_not_called()

    def test_hospitality_fields_and_optional_line_data(self):
        values = dict(order_type='Dine In', custom_business_date='2026-10-01', custom_charged_tip=5,
                      custom_is_complimentary=1, custom_comp_type='Guest', custom_comp_reason='Service',
                      custom_comp_approver='Manager')
        self.doc.update(values)
        self.doc['items'][0]['discount_percentage'] = 100
        row, = api.search_settled_bills()
        self.assertEqual({key: row[key] for key in values}, values)
        self.assertEqual(row['items'][0]['discount_percentage'], 100)
        self.assertIsNone(row['items'][0]['custom_is_complimentary'])

    def test_read_branch_role_and_state_denials(self):
        search = self.endpoint('search_settled_bills')
        copy = self.endpoint('print_bill_copy')
        for change, value in [('branch','East'), ('role','URY Captain'), ('read',False)]:
            with self.subTest(change=change):
                self.doc.branch = value if change == 'branch' else 'West'
                self.f.get_roles.return_value = [value if change == 'role' else 'URY Cashier']
                self.f.has_permission.side_effect = lambda *a, **kw: change != 'read'
                with self.assertRaises(PermissionError): search(branch=self.doc.branch)
                with self.assertRaises(PermissionError): copy('INV-1', idempotency_key='one')
        self.f.has_permission.side_effect = None
        self.f.has_permission.return_value = True
        for self.doc.docstatus, self.doc.status in [(0,'Draft'), (2,'Cancelled')]:
            with self.assertRaises((ValueError, PermissionError)): copy('INV-1', idempotency_key='one')

    def test_cashier_search_settled_bills_allows_same_till_return_and_skips_inaccessible_rows(self):
        """Finding 6c: a cashier searching settled bills on their own till never gets 403 when another cashier's return exists."""
        self.f.session = frappe._dict(user='cashier1@example.test')
        own_bill = frappe._dict(
            name='INV-OWN', branch='West', docstatus=1, status='Credit Note Issued',
            pos_profile='Till-UGX', restaurant_table='1', cashier='cashier1@example.test',
            waiter='cashier1@example.test', owner='cashier1@example.test', outstanding_amount=0,
            items=[dict(item_name='Burger', qty=1, amount=10000)], taxes=[],
            payments=[dict(mode_of_payment='Cash', amount=10000)],
        )
        other_cashier_return = frappe._dict(
            name='INV-RET-OTHER', branch='West', docstatus=1, status='Return', is_return=1,
            return_against='INV-OWN', pos_profile='Till-UGX', restaurant_table=None,
            cashier='cashier2@example.test', waiter='cashier2@example.test', owner='cashier2@example.test',
            outstanding_amount=0, items=[dict(item_name='Burger', qty=-1, amount=-10000)], taxes=[],
            payments=[dict(mode_of_payment='Cash', amount=-10000)],
        )
        other_till_bill = frappe._dict(
            name='INV-OTHER-TILL', branch='West', docstatus=1, status='Paid',
            pos_profile='Till-KWD', restaurant_table='9', cashier='cashier2@example.test',
            waiter='cashier2@example.test', owner='cashier2@example.test', outstanding_amount=0,
            items=[dict(item_name='Steak', qty=1, amount=25)], taxes=[],
            payments=[dict(mode_of_payment='Cash', amount=25)],
        )
        docs = {d.name: d for d in (own_bill, other_cashier_return, other_till_bill)}
        self.f.get_list.return_value = [frappe._dict(name=n) for n in docs]
        self.f.get_doc.side_effect = lambda dt, name, **kw: docs[name]
        self.f.db.exists.side_effect = lambda dt, filt=None: (
            'PPU-1'
            if dt == 'POS Profile User'
            and isinstance(filt, dict)
            and filt.get('parent') == 'Till-UGX'
            and filt.get('user') == 'cashier1@example.test'
            else None
        )

        def _strict_enforce(doc, require_modify=False):
            if doc.waiter != 'cashier1@example.test':
                raise PermissionError('Not permitted to access this order')

        with patch('ury.ury.doctype.ury_order.ury_order._enforce_order_access', side_effect=_strict_enforce):
            rows = self.endpoint('search_settled_bills')(branch='West')

        returned_names = [r['name'] for r in rows]
        self.assertIn('INV-OWN', returned_names)
        self.assertIn('INV-RET-OTHER', returned_names)
        self.assertNotIn('INV-OTHER-TILL', returned_names)

    def test_business_date_includes_post_midnight_and_falls_back_on_minimal_schema(self):
        self.f.get_list.return_value = [self.doc]
        day = '2026-12-01'
        self.doc.update(posting_date='2026-12-02', posting_time='00:30', custom_business_date=day)
        for has_field, key in [(True, 'custom_business_date'), (False, 'posting_date')]:
            with self.subTest(key=key):
                self.f.get_meta.return_value.has_field.return_value = has_field
                target = self.doc[key]
                result = self.endpoint('list_settled_bills')(business_date=target)
                filters = self.f.get_list.call_args.kwargs['filters']
                self.assertEqual(str(filters[key]), target)
                self.assertNotIn('posting_date' if has_field else 'custom_business_date', filters)
                self.assertEqual(result['rows'][0]['posting_date'], '2026-12-02')
                self.assertEqual(result['summary']['total_checks'], 1)

    def test_summary_and_status_pages_only_include_authorized_checks(self):
        fixtures = {
            'P': dict(status='Paid', payments=[dict(mode_of_payment='Room Charge', amount=30)]),
            'C': dict(status='Consolidated', room_number='402'),
            'U': dict(status='Consolidated', outstanding_amount=15),
            'F': dict(status='Paid', custom_is_complimentary=1),
            'R': dict(status='Consolidated', is_return=1, rounded_total=-30, net_total=-25,
                      total_taxes_and_charges=-5),
            'DENIED': dict(branch='East'),
        }
        docs = {}
        for name, changes in fixtures.items():
            doc = frappe._dict(self.doc)
            doc.update(name=name, currency='UGX', grand_total=29, rounded_total=30, net_total=25,
                       total_taxes_and_charges=5, outstanding_amount=0)
            doc.update(changes)
            docs[name] = doc
        self.f.get_list.return_value = list(docs.values())
        self.f.get_all.side_effect = lambda dt, **kw: ['P'] if dt == 'Sales Invoice Payment' else []
        self.f.get_doc.side_effect = lambda dt, name, **kw: docs[name]
        inquire = self.endpoint('list_settled_bills')
        for category, names in dict(all='PCUFR', paid='PC', unpaid='U', room_charge='PC',
                                    complimentary='F', returns='R').items():
            with self.subTest(category=category):
                page = inquire(business_date='2026-12-01', status_filter=category, page_length=1)
                self.assertEqual(page['total_count'], len(names))
                self.assertEqual([row['name'] for row in page['rows']], [names[0]])
                expected = dict(total_checks=5, gross_sales=90, net_sales=75, total_tax=15,
                                unpaid_count=1, unpaid_total=15, room_charge_count=2,
                                complimentary_count=1, returns_count=1, paid_count=2)
                self.assertEqual({k: page['summary'][k] for k in expected}, expected)
        self.assertEqual(inquire(business_date='2026-12-01', status_filter='paid', start=1, page_length=1)['rows'][0]['name'], 'C')

    def test_rejects_missing_open_ended_and_excessive_date_ranges_before_querying(self):
        for scope in ({}, {'bill_no': '  '}, {'date_from': '2026-01-01'}, {'date_to': '2026-01-01'},
                      {'date_from': '2026-01-01', 'date_to': '2026-02-15'},
                      {'date_from': '2026-02-01', 'date_to': '2026-01-01'}):
            with self.subTest(scope=scope), self.assertRaises(frappe.ValidationError):
                api.list_settled_bills(**scope)
        self.f.get_list.assert_not_called()

    def test_accepts_31_days_and_tightly_bounds_dateless_bill_lookup(self):
        self.f.get_list.return_value = [self.doc]
        self.assertEqual(api.list_settled_bills(date_from='2026-01-01', date_to='2026-02-01')['total_count'], 1)
        self.assertEqual(api.list_settled_bills(bill_no=' INV-1 ')['total_count'], 1)
        query = self.f.get_list.call_args.kwargs
        self.assertLessEqual(query.get('limit_page_length', query.get('page_length')), 201)
        self.assertIn('INV-1', str(query['filters']['name']))
        self.assertNotIn(' INV-1 ', str(query['filters']['name']))

    def test_single_light_summary_query_and_only_page_receipts_are_loaded(self):
        docs = [frappe._dict(self.doc, name=f'CHK-{i}', net_total=10) for i in range(60)]
        # Same branch, another till and waiter: get_list alone cannot enforce the URY room/till gate.
        docs[-1].update(cashier='other', owner='other', waiter='other', pos_profile='Private', net_total=9000)
        self.f.get_list.side_effect = lambda dt, fields, **kw: [
            frappe._dict({k: doc.get(k) for k in fields}) for doc in docs]
        self.f.get_doc.side_effect = lambda dt, name, **kw: docs[int(name.split('-')[-1])]
        self.f.db.exists.return_value = False

        def check_room(doc, require_modify=False):
            if doc.pos_profile == 'Private':
                raise PermissionError
        with patch('ury.ury.doctype.ury_order.ury_order._enforce_order_access', side_effect=check_room):
            page = api.list_settled_bills(business_date='2026-12-01', page_length=1)
        self.assertEqual(page['total_count'], 59)
        self.assertEqual(page['summary']['net_sales'], 590)
        self.assertEqual([row['name'] for row in page['rows']], ['CHK-0'])
        self.assertLessEqual(self.f.get_doc.call_count, 1)
        self.f.get_list.assert_called_once()
        fields = self.f.get_list.call_args.kwargs['fields']
        self.assertIn('net_total', fields)
        self.assertNotIn('items', fields)
        payment_queries = [c for c in self.f.get_all.call_args_list if c.args == ('Sales Invoice Payment',)]
        self.assertEqual(len(payment_queries), 1)
        self.assertEqual(payment_queries[0].kwargs['filters']['parenttype'], 'POS Invoice')

    def test_rejects_overflow_without_loading_docs_or_returning_partial_totals(self):
        def candidates(dt, **kw):
            limit = kw.get('limit_page_length', kw.get('page_length'))
            self.assertLessEqual(limit, 2001)
            start = kw.get('start', 0)
            return [self.doc] * max(0, min(limit, 2001 - start))
        self.f.get_list.side_effect = candidates
        with self.assertRaises(frappe.ValidationError):
            api.list_settled_bills(business_date='2026-12-01')
        self.f.get_doc.assert_not_called()

    def test_page_doc_permission_denial_never_returns_receipt(self):
        self.f.get_list.return_value = [self.doc]
        self.f.has_permission.side_effect = lambda dt, perm, **kw: 'doc' not in kw
        page = api.list_settled_bills(bill_no='INV-1')
        self.assertEqual(page['rows'], [])
        self.assertEqual(page['total_count'], 0)
        self.assertEqual(page['summary']['total_checks'], 0)

class VoidInquiry(unittest.TestCase):
    setUp = SettledBills.setUp

    def test_cancelled_and_legacy_void_slices(self):
        sale = frappe._dict(self.doc)
        sale.update(net_total=100, grand_total=110,total_taxes_and_charges=10,currency="UGX")
        cancel = frappe._dict(sale)
        cancel.update(name="CANCEL",docstatus=2,status="Cancelled",grand_total=900)
        docs = {d.name:d for d in (sale,cancel)}
        self.f.get_doc.side_effect = lambda dt,name,**kw: docs[name]
        self.f.get_list.side_effect = lambda dt,filters,**kw: [
            d for d in docs.values() if not isinstance(filters.get("docstatus"),int)
            or filters["docstatus"] == d.docstatus]
        self.f.db.sql.return_value = [frappe._dict(invoice=sale.name,void_count=1,void_value=None,error_correct_count=0)]
        for status, expected in [("cancelled",[cancel.name]),("with_voids",[sale.name]),("all",[sale.name])]:
            result = api.list_settled_bills(business_date="2026-01-02",status_filter=status)
            self.assertEqual([r["name"] for r in result["rows"]],expected)
            self.assertEqual(result["summary"]["total_checks"],1)
            self.assertEqual(result["summary"]["net_sales"],100)

class VoidRevision(unittest.TestCase):
    def setUp(self):
        SettledBills.setUp(self)
        self.enterContext(patch.object(api, "_", side_effect=lambda text: text))
        self.enterContext(patch("frappe.utils.now_datetime", return_value="2026-12-02 14:00:00"))

    def cancellation_cases(self):
        cutoff = "2026-12-01 05:00:00"
        self.f.db.get_default.return_value = cutoff
        rows = []
        for name, created, reason, total in [
            ("OLD-MERGE", "2026-11-30", "Added to check INV-1", 80),
            ("NEW-MERGE", "2026-12-02", "Added to check INV-1", 70),
            ("UNRECORDED", "2026-12-02", "", 60),
            ("LEGACY", "2026-11-30", "Guest left", 20),
            ("RECORDED", "2026-12-02", "Added to check T5", 30),
        ]:
            doc = frappe._dict(self.doc)
            doc.update(name=name, creation=created, cancel_reason=reason, grand_total=total,
                       docstatus=2, status="Cancelled", currency="UGX")
            rows.append(doc)
        self.f.get_doc.side_effect = lambda dt, name, **kw: next(r for r in rows if r.name == name)
        return rows

    def test_cancelled_inquiry_includes_unrecorded_discards_and_recorded_prefix_collisions(self):
        rows = self.cancellation_cases()
        self.f.get_list.return_value = rows
        self.f.db.sql.return_value = [frappe._dict(invoice="RECORDED", cancelled_check=1)]
        page = api.list_settled_bills(business_date="2026-12-02", status_filter="cancelled")
        self.assertEqual([r["name"] for r in page["rows"]], ["UNRECORDED", "LEGACY", "RECORDED"])
        self.assertEqual(page["summary"]["cancelled_count"], 3)
        self.assertEqual(page["summary"]["void_summary"]["by_currency"]["UGX"]["cancelled_check_value"], 110)

    def reports(self):
        from ury.ury_pos import void_events
        self.f.get_roles.return_value = ["URY Manager"]
        rows = self.cancellation_cases()
        sale = frappe._dict(self.doc)
        sale.update(name="SALE", grand_total=200, creation="2026-12-02", posting_date="2026-12-02", posting_time="13:00:00")
        shift = frappe._dict(name="SHIFT", pos_profile="Bar", company="C", docstatus=1,
                             user="manager", status="Open", period_start_date="2026-12-02 12:00:00", period_end_date="2026-12-02 14:00:00")
        self.f.get_doc.side_effect = None
        self.f.get_doc.return_value = frappe._dict(name="Bar", branch="West", company="C")
        self.f.get_meta.return_value.has_field.return_value = False
        self.f.db.get_value.side_effect = lambda dt, *args, **kw: shift if dt=="POS Opening Entry" else "C"
        self.f.get_list.side_effect = lambda dt, filters, **kw: (
            [rows[-1]] if "name" in filters else [*rows, sale])
        events = [frappe._dict(void_type="Item Void", voided_amount=20),
                  frappe._dict(invoice="RECORDED", void_type="Cancelled Check", voided_amount=30)]
        self.f.get_all.side_effect = lambda dt, **kw: (
            self.f.get_list.side_effect(dt, **kw) if dt == "POS Invoice"
            else ["RECORDED"] if kw.get("pluck") else events)
        return void_events

    def test_shift_counts_unrecorded_discards_and_excludes_merges(self):
        service = self.reports()
        self.assertEqual(service.shift_void_summary("SHIFT", "Bar")["cancelled_checks"],
                         {"count": 3, "value": 110})

    def test_shift_percent_of_gross_includes_settled_sales(self):
        self.assertEqual(self.reports().shift_void_summary("SHIFT", "Bar")["percent_of_gross"], 10)

    def test_shared_till_percentage_includes_joiners_sales_in_the_opening_window(self):
        service = self.reports()
        sales = [
            frappe._dict(docstatus=1, is_return=0, grand_total=amount, pos_profile=till,
                         cashier=user, posting_date="2026-12-02", posting_time=time)
            for amount, till, user, time in [(200, "Bar", "manager", "12:01:00"),
                (800, "Bar", "joiner", "13:45:00"), (900, "Other", "manager", "12:30:00"),
                (400, "Bar", "joiner", "14:30:00")]
        ]
        def read(dt, filters, **kw):
            if filters.get("docstatus") != 1:
                return []
            return [r for r in sales if r.pos_profile == filters.get("pos_profile")
                    and (not filters.get("cashier") or r.cashier == filters["cashier"])]
        self.f.get_list.side_effect = read
        self.f.get_all.side_effect = lambda dt, **kw: (
            read(dt, **kw) if dt == "POS Invoice" else
            [] if kw.get("pluck") else [frappe._dict(void_type="Item Void", voided_amount=100)])
        result = service.shift_void_summary("SHIFT", "Bar")
        self.assertEqual(result["item_voids"]["value"], 100)
        self.assertEqual(result["percent_of_gross"], 10)

    def test_day_counts_unrecorded_discards_and_excludes_merges(self):
        service = self.reports()
        with patch("ury.ury.report_api.utils.require_manager"):
            result = service.business_date_void_summary("West", "2026-12-02")
        self.assertEqual(result["cancelled_checks"], {"count": 3, "value": 110})

    def test_page_batches_ledger_rows_and_replays_historical_checks_together(self):
        docs = [frappe._dict(self.doc, name=n, creation=when) for n, when in
                [("OLD", "2026-11-01"), ("REC", "2026-11-01"), ("NEW", "2026-12-02")]]
        self.f.db.get_default.return_value = "2026-12-01"
        self.f.get_list.return_value = docs
        self.f.get_doc.side_effect = lambda dt, name, **kw: next(row for row in docs if row.name == name)
        canonical = frappe._dict(invoice="REC", void_type="Item Void", voided_amount=5)
        self.f.get_all.side_effect = lambda dt, **kw: [canonical] if dt == "POS Void Event" else []
        page = api.search_settled_bills()
        queries = [c for c in self.f.get_all.call_args_list if c.args == ("POS Void Event",)]
        self.assertEqual(len(queries), 1)
        self.assertEqual([r["void_count"] for r in page], [0,1,0])
        version_queries = [c for c in self.f.get_all.call_args_list if c.args == ("Version",)]
        self.assertEqual([q.kwargs["filters"]["docname"] for q in version_queries], [["in", ["OLD", "REC"]]])

    def test_single_historical_check_has_constant_ticket_reads(self):
        from ury.ury_pos.void_events import check_lines_by_invoice

        self.doc.creation = "2026-01-01 05:00:00"
        self.f.db.get_default.return_value = "2026-01-01 06:00:00"
        counts = []
        for count in (1, 20):
            tickets = [frappe._dict(invoice=self.doc.name, name=f"K-{i}", type="Partially cancelled",
                                    creation="2026-01-01 05:30:00") for i in range(count)]
            items = [frappe._dict(parent=t.name, item="Tea", cancelled_qty=1) for t in tickets]
            self.f.get_doc.reset_mock()
            self.f.get_all.reset_mock()
            self.f.get_doc.side_effect = lambda dt, name: {"kot_items": [i for i in items if i.parent == name]}
            self.f.get_all.side_effect = lambda dt, **kw: {"URY KOT": tickets, "URY KOT Items": items}.get(dt, [])
            rows = check_lines_by_invoice([self.doc])[self.doc.name]
            self.assertCountEqual([row["kot"] for row in rows], [t.name for t in tickets])
            counts.append((self.f.get_all.call_count, self.f.get_doc.call_count))
        self.assertEqual([docs for _, docs in counts], [0, 0])
        self.assertEqual(counts[0], counts[1])

    def test_audit_copy_server_role_gate(self):
        for role in ["URY Cashier", "URY Captain", "Accounts User"]:
            with self.subTest(role=role):
                self.f.get_roles.return_value = [role]
                self.assertFalse(api._closed_check_data(self.doc)["can_print_audit_copy"])
                with self.assertRaises(PermissionError):
                    api.get_void_audit_copy(self.doc.name)

    def test_audit_copy_logs_actor_and_prints_escaped_lineage(self):
        self.doc.update(docstatus=2, add_comment=Mock(), cancel_reason="Guest left")
        self.f.get_all.return_value = [frappe._dict(invoice=self.doc.name, void_type="Cancelled Check",
                   item_name="<em>Tea</em>", qty_voided=1, kot="KOT-17", waste_stock_entry="MAT-3")]
        for role in ["URY Manager", "Accounts Manager", "Auditor", "System Manager", "URY Admin"]:
            with self.subTest(role=role):
                self.f.get_roles.return_value = [role]
                html = api.get_void_audit_copy(self.doc.name)["html"]
                for value in ["AUDIT COPY — NOT A RECEIPT", "KOT-17", "MAT-3", "&lt;em&gt;Tea", "Soup", "@media print"]:
                    self.assertIn(value, html)
                self.assertIn(self.f.session.user, str(self.doc.add_comment.call_args))
                self.assertIn(self.doc.name, str(self.doc.add_comment.call_args))
        self.assertEqual(self.doc.add_comment.call_count, 5)
