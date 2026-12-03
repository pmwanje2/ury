import { expect, it } from 'vitest';
import { formatShareQty, isSharedLine, recombinePlan, checkStatus, groupSplitChecks } from './check-display';

import vectors from '../../tests/receipt-quantities.json';
import type { POSInvoice } from './invoice-api';

it.each(vectors)('formats $qty (shared=$shared) as $text', ({qty, shared, text}) => {
  expect(formatShareQty(qty, shared)).toBe(text);
});

it.each([{custom_split_group:'G'}, {custom_split_from:'A'}])('identifies discrete portions on either check', context => {
  expect(isSharedLine({qty:0.5, uom:'Glass'}, context)).toBe(true);
  expect(isSharedLine({qty:0.5, uom:'Glass'}, {})).toBe(false);
  expect(isSharedLine({qty:0.37, uom:'Kg', custom_origin_invoice_item:'row'}, context)).toBe(false);
  expect(isSharedLine({qty:0.5, uom:'Glass', custom_is_modifier:1}, context)).toBe(false);
});

it('separates two split groups at one table', () => {
  const rows = ['X','Y','X','Y'].map((custom_split_group,i) => ({
    name:String(i), custom_split_group, restaurant_table:'T-01',
  } as POSInvoice));
  expect(groupSplitChecks(rows)).toEqual([[rows[0],rows[2]],[rows[1],rows[3]]]);
});

it('indicates printed, paid, part-paid, requested and returned checks', () => {
  const row = {status:'Draft', invoice_printed:0, grand_total:10} as const;
  expect(checkStatus(row)).toBe('secondary');
  expect(checkStatus({...row, invoice_printed:1})).toBe('info');
  expect(checkStatus({...row, paid_amount:2})).toBe('warning');
  expect(checkStatus(row,true)).toBe('warning');
  expect(checkStatus({...row,status:'Paid'})).toBe('success');
  expect(checkStatus({...row,status:'Return'})).toBe('danger');
});

it('chooses the open original and sorts secondaries', () => {
  const members = ['C','B','A'].map((name,i) => ({name, docstatus:0, order_type:'Dine In', split_index:i+1, is_original:name==='B'}));
  expect(recombinePlan(members)).toEqual({primary:'B', secondaries:['A','C']});
  expect(recombinePlan([...members, {...members[0], order_type:'Delivery'}])).toBeNull();
});
