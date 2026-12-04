import { render, screen } from '@testing-library/react';
import { expect, it } from 'vitest';
import { Receipt, Summary } from './ClosedCheck';
import { quickFilters, type Bill, type InquirySummary } from './closed-check-data';
import { inquirySummary } from '../test/settled-page';

it('keeps eight filters and reports item voids independently of sales', () => {
  expect(quickFilters.map(([id]) => id)).toEqual([
    'all', 'paid', 'unpaid', 'room_charge', 'complimentary', 'returns', 'with_voids', 'cancelled',
  ]);
  const summary = {...inquirySummary, cancelled_count: 1, with_voids_count: 1,
    void_summary: {by_currency: {UGX: {item_void_count: 2, item_void_value: 2500, cancelled_check_count: 1}}}};
  render(<Summary summary={summary as InquirySummary} />);
  expect(screen.getAllByRole('term')).toHaveLength(6);
  const card = screen.getByText('Voids').parentElement!;
  expect(card.textContent).toMatch(/UGX 2,500/);
  expect(card.className).toContain('amber');
  expect(card.textContent).not.toContain('NaN');
});

it('shows removed items and trace references in the expanded audit table', () => {
  const b = {name:'INV-7', currency:'UGX', items:[], taxes:[], payments:[], status:'Cancelled',
    docstatus:2, cancel_reason:'Guest left', custom_return_approver:'manager',
    void_count:1, void_value:2500, voided_items:[{item_name:'Iced tea', void_type:'Item Void',
      qty_before:2, qty_after:0, qty_voided:2, voided_amount:2500, kot:'KOT-17',
      waste_stock_entry:'MAT-3', authorisation_log:'PIN-4', approved_by:'manager',
      requested_by:'cashier', approval_mode:'Manager PIN', after_served:1, is_waste:1}]};
  render(<Receipt bill={b as unknown as Bill} />);
  for (const ref of ['KOT-17','MAT-3','PIN-4','Iced tea','Guest left']) {
    expect(screen.getByText(new RegExp(ref))).toBeVisible();
  }
  expect(screen.getByText('Iced tea').closest('details')).toHaveAttribute('open');
});
