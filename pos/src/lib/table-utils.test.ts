import { expect, it } from 'vitest';
import { compareTableNames, formatMergedTableLabel, formatMergedTableLabelFromGroup } from './table-utils';

it('sorts table numbers naturally', () => {
  expect(['T-10', 'T-2', 'T-1', 'T-20', 'T-3'].sort(compareTableNames))
    .toEqual(['T-1', 'T-2', 'T-3', 'T-10', 'T-20']);
});

it('sorts merged table labels naturally', () => {
  expect(formatMergedTableLabelFromGroup(['T-10', 'T-2'])).toBe('T-2 + T-10');
  expect(formatMergedTableLabel('T-10', 'T-2, T-11, T-3')).toBe('T-10 + T-2 + T-3 + T-11');
});
