import { expect, it, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { fireEvent } from '@testing-library/react';
import CaptainOrder from '../src/captain/pages/CaptainOrder';
import { showToast } from '@ury/ui';
import { formatCurrency, call, db } from '@ury/core';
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

const floor = vi.hoisted(() => ({ split: false, refresh: vi.fn(), reload: vi.fn() }));
vi.mock('../src/captain/hooks/useTableOrderContext', () => ({
  useTableOrderContext: () => ({
    context: { table: {name:'T-04'}, order: {name:'B',custom_split_group:'G', rounded_total:80, items:[{name:'row',qty:1,rate:100,amount:90,comment:'No salt'}]} },
    permissions: { view:true, modify:false, split_bill:floor.split, print_bill:true },
    refetchContext:floor.refresh, reloadOrder:floor.reload,
    isOrderReady:true, alreadyOrderedLines:[], newOrChangedLines:[], reductionPendingLines:[],
  }),
}));
vi.mock('../src/store/pos-store', () => ({
  usePOSStore: () => ({ activeOrders:[{invoiceItemName:'row',name:'Soup',price:100,quantity:3}], orderId:'B', posProfile:{name:'POS',currency:'UGX'}, paymentModes:[],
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
  expect(screen.getByRole('button',{name:'Print bill'})).toBeEnabled();
  const recombine = screen.queryByRole('button',{name:'Recombine'});
  if (allowed) {
    expect(recombine).toBeEnabled();
    fireEvent.click(recombine!);
    expect(await screen.findByRole('dialog')).toHaveTextContent('A');
  } else expect(recombine).toBeNull();
});

it('opens the three workspace modes from the captain actions menu', async () => {
  await initI18n('en');
  floor.split = true;
  render(<MemoryRouter><CaptainOrder/></MemoryRouter>);
  fireEvent.click(screen.getByRole('button',{name:'More actions'}));
  fireEvent.click(screen.getByText('Split bill'));
  expect(screen.getAllByRole('tab').map(tab => tab.id)).toEqual(['split-manual','split-by_seat','split-even']);
});

vi.mock('../src/components/ManagerApproval', () => ({
  default: ({onApproved}: {onApproved: (result:{token:string})=>void}) =>
    <button onClick={()=>onApproved({token:'approved'})}>Approve split</button>,
}));

it('retries the captain multi-split with approval and refreshes the check', async () => {
  await initI18n('en');
  floor.split = true;
  const toast = vi.spyOn(showToast,'success');
  const post=vi.spyOn(call,'post').mockRejectedValueOnce(Object.assign(new Error('POS-AUTH-REQUIRED'), {
    pos_auth_challenge:{claim:{action:'split_check_multi',invoice:'B'}},
  })).mockResolvedValue({message:{new_invoices:['C']}});
  render(<MemoryRouter><CaptainOrder/></MemoryRouter>);
  fireEvent.click(screen.getByRole('button',{name:'More actions'}));
  fireEvent.click(screen.getByText('Split bill'));
  fireEvent.click(screen.getByRole('tab',{name:/Equal split/}));
  fireEvent.click(screen.getByRole('button',{name:'Confirm split'}));
  fireEvent.click(await screen.findByText('Approve split'));
  await vi.waitFor(()=>expect(floor.reload).toHaveBeenCalledOnce());
  expect(floor.refresh).toHaveBeenCalledOnce();
  expect(toast).toHaveBeenCalledWith(expect.stringContaining('C'));
  const endpoint='ury.ury.doctype.ury_order.ury_order.split_check_multi';
  expect(post).toHaveBeenCalledWith(endpoint,expect.objectContaining({source_invoice:'B',mode:'even',split_count:2}));
  expect(post).toHaveBeenCalledWith(endpoint,expect.objectContaining({source_invoice:'B',mode:'even',split_count:2,approval_token:'approved'}));
});

it('previews the saved invoice quantities, subtotal, comment and rounded total', async () => {
  await initI18n('en');
  floor.split = true;
  render(<MemoryRouter><CaptainOrder/></MemoryRouter>);
  fireEvent.click(screen.getByRole('button',{name:'More actions'}));
  fireEvent.click(screen.getByText('Split bill'));
  const line = screen.getByRole('button',{name:/1 × Soup/});
  expect(line).toHaveTextContent('No salt');
  expect(line).toHaveTextContent(formatCurrency(90,'UGX'));
  expect(screen.getAllByText(/Approx\. total/)[0]).toHaveTextContent(formatCurrency(80,'UGX'));
});

it('retries a single fractional split with approval and confirms the new invoice', async () => {
  await initI18n('en');
  floor.split = true;
  const toast = vi.spyOn(showToast,'success');
  const post = vi.spyOn(call,'post').mockRejectedValueOnce(Object.assign(new Error('POS-AUTH-REQUIRED'), {
    pos_auth_challenge:{claim:{action:'split_bill',invoice:'B'}},
  })).mockResolvedValue({message:{new_invoice:'NEW'}});
  render(<MemoryRouter><CaptainOrder/></MemoryRouter>);
  fireEvent.click(screen.getByRole('button',{name:'More actions'}));
  fireEvent.click(screen.getByText('Split bill'));
  fireEvent.click(screen.getByRole('button',{name:'½'}));
  fireEvent.click(screen.getByText('Confirm split'));
  fireEvent.click(await screen.findByText('Approve split'));
  await vi.waitFor(()=>expect(toast).toHaveBeenCalledWith(expect.stringContaining('NEW')));
  expect(post).toHaveBeenCalledWith(expect.stringMatching(/\.split_bill$/),expect.objectContaining({
    approval_token:'approved', source_invoice:'B', items_to_move:[{name:'row',qty:0.5,share:'1/2'}],
  }));
});
