import { it, expect, vi } from 'vitest';
import { call } from '@ury/core';
import { getPOSInvoices } from './invoice-api';

it('reads one split group for two queue members', async () => {
  const rows = ['A','B'].map((name,i) => ({name, custom_split_group:'group', split_index:i+1, split_total:2}));
  const get = vi.spyOn(call,'get').mockImplementation(async (method,args) => {
    if (method.endsWith('get_split_group')) return {message:{invoices:rows}};
    return {message:args?.doctype === 'POS Invoice' ? rows.map(({name,custom_split_group}) => ({name,custom_split_group})) : []};
  });
  const result = await getPOSInvoices({status:'Outstanding',branch:'Main'});
  expect(get.mock.calls.filter(([method]) => method.endsWith('get_split_group'))).toHaveLength(1);
  expect(result.invoices[1]).toMatchObject({split_index:2, split_total:2});
});
