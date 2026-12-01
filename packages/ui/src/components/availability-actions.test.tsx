import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { expect, it, vi } from 'vitest';
import { AvailabilityActionMenu } from '../index';

const labels = {
  manage: 'Manage availability', soldOut: 'Sold out', restore: 'Available again',
  dailyCount: 'Daily count', setCount: 'Set count', reset: 'Reset daily', error: 'Update failed',
};

it('keeps restore and count controls out of the cashier menu', async () => {
  render(<AvailabilityActionMenu actions={{canRestore:false, update:vi.fn()}} labels={labels} manualSoldOut={false} />);
  await userEvent.click(screen.getByRole('button',{name:labels.manage}));
  expect(screen.getByRole('button',{name:labels.soldOut})).toBeEnabled();
  expect(screen.queryByRole('spinbutton')).toBeNull();
  expect(screen.queryByRole('button',{name:labels.setCount})).toBeNull();
});

it.each([[true,'Start of business day'],[false,'Never']] as const)('sets a manager count with reset=%s', async (reset,policy) => {
  const update = vi.fn().mockResolvedValue(undefined);
  render(<AvailabilityActionMenu actions={{canRestore:true,update}} labels={labels} manualSoldOut />);
  await userEvent.click(screen.getByRole('button',{name:labels.manage}));
  await userEvent.type(screen.getByRole('spinbutton',{name:labels.dailyCount}),'7');
  if (!reset) await userEvent.click(screen.getByRole('checkbox',{name:labels.reset}));
  await userEvent.click(screen.getByRole('button',{name:labels.setCount}));
  expect(update).toHaveBeenCalledExactlyOnceWith({count:7,reset_policy:policy});
});
