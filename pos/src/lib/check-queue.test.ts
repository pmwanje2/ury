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
