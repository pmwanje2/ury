import { settledPage } from '../test/settled-page';
import { usePOSStore } from '../store/pos-store';
import { act, fireEvent, render, screen, within, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { expect, it, vi } from 'vitest';
import { call } from '@ury/core';
import Orders from './Orders';
import { isOpeningGatedRoute } from '../components/POSOpeningProvider';

it('keeps transactional orders gated and exposes the closed register without an opening', () => {
  expect(isOpeningGatedRoute('/orders')).toBe(true);
  expect(isOpeningGatedRoute('/orders/settled')).toBe(false);
});

it('searches posted checks, previews original tenders, and retries only the copy', async () => {
  const get = vi.spyOn(call, 'get').mockResolvedValue(settledPage([{name:'INV-8', status:'Partly Paid', posting_date:'2026-10-01', currency:'UGX', outstanding_amount:75, grand_total:100, items:[{item_name:'Lunch',qty:1,amount:100}], taxes:[{description:'VAT',tax_amount:10}], payments:[{mode_of_payment:'Visa',amount:25}]}]));
  const post = vi.spyOn(call,'post').mockResolvedValueOnce({message:{status:'FAILED',failure_reason:'offline'}}).mockResolvedValueOnce({message:{status:'SUBMITTED'}});
  render(<MemoryRouter initialEntries={['/orders/settled']}><Orders /></MemoryRouter>);
  fireEvent.click(await screen.findByRole('button',{name:'Search'}));
  fireEvent.click(await screen.findByRole('button',{name:/INV-8/}));
  for (const label of ['Lunch','VAT','Visa']) expect(within(screen.getByRole('article')).getByText(label)).toBeTruthy();
  expect(screen.getByText(/Amount on account.*75/i)).toBeTruthy();
  expect(screen.queryByRole('button',{name:/edit|settle bill|collect|cancel order/i})).toBeNull();
  fireEvent.click(screen.getByRole('button',{name:'Print copy'}));
  fireEvent.click(await screen.findByRole('button',{name:'Retry copy'}));
  expect(get.mock.calls.some(c=>c[0]==='ury.ury_pos.api.list_settled_bills')).toBe(true);
  expect(post.mock.calls[0]).toEqual(post.mock.calls[1]);
  expect(post.mock.calls[0][0]).toBe('ury.ury_pos.api.print_bill_copy');
});

it('keeps the settled register open when a numbered fallback is cancelled', async () => {
  vi.spyOn(call, 'get').mockResolvedValue(settledPage([{ name: 'COPY-4', currency: 'UGX', items: [], payments: [], taxes: [] }]));
  vi.spyOn(call, 'post').mockImplementation(async method => method.endsWith('begin_bill_copy_dispatch') ? {message: {status: 'DISPATCHING', render_grant: 'one-use'}} : ({ message: { status: 'RESERVED', dispatch_token: 'attempt-1', delivery: 'browser', html: 'COPY #4', print_url: '/printview?copy_number=4' } }));
  const navigate = vi.fn();
  vi.spyOn(window, 'open').mockReturnValue({ closed: true, location: { replace: navigate } } as unknown as Window);
  vi.spyOn(window, 'confirm').mockReturnValue(false);
  render(<MemoryRouter initialEntries={['/orders/settled']}><Orders /></MemoryRouter>);
  fireEvent.click(await screen.findByRole('button', { name: 'Search' }));
  fireEvent.click(await screen.findByRole('button', { name: /COPY-4/ }));
  fireEvent.click(screen.getByRole('button', { name: 'Print copy' }));
  await vi.waitFor(() => expect(navigate).toHaveBeenCalledWith('/printview?copy_number=4&render_grant=one-use'));
  expect(await screen.findByText(/delivery was not confirmed/i)).toBeTruthy();
  expect(call.post).not.toHaveBeenCalledWith(expect.stringContaining('confirm_bill_copy'), expect.anything());
});

const inquiry = 'ury.ury_pos.api.list_settled_bills';
const bill = {name: 'CLOSED-1', currency: 'UGX', status: 'Consolidated', items: [], payments: [], taxes: []};
const open = () => render(<MemoryRouter initialEntries={['/orders/settled']}><Orders /></MemoryRouter>);

it('reads full-scope KPIs and counts and requests each server-filtered first page', async () => {
  const get = vi.spyOn(call, 'get').mockImplementation(async (_method, params) =>
    settledPage([{...bill, name: params?.status_filter === 'unpaid' ? 'LATE-UNPAID' : bill.name}],
      params?.status_filter === 'all' ? 27 : 1));
  open();
  await screen.findByText('1–1 of 27');
  for (const [title,value] of [['Net Sales','UGX 825'],['VAT / Tax','UGX 165'],['Collected / Paid','UGX 915'],['On Account / Due','UGX 75']]) {
    expect(screen.getByText(title).nextElementSibling?.textContent).toBe(value);
  }
  fireEvent.click(screen.getByRole('button',{name:'Next'}));
  await screen.findByText('21–21 of 27');
  for (const [name, code] of [['Paid 21','paid'],['On Account / Unpaid 2','unpaid'],['Room Charge 4','room_charge'],
    ['Complimentary 3','complimentary'],['Returns 1','returns'],['All 27','all']]) {
    fireEvent.click(screen.getByRole('button',{name}));
    await screen.findByRole('button',{name:code === 'unpaid' ? 'LATE-UNPAID' : bill.name});
    expect(get).toHaveBeenLastCalledWith(inquiry,expect.objectContaining({status_filter:code,start:0}));
    if (code === 'paid') expect(screen.getAllByText('Consolidated').length).toBeGreaterThan(0);
  }
});

it('tracks hydrated and rolling business dates until the operator changes the date scope', async () => {
  const original = usePOSStore.getState().posProfile;
  const setDay = (day: string) => act(() => usePOSStore.setState({
    posProfile:{...original,active_business_date:day} as NonNullable<typeof original>,
  }));
  const get = vi.spyOn(call,'get').mockResolvedValue(settledPage([bill]));
  const day = (offset: number) => {
    const d = new Date(); d.setDate(d.getDate()+offset);
    return [d.getFullYear(),String(d.getMonth()+1).padStart(2,'0'),String(d.getDate()).padStart(2,'0')].join('-');
  };
  try {
    usePOSStore.setState({posProfile:null});
    open();
    await screen.findByText(bill.name);
    for (const business_date of ['2026-01-03','2026-01-04']) {
      setDay(business_date);
      await vi.waitFor(() => expect(get).toHaveBeenLastCalledWith(inquiry,expect.objectContaining({business_date})));
      expect(get.mock.lastCall?.[1]).not.toHaveProperty('date_from');
      expect(get.mock.lastCall?.[1]).not.toHaveProperty('date_to');
      await screen.findByText(bill.name);
    }
    for (const [name,from,to] of [['Today',day(0),day(0)],['Yesterday',day(-1),day(-1)],['Last 7 Days',day(-6),day(0)]]) {
      fireEvent.click(screen.getByRole('button',{name}));
      await screen.findByText(bill.name);
      expect(get).toHaveBeenLastCalledWith(inquiry,expect.objectContaining({date_from:from,date_to:to}));
      expect(get.mock.lastCall?.[1]).not.toHaveProperty('business_date');
    }
    fireEvent.click(screen.getByRole('button',{name:'Custom'}));
    fireEvent.change(screen.getByLabelText('From date'),{target:{value:day(-8)}});
    fireEvent.click(screen.getByRole('button',{name:'Search'}));
    await screen.findByText(bill.name);
    const count = get.mock.calls.length;
    setDay('2026-01-05');
    expect(get.mock.calls.length).toBe(count);
    expect(get.mock.lastCall?.[1]).toMatchObject({date_from:day(-8)});
    fireEvent.click(screen.getByRole('button',{name:'Business Date'}));
    await screen.findByText(bill.name);
    expect(get.mock.lastCall?.[1]).toMatchObject({business_date:'2026-01-05'});
  } finally { act(() => usePOSStore.setState({posProfile:original})); }
});

it('shows line discounts, comp authorization, FX, and the locked return receipt on small screens', async () => {
  const scroll = vi.fn();
  const original = HTMLElement.prototype.scrollIntoView;
  HTMLElement.prototype.scrollIntoView = scroll;
  vi.stubGlobal('matchMedia', (query: string) => ({matches:query.includes('max-width'),media:query}));
  vi.spyOn(call,'get').mockResolvedValue(settledPage([{...bill,is_return:1,custom_is_complimentary:1,
    custom_comp_reason:'Service recovery',custom_comp_approver:'Duty manager',discount_amount:12,
    items:[{item_name:'Tea',qty:1,amount:20,discount_percentage:15,custom_is_complimentary:1}],
    payments:[{mode_of_payment:'Foreign cash',amount:20,custom_tender_currency:'USD',custom_tender_amount:2,custom_exchange_rate:10}]}]));
  try {
    open();
    fireEvent.click(await screen.findByRole('button',{name:bill.name}));
    const receipt = within(screen.getByRole('article'));
    for (const text of ['Service recovery','Duty manager','UGX 12','Return locked','USD 2.00 @ 10']) expect(receipt.getByText(text)).toBeTruthy();
    const item = within(receipt.getByText('Tea').closest('tr')!);
    expect(item.getByText('Comp')).toBeTruthy();
    expect(item.getByText(/15%/)).toBeTruthy();
    expect(scroll).toHaveBeenCalled();
  } finally {HTMLElement.prototype.scrollIntoView = original; vi.unstubAllGlobals();}
});

it('keeps the active check and tip dialog draft through a business-date rollover', async () => {
  const original = usePOSStore.getState().posProfile;
  const setDay = (day: string) => act(() => usePOSStore.setState({
    posProfile:{...original, name:'Till', active_business_date:day} as NonNullable<typeof original>,
  }));
  vi.spyOn(call,'get').mockImplementation(async (method, params) => method === inquiry
    ? settledPage(params?.business_date === '2026-01-01' ? [{...bill, status:'Paid'}] : [])
    : {message:[]});
  try {
    setDay('2026-01-01');
    open();
    fireEvent.click(await screen.findByRole('button',{name:bill.name}));
    fireEvent.click(screen.getByRole('button',{name:'Adjust Tip'}));
    const input = within(await screen.findByRole('dialog')).getByRole('spinbutton');
    fireEvent.change(input,{target:{value:'17'}});
    await act(async () => {setDay('2026-01-02');});
    expect(within(screen.getByRole('dialog')).getByRole('spinbutton')).toBe(input);
    expect((input as HTMLInputElement).value).toBe('17');
    expect(screen.getByRole('heading',{name:bill.name,hidden:true})).toBeTruthy();
  } finally {act(() => usePOSStore.setState({posProfile:original}));}
});

it.each([
  ['', '', /bill number/i],
  ['2026-01-01','2026-02-15',/31 days/i],
])('explains an invalid custom range %s through %s before searching', async (from,to,reason) => {
  const get = vi.spyOn(call,'get').mockResolvedValue(settledPage([bill]));
  open();
  await screen.findByText(bill.name);
  fireEvent.click(screen.getByRole('button',{name:'Custom'}));
  fireEvent.change(screen.getByLabelText('From date'),{target:{value:from}});
  fireEvent.change(screen.getByLabelText('To date'),{target:{value:to}});
  const calls = get.mock.calls.length;
  fireEvent.click(screen.getByRole('button',{name:'Search'}));
  expect(await screen.findByRole('alert')).toHaveTextContent(reason);
  expect(get.mock.calls.length).toBe(calls);
});

it('opens a deep-linked cancelled check with only the manager audit print action available', async () => {
  const cancelled = {...bill, name:'C-42', docstatus:2, status:'Cancelled',
    can_print_audit_copy:true, cancel_reason:'Kitchen closed'};
  const get = vi.spyOn(call,'get').mockImplementation(async method =>
    method === inquiry ? settledPage([cancelled]) : {message:cancelled});
  render(<MemoryRouter initialEntries={['/orders/settled?status=cancelled&check=C-42']}><Orders /></MemoryRouter>);
  expect(await screen.findByRole('button',{name:'Print Audit Copy (Not a Receipt)'})).toBeEnabled();
  expect(within(screen.getByRole('article')).getByText('C-42')).toBeVisible();
  expect(screen.getByRole('button',{name:/print copy|print receipt/i})).toBeDisabled();
  const html = '<html><body>AUDIT COPY — NOT A RECEIPT C-42 server-line</body></html>';
  const post = vi.spyOn(call,'post').mockResolvedValue({message:{html}});
  const slip = document.implementation.createHTMLDocument();
  const print = vi.fn();
  const popup = vi.spyOn(window,'open').mockReturnValue({document:slip,print} as unknown as Window);
  try {
    fireEvent.click(screen.getByRole('button',{name:'Print Audit Copy (Not a Receipt)'}));
    await waitFor(() => expect(print).toHaveBeenCalledOnce());
    expect(post).toHaveBeenCalledWith('ury.ury_pos.api.get_void_audit_copy',{invoice:'C-42'});
    expect(post.mock.invocationCallOrder[0]).toBeLessThan(popup.mock.invocationCallOrder[0]);
    expect(slip.body.textContent).toContain('AUDIT COPY — NOT A RECEIPT');
    expect(slip.body.textContent).toContain('server-line');
    expect(slip.body.textContent).toContain('C-42');
    expect(print).toHaveBeenCalledOnce();
  } finally { popup.mockRestore(); }
  expect(get).toHaveBeenCalledWith(inquiry,expect.objectContaining({status_filter:'cancelled'}));
});
