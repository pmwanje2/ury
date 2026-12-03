import { expect, it } from 'vitest';
import { formatShareQty, isSharedLine, recombinePlan } from './check-display';

it.each([[1, "1"], [0.5, "½"], [1.5, "1½"], [0.3333, "⅓"], [0.3334, "⅓"], [0.6667, "⅔"], [0.6668, "⅔"], [0.25, "¼"], [0.1428, "1/7"], [0.1432, "1/7"], [0.05, "1/20"], [0.0532, "1/19"], [0.37, "0.37"]] as const)('formats %s as %s', (qty, expected) => {
  expect(formatShareQty(qty)).toBe(expected);
});
it('distinguishes shared portions from weighed items and modifiers', () => {
  expect(isSharedLine({qty: 0.37})).toBe(false);
  expect(isSharedLine({qty: 0.5, custom_origin_invoice_item: 'row'})).toBe(true);
  expect(isSharedLine({qty: 0.5, custom_is_modifier: 1, custom_is_shareable: 1})).toBe(false);
});
it('chooses the open original and sorts secondaries', () => {
  const members = ['C','B','A'].map((name,i) => ({name, docstatus:0, order_type:'Dine In', split_index:i+1, is_original:name==='B'}));
  expect(recombinePlan(members)).toEqual({primary:'B', secondaries:['A','C']});
  expect(recombinePlan([...members, {...members[0], order_type:'Delivery'}])).toBeNull();
});
