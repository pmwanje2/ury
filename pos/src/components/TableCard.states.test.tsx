import { act, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { expect, it, vi } from 'vitest';
import * as orderApi from '../lib/order-api';
import { call } from '@ury/core';
import TableCard from './TableCard';
import type { Table } from '../lib/table-api';

vi.mock('../i18n', () => ({ t: (key: string) => key }));
vi.mock('./TableActionsMenu', () => ({ default: () => null }));

function show(state: Table['custom_table_state'], occupied = 0, name = 'T1', props = {}) {
  const onMarkClean = vi.fn();
  const onPay = vi.fn();
  render(<TableCard {...props} table={{
    name, occupied, no_of_seats: 4, restaurant_room: 'Main',
    table_shape: 'Rectangle', branch: 'Outlet', company: 'Company', is_take_away: 0,
    latest_invoice_time: '', custom_table_state: state,
  }} menuOpen={false} onMenuOpenChange={vi.fn()} onMerge={vi.fn()} onUnmerge={vi.fn()}
    onNavigate={vi.fn()} onPreview={vi.fn()} onPrint={vi.fn()} isPrinting={false}
    onMarkClean={onMarkClean} onPay={onPay} />);
  return { onMarkClean, onPay };
}

it('shows a dirty table with a one-tap clean action', async () => {
  const { onMarkClean } = show('Dirty');
  expect(screen.getByText('floor.dirty')).toBeVisible();
  await userEvent.click(screen.getByRole('button', { name: 'floor.mark_clean' }));
  expect(onMarkClean).toHaveBeenCalledOnce();
});

it('shows a printed check with a direct pay action', async () => {
  const { onPay } = show('Check Printed', 1);
  expect(screen.getByText('floor.check_printed')).toBeVisible();
  await userEvent.click(screen.getByRole('button', { name: 'floor.pay' }));
  expect(onPay).toHaveBeenCalledOnce();
});

it('renders occupied and pay-only floor cards without per-card order or print-state reads', async () => {
  const order = vi.spyOn(orderApi, 'getTableOrder').mockResolvedValue({message: {name: 'INV'}} as Awaited<ReturnType<typeof orderApi.getTableOrder>>);
  const get = vi.spyOn(call, 'get').mockResolvedValue({message: {}});
  await act(async () => {
    show('Seated', 1, 'T1', {billProfile: 'Main Till'});
    show('Seated', 1, 'T2', {billProfile: 'Main Till'});
    show('Check Printed', 1, 'T3', {billProfile: 'Main Till'});
  });
  expect(screen.getAllByRole('button', {name: 'order.print_bill'})).toHaveLength(2);
  expect(screen.getAllByRole('button', {name: 'floor.pay'})).toHaveLength(3);
  expect(order).not.toHaveBeenCalled();
  expect(get).not.toHaveBeenCalledWith('ury.ury_pos.floor_actions.bill_print_state', expect.anything());
});
