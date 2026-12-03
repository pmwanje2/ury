import { expect, it } from 'vitest';
import { approxCheckTotals, evenPanes, manualPaneTotals, seatPanes, shareParts } from './split-math';

const dish = { name: 'dish', item_name: 'Chicken', amount: 49000, qty: 1, rate: 49000, custom_seat_no: 2 };
it('divides stock quantities in integer four-decimal units', () => {
  expect(shareParts(0.29, 2)).toBe(0.145);
  expect(evenPanes([{ ...dish, qty: 0.29 }], 2)[0][0].qty).toBe(0.145);
});
it.each([
  [1, 2, 24500n, [24500n]],
  [2, 2, 49000n, [49000n]],
  [2, 3, 32668n, [32666n, 32666n]],
] as const)('allocates %i lines across %i checks', (lines, n, original, children) => {
  const items = Array.from({length:lines}, (_, i) => ({...dish, name:String(i)}));
  const result = manualPaneTotals(items, evenPanes(items, n), 'UGX');
  expect(result.check1Minor).toBe(original);
  expect(result.paneMinor).toEqual(children);
});
it('keeps the lowest seat including seat zero', () => {
  const seats = [dish, {...dish, name:'a', custom_seat_no:1}];
  expect(seatPanes(seats, 'keep')[0][0].name).toBe('dish');
  expect(seatPanes([...seats,{...dish,name:'z',custom_seat_no:0}], 'keep').map(p => p[0].name)).toEqual(['a','dish']);
});
it('conserves a discounted total down to the last minor unit', () => {
  expect(approxCheckTotals(91n,[33n,33n],100n).reduce((a,b)=>a+b)).toBe(91n);
});

it.each(['even', 'manual'] as const)('uses the held gross for consecutive %s thirds', mode => {
  const item = {...dish, amount: 98000};
  const thirds = [[{name: dish.name, qty: 0.3333, share: '1/3'}], [{name: dish.name, qty: 0.3333, share: '1/3'}]];
  const plan = mode === 'manual' ? thirds : evenPanes([item], 3);
  const {check1Minor, paneMinor} = manualPaneTotals([item], plan, 'UGX', mode);
  expect([check1Minor, ...paneMinor]).toEqual([32667n, 32666n, 32667n]);
});

it('truncates plain partial moves on the remaining gross', () => {
  const {check1Minor, paneMinor} = manualPaneTotals([{...dish, qty:3, amount:101}], [[{name:dish.name, qty:1}]], 'UGX');
  expect([check1Minor, ...paneMinor]).toEqual([68n, 33n]);
});
