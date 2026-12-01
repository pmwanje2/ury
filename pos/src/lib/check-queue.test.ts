import {afterEach, expect, it, vi} from 'vitest';
import { call } from '@ury/core';
import {getPOSInvoices} from './invoice-api';

afterEach(() => vi.restoreAllMocks());
it('applies Mine, printed status, search and sort before taking the second page', async () => {
  const request = vi.spyOn(call,'get').mockResolvedValue({message:[]});
  await getPOSInvoices({status:'Draft', branch:'East', limit:10, limit_start:10,
    queue:{sort:'amount', waiter:'sam', query:'T-02'}});
  expect(request).toHaveBeenCalledWith('frappe.client.get_list', expect.objectContaining({
    doctype:'POS Invoice', filters:{branch:'East', docstatus:0, status:'Draft', invoice_printed:1, waiter:'sam'},
    or_filters:expect.arrayContaining([['restaurant_table','like','%T-02%']]),
    order_by:'grand_total desc, name asc', limit_start:10, limit_page_length:11,
  }));
});

it('honors the profile limit and business date for recently closed checks', async () => {
  const request = vi.spyOn(call,'get').mockResolvedValue({message:{data:[
    {name:'yesterday',posting_date:'2026-11-30'},
    {name:'today',posting_date:'2026-12-01'},
  ],next:false}});
  const page = await getPOSInvoices({status:'Recently Paid', limit:10, paid_limit:3, queue:{sort:'opened',businessDate:'2026-12-01'}});
  expect(request).toHaveBeenCalledWith('ury.ury_pos.api.getPosInvoice', expect.objectContaining({limit:3}));
  expect(page.invoices.map(row=>row.name)).toEqual(['today']);
});
