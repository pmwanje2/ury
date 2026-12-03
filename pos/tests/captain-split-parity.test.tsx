import { expect, it, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { fireEvent } from '@testing-library/react';
import CaptainOrder from '../src/captain/pages/CaptainOrder';
import { call, db } from '@ury/core';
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

const floor = vi.hoisted(() => ({ split: false }));
vi.mock('../src/captain/hooks/useTableOrderContext', () => ({
  useTableOrderContext: () => ({
    context: { table: {name:'T-04'}, order: {name:'B',custom_split_group:'G'} },
    permissions: { view:true, modify:false, split_bill:floor.split, print_bill:true },
    isOrderReady:true, alreadyOrderedLines:[], newOrChangedLines:[], reductionPendingLines:[],
  }),
}));
vi.mock('../src/store/pos-store', () => ({
  usePOSStore: () => ({ activeOrders:[], orderId:'B', posProfile:{name:'POS'}, paymentModes:[],
    noOfPax:2, isOrderInteractionDisabled:() => false }),
}));

it.each([false,true])('shows the captain strip and gates recombine on split permission (%s)', async allowed => {
  await initI18n('en');
  floor.split = allowed;
  vi.spyOn(call,'get').mockResolvedValue({message:{invoices:['A','B'].map((name,i) => ({
    name, split_index:i+1, split_total:2, rounded_total:49000, customer:'Guest', docstatus:0,
    order_type:'Dine In', is_original:i===0,
  }))}});
  render(<MemoryRouter><CaptainOrder/></MemoryRouter>);
  expect(await screen.findByRole('button',{name:/2\/2.*B/})).toHaveAttribute('aria-current','true');
  expect(screen.getByRole('button',{name:'Print'})).toBeEnabled();
  const recombine = screen.queryByRole('button',{name:'Recombine'});
  if (allowed) {
    expect(recombine).toBeEnabled();
    fireEvent.click(recombine!);
    expect(await screen.findByRole('dialog')).toHaveTextContent('A');
  } else expect(recombine).toBeNull();
});
