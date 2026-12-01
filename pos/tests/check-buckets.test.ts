import { call } from '@ury/core';
import { expect, it, vi } from 'vitest';
import { getOpenCheckCounts, getOrdersTabForInvoice } from '../src/lib/invoice-api';
import { usePOSStore } from '../src/store/pos-store';

it('counts unprinted takeaway and table checks as Open, with only printed checks in Printed', async () => {
  const checks = [
    {restaurant_table:null, invoice_printed:0}, {restaurant_table:'T2', invoice_printed:0},
    {restaurant_table:null, invoice_printed:1},
  ];
  const get = vi.spyOn(call,'get').mockImplementation(async (method,args) => {
    expect(method).toBe('frappe.client.get_count');
    const filters = args?.filters;
    expect(filters).toMatchObject({branch:'East',docstatus:0,status:'Draft'});
    const count = checks.filter(check => (filters.invoice_printed === undefined || filters.invoice_printed === check.invoice_printed)
      && (!filters.restaurant_table || check.restaurant_table)).length;
    return {message:count};
  });
  try { expect(await getOpenCheckCounts('East')).toEqual({Outstanding:3,Unbilled:2,Draft:1}); }
  finally {get.mockRestore();}
});

it.each([null,'T2'])('routes open checks by print state with table %s', table => {
  const check = {status:'Draft',restaurant_table:table,invoice_printed:0};
  expect(getOrdersTabForInvoice(check)).toBe('Unbilled');
  expect(getOrdersTabForInvoice({...check,invoice_printed:1})).toBe('Draft');
});

it('replaces the loaded check snapshot and drops it when the register selection clears', () => {
  const previous = usePOSStore.getState();
  const saved = {message:{name:'A',custom_comments:'Allergy'}} as NonNullable<typeof previous.tableOrder>;
  try {
    usePOSStore.setState({selectedOrderType:'Take Away'});
    previous.setOrderForUpdate('A','Guest',undefined,[],saved);
    expect(usePOSStore.getState()).toMatchObject({tableOrder:saved,orderComment:'Allergy'});
    previous.setOrderForUpdate(null);
    expect(usePOSStore.getState()).toMatchObject({orderId:null,tableOrder:null,originalSentItems:[]});
  } finally {usePOSStore.setState(previous);}
});
