import {render, screen} from '@testing-library/react';
import {expect, it, vi} from 'vitest';
import {call} from '@ury/core';
import ShiftReportDialog from './ShiftReportDialog';

it('shows void totals alongside the shift report', async () => {
  const unnamed = [{name: "Unspecified", count: 1, value: 60}];
  vi.spyOn(call,'get').mockResolvedValue({message:{columns:[],rows:[],currency:'UGX',
    error_corrects:{count:1,value:20},item_voids:{count:1,value:60,manager_pin_count:1},
    cancelled_checks:{count:0,value:0},returns:{count:0,value:0},top_reasons:unnamed,by_approver:unnamed }});
  render(<ShiftReportDialog open onOpenChange={vi.fn()} posProfile="Bar" posOpeningEntry="SHIFT-1" />);
  expect(await screen.findByText('Voids & Adjustments')).toBeVisible();
  expect(screen.getAllByText(/^Unspecified · 1 ·/)).toHaveLength(2);
});
