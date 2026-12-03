import { expect, it, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import { db } from '@ury/core';
import CaptainTableCard from '../src/captain/components/CaptainTableCard';
import { getActiveTableOrders } from '../src/captain/lib/captain-table-api';
import { initI18n } from '../src/i18n';
import type { Table } from '../src/lib/table-api';

it('shows the count and combined total on a table with two active checks', async () => {
  await initI18n('en');
  vi.spyOn(db,'getDocList').mockResolvedValue(['A','B'].map(name => ({name, restaurant_table:'T-04',grand_total:49000})));
  const orders = await getActiveTableOrders('Main');
  render(<CaptainTableCard table={{name:'T-04',occupied:1} as Table} order={orders.get('T-04')} ownership="mine" currency="UGX" onTap={vi.fn()}/>);
  expect(screen.getByRole('button')).toHaveTextContent(/2 checks.*98,000/);
});
