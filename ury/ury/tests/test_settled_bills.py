"""Closed checks are searchable with read permission and no POS opening."""
import unittest
from unittest.mock import patch

import frappe
from ury.ury_pos import api


class SettledBills(unittest.TestCase):
    def setUp(self):
        self.f = self.enterContext(patch.object(api, 'frappe'))
        self.f.get_roles.return_value = ['URY Cashier']
        self.f.PermissionError = PermissionError
        self.f.throw.side_effect = lambda message, exc=ValueError: (_ for _ in ()).throw(exc(message))
        self.enterContext(patch.object(api, 'getBranch', return_value='West'))
        self.f.has_permission.side_effect = lambda dt, perm, **kw: perm == 'read'
        self.f.get_list.return_value = [frappe._dict(name='INV-1')]
        self.doc = frappe._dict(name='INV-1', branch='West', docstatus=1, status='Unpaid',
                                pos_profile='Bar', restaurant_table='1', outstanding_amount=25,
                                items=[dict(item_name='Soup', qty=1, amount=25)], taxes=[],
                                payments=[dict(mode_of_payment='Card', amount=0)])
        self.f.get_doc.return_value = self.doc
        self.enterContext(patch('ury.ury.doctype.ury_order.ury_order._enforce_order_access'))

    def endpoint(self, name):
        fn = getattr(api, name, None)
        self.assertTrue(callable(fn), f'Missing closed-bill API: {name}')
        return fn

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
        self.f.get_list.return_value = [frappe._dict(name=n) for n in docs]
        self.f.get_doc.side_effect = lambda dt, name, **kw: docs[name]
        inquire = self.endpoint('list_settled_bills')
        for category, names in dict(all='PCUFR', paid='PC', unpaid='U', room_charge='PC',
                                    complimentary='F', returns='R').items():
            with self.subTest(category=category):
                page = inquire(status_filter=category, page_length=1)
                self.assertEqual(page['total_count'], len(names))
                self.assertEqual([row['name'] for row in page['rows']], [names[0]])
                expected = dict(total_checks=5, gross_sales=90, net_sales=75, total_tax=15,
                                unpaid_count=1, unpaid_total=15, room_charge_count=2,
                                complimentary_count=1, returns_count=1, paid_count=2)
                self.assertEqual({k: page['summary'][k] for k in expected}, expected)
        self.assertEqual(inquire(status_filter='paid', start=1, page_length=1)['rows'][0]['name'], 'C')
