import { it, expect, vi } from 'vitest';
import { call } from '@ury/core';
import { getPOSInvoices, getPOSInvoiceItems } from './invoice-api';

it('reads one split group for two queue members', async () => {
  const rows = ['A','B'].map((name,i) => ({name, custom_split_group:'group', split_index:i+1, split_total:2}));
  const get = vi.spyOn(call,'get').mockImplementation(async (method,args) => {
    if (method.endsWith('get_split_group')) return {message:{invoices:rows}};
    return {message:args?.doctype === 'POS Invoice' ? rows.map(({name,custom_split_group}) => name === 'B' ? {name,custom_split_from:'A'} : {name,custom_split_group}) : []};
  });
  const result = await getPOSInvoices({status:'Outstanding',branch:'Main'});
  expect(get.mock.calls.filter(([method]) => method.endsWith('get_split_group'))).toHaveLength(1);
  expect(result.invoices[1]).toMatchObject({split_index:2, split_total:2});
});

it('carries sales units into both queue previews and fractional order details', async () => {
  const item = {name:'fruit', parent:'A', qty:0.6, uom:'Kg'};
  const get = vi.spyOn(call,'get').mockImplementation(async (method,args) => {
    if (method.endsWith('getPosInvoiceItems')) return {message:[[{name:'fruit',qty:0.6}],[]]};
    if (args?.doctype === 'POS Invoice Item') return {message:[item]};
    if (args?.doctype === 'POS Invoice') return {message:[{name:'A'}]};
    return {message:[]};
  });
  await getPOSInvoices({status:'Outstanding',branch:'Main'});
  expect(get).toHaveBeenCalledWith('frappe.client.get_list', expect.objectContaining({
    doctype:'POS Invoice Item', fields:expect.arrayContaining(['uom']),
  }));
  expect((await getPOSInvoiceItems('A')).items[0]).toMatchObject({name:'fruit',uom:'Kg'});
});
