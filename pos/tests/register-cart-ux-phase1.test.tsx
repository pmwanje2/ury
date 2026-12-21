import { call } from '@ury/core';
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import OrderPanel from '../src/components/OrderPanel';
import Header from '../src/components/Header';
import Footer from '../src/components/Footer';
import POS from '../src/pages/POS';
import { PLUKeypad } from '../src/components/PLUKeypad';
import { syncOrder, previewOrderTotals } from '../src/lib/order-api';

vi.mock('../src/components/ManagerApproval', () => ({
  default: ({ claim, onApproved }: any) => <button onClick={() => onApproved({
    token: JSON.stringify(claim), reason: 'Guest declined',
  })}>Approve reduction</button>,
}));

const posState = vi.hoisted(() => ({
  activeOrders: [
    {
      id: 'RICE',
      item: 'RICE',
      uniqueId: 'ROW-1',
      name: 'White Rice',
      course: 'Sides',
      price: 10000,
      quantity: 1,
    },
  ] as any[],
  categories: [
    { name: 'Sides', label: 'Sides', icon: 'utensils' },
    { name: 'Mains', label: 'Mains', icon: 'utensils' },
  ],
  categoriesDerived: false,
  selectedCategory: '',
  setSelectedCategory: vi.fn(),
  quickFilter: 'all' as const,
  setQuickFilter: vi.fn(),
  menuItems: [
    { id: 'RICE', item: 'RICE', name: 'White Rice', item_name: 'White Rice', price: 10000, course: 'Sides', image: null },
  ],
  loading: false,
  error: null as string | null,
  isInitializing: false,
  posProfile: {
    name: 'Tankhill Grill Room POS',
    branch: 'Tankhill',
    company: 'SEB HOTEL MUYENGA LTD',
    currency: 'UGX',
    active_business_date: '2026-11-30',
  } as any,
  currency: 'UGX',
  selectedOrderType: 'Dine In',
  selectedTable: 'T-01',
  selectedRoom: 'Grill Room',
  tableOrder: null,
  editCustomer: null,
  selectedCustomer: { id: 'Walk-in', name: 'Tankhill Inn By SEB Walk-in Guest' },
  selectedAggregator: null,
  isUpdatingOrder: false,
  orderId: null as string | null,
  originalSentItems: [] as any[],
  lastModifiedTime: null,
  orderComment: '',
  guestLabel: '',
  activeSeat: 0,
  seatNames: {} as Record<number, string>,
  dirtySeatNames: {} as Record<number, string>,
  noOfPax: 1,
  paymentModes: ['Cash'],
  orderLoading: false,
  searchQuery: '',
  activeServingPeriod: null as any,
  activeTaxSummary: { label: 'VAT 18% Inclusive - THI' } as any,
  setSearchQuery: vi.fn(),
  setShowVoluntaryClosing: vi.fn(),
  setActiveSeat: vi.fn(),
  setSeatName: vi.fn(),
  setLinePlacement: vi.fn(),
  resetOrderState: vi.fn(),
  clearOrder: vi.fn(),
  setNoOfPax: vi.fn(),
  removeFromOrder: vi.fn(),
  updateQuantity: vi.fn(),
  setSelectedItem: vi.fn(),
  addToOrder: vi.fn(),
  addConfiguredItems: vi.fn(),
  setOrderComment: vi.fn(),
  setGuestLabel: vi.fn(),
  loadTableOrder: vi.fn(),
  isOrderInteractionDisabled: () => false,
  isMenuInteractionDisabled: () => false,
}));

vi.mock('../src/store/pos-store', () => ({
  usePOSStore: () => posState,
}));

const cashierRoles = vi.hoisted(() => ['Cashier']);

vi.mock('../src/store/root-store', () => ({
  useRootStore: (selector?: (s: any) => any) => {
    const rootState = {
      user: { name: 'paul@example.com', full_name: 'Paul Mwanje', roles: cashierRoles },
      orderSearchQuery: '',
      setOrderSearchQuery: vi.fn(),
    };
    return typeof selector === 'function' ? selector(rootState) : rootState;
  },
}));

vi.mock('../src/lib/order-api', () => ({
  syncOrder: vi.fn(async () => ({ message: { name: 'INV-1' } })),
  previewOrderTotals: vi.fn(),
}));

vi.mock('../src/lib/kot-status-api', () => ({
  getOrderKotStatus: vi.fn(async () => ({ items: {} })),
}));

vi.mock('../src/lib/use-menu-availability', () => ({
  useMenuAvailability: () => ({ availabilityMap: {}, availabilityStale: false, refetchAll: vi.fn() }),
}));

vi.mock('../src/lib/availability-api', () => ({
  isUnavailable: () => false,
  setItemAvailability: vi.fn(),
}));

vi.mock('../src/components/CustomerSelect', () => ({
  CustomerSelect: () => <div data-testid="customer-select-mock">Customer Select</div>,
}));

vi.mock('../src/components/OrderTypeSelect', () => ({
  default: () => <div data-testid="order-type-select-mock">Order Type Select</div>,
}));

vi.mock('../src/components/ProductDialog', () => ({ default: () => null }));
vi.mock('../src/components/CommentDialog', () => ({ default: () => null }));
vi.mock('../src/components/HoldFireControls', () => ({ HoldFireControls: () => null }));
vi.mock('../src/components/Sidebar', () => ({ default: () => <div>Sidebar</div> }));
vi.mock('../src/components/MenuList', () => ({ default: () => <div>MenuList</div> }));
vi.mock('../src/components/OutletSwitcher', () => ({ default: () => null }));
vi.mock('../src/components/TimeclockButton', () => ({ default: () => null }));
vi.mock('../src/components/PrinterWatch', () => ({ PrinterStatusButton: () => null }));
vi.mock('../src/components/ApprovalPinProvider', () => ({
  useApprovalPin: () => ({ openDialog: vi.fn(), canManagePins: false }),
}));
vi.mock('../src/components/TillLogout', () => ({
  useTillLogout: () => ({ loggingOut: false, handleLogout: vi.fn() }),
}));

describe('Phase 1 POS Register & Cart Layout UX', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    cashierRoles.splice(0, cashierRoles.length, 'Cashier');
    posState.orderId = null;
    posState.isUpdatingOrder = false;
    posState.activeOrders = [
      {
        id: 'RICE',
        item: 'RICE',
        uniqueId: 'ROW-1',
        name: 'White Rice',
        course: 'Sides',
        price: 10000,
        quantity: 1,
      },
    ];
    posState.selectedOrderType = 'Dine In';
    posState.selectedTable = 'T-01';
    posState.noOfPax = 1;
    posState.activeSeat = 0;
    posState.seatNames = {};
    posState.guestLabel = '';
    vi.mocked(previewOrderTotals).mockResolvedValue({
      subtotal: 10000,
      net_total: 8475,
      discount_amount: 0,
      grand_total: 10000,
      rounded_total: 10000,
      tax_rows: [{ description: 'VAT 18% Inclusive', tax_amount: 1525 }],
      item_taxes: [{ item_code: 'RICE', rate: 10000, net_amount: 8475, tax_amount: 1525 }],
      efris_warnings: [],
    } as any);
  });

  it('blocks sending on an expired opening entry', () => {
    posState.posProfile.business_date_state = 'expired';
    try {
      render(<OrderPanel />);
      expect(screen.getByRole('button', {name: /^Send$/})).toBeDisabled();
    } finally { delete posState.posProfile.business_date_state; }
  });

  it('keeps a saved zero-cover split check clean until the cover count changes', () => {
    const saved = { ...posState.activeOrders[0], invoiceItemName: 'ROW' };
    posState.activeOrders = [saved];
    posState.originalSentItems = [{ invoice_item_name: 'ROW', qty: saved.quantity, rate: saved.price, comment: '' }];
    posState.orderId = 'CHECK';
    posState.noOfPax = 0;
    Object.assign(posState, { tableOrder: { message: {
      name: 'CHECK', custom_split_group: 'GROUP', no_of_pax: 0,
      order_type: posState.selectedOrderType, customer: posState.selectedCustomer.id,
    } } });
    try {
      const action = vi.fn();
      const { rerender } = render(<OrderPanel onCheckAction={action} />);
      const send = screen.getByRole('button', { name: 'Send' });
      const split = screen.getByRole('button', { name: 'Split' });
      expect(send).toBeDisabled();
      expect(split).toBeEnabled();
      posState.noOfPax = 1;
      rerender(<OrderPanel onCheckAction={action} />);
      expect(send).toBeEnabled();
      expect(split).toBeDisabled();
    } finally {
      posState.tableOrder = null;
      posState.originalSentItems = [];
    }
  });

  it('enables clean-check actions and gates them behind Send after a new line', () => {
    const saved = {...posState.activeOrders[0], invoiceItemName:'ROW'};
    const fresh = {...saved, invoiceItemName:undefined, uniqueId:'NEW'};
    posState.orderId = 'CHECK';
    posState.originalSentItems = [{invoice_item_name:'ROW',qty:saved.quantity,rate:saved.price,comment:''}];
    posState.activeOrders = [saved];
    const action = vi.fn();
    try {
      const {rerender} = render(<OrderPanel onCheckAction={action} />);
      const send = screen.getByRole('button',{name:'Send'});
      const keys = ['Print check','Pay','Split','Transfer'].map(name => screen.getByRole('button',{name}));
      expect(send).toBeDisabled();
      keys.forEach(key => expect(key).toBeEnabled());
      posState.activeOrders = [saved,fresh];
      rerender(<OrderPanel onCheckAction={action} />);
      expect(send).toBeEnabled();
      for (const key of keys) {
        expect(key).toBeDisabled();
        expect(key).toHaveAttribute('title','Send first');
        fireEvent.click(key);
      }
      expect(action).not.toHaveBeenCalled();
    } finally { posState.originalSentItems = []; }
  });

  it('announces active 86 mode above the grid and exits it in one tap', () => {
    cashierRoles.push('URY Cashier');
    render(<POS />);
    const toggle = screen.getByRole('button',{name:'86 mode'});
    fireEvent.click(toggle);
    const banner = screen.getByRole('status', {name:'86 mode'});
    expect(banner).toHaveTextContent('86 mode active');
    expect(banner.compareDocumentPosition(screen.getByText('MenuList')) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    fireEvent.click(within(banner).getByRole('button',{name:'Exit 86 mode'}));
    expect(toggle).toHaveAttribute('aria-pressed','false');
    expect(screen.queryByRole('status',{name:'86 mode'})).toBeNull();
  });

  it('protects sent rows while discarding and repeating into the unsent round', () => {
    const sent = { ...posState.activeOrders[0], invoiceItemName: 'SERVER-ROW', reservationLineKey: 'key' };
    posState.activeOrders = [sent];
    posState.orderId = 'CHECK';
    const { rerender } = render(<OrderPanel />);
    const list = within(screen.getByTestId('order-items-list'));
    expect(list.queryByRole('button', { name: '-' })).toBeNull();
    expect(list.queryByRole('button', { name: 'Discard unsent' })).toBeNull();
    expect(list.getByRole('button', { name: 'Void…' })).toBeVisible();
    // A clean sent line grows in place (round-aware consolidation); the server fires only the +1 delta.
    fireEvent.click(list.getByRole('button', { name: '+' }));
    expect(posState.updateQuantity).toHaveBeenCalledWith('ROW-1', 2);
    expect(posState.addConfiguredItems).not.toHaveBeenCalled();
    posState.activeOrders = [sent, { ...sent, invoiceItemName: undefined, uniqueId: 'NEW' }];
    rerender(<OrderPanel />);
    fireEvent.click(list.getByRole('button', { name: 'Discard unsent' }));
    expect(posState.removeFromOrder.mock.calls).toEqual([['NEW']]);
    expect(posState.clearOrder).not.toHaveBeenCalled();
  });

  it('voids the exact persisted invoice row immediately using the entered reason', async () => {
    posState.orderId = 'CHECK';
    posState.activeOrders[0].invoiceItemName = 'SERVER-ROW';
    const get = vi.spyOn(call, 'get').mockResolvedValue({message: []});
    const post = vi.spyOn(call, 'post').mockRejectedValue(new Error('Stopped after recording request'));
    try {
      render(<OrderPanel />);
      fireEvent.click(screen.getByRole('button', {name: 'Void…'}));
      const dialog = within(screen.getByRole('dialog'));
      fireEvent.change(dialog.getByRole('textbox'), {target: {value: 'Guest declined'}});
      fireEvent.click(dialog.getByRole('button', {name: 'Confirm void'}));
      await waitFor(() => expect(post).toHaveBeenCalledWith(
        'ury.ury.api.ury_pos_invoice_qty_reduction.reduce_order_item_qty',
        expect.objectContaining({invoice_id: 'CHECK', item_row_name: 'SERVER-ROW', new_qty: 0, reason: 'Guest declined'}),
      ));
      expect(syncOrder).not.toHaveBeenCalled();
    } finally { get.mockRestore(); post.mockRestore(); }
  });

  it('binds supervisor approval to the reduced sent row when the challenge has an empty claim', async () => {
    posState.orderId = 'CHECK';
    posState.isUpdatingOrder = true;
    posState.activeOrders[0].reservationLineKey = 'key';
    posState.originalSentItems = [{item_code: 'RICE', reservation_line_key: 'key', qty: 2, rate: 10000}];
    try {
      vi.mocked(syncOrder).mockRejectedValueOnce(Object.assign(new Error('[POS-AUTH-REQUIRED]'), {
        pos_auth_challenge: {claim: {}},
      }));
      render(<OrderPanel />);
      fireEvent.click(screen.getByRole('button', {name: /^Send$/}));
      fireEvent.click(await screen.findByText('Approve reduction'));
      await waitFor(() => expect(syncOrder).toHaveBeenCalledTimes(2));
      const retry = vi.mocked(syncOrder).mock.calls[1][0];
      expect(JSON.parse(retry.approval_token!)).toMatchObject({action: 'sync_order_void_sent_item',
        lines: [{item_code: 'RICE', reservation_line_key: 'key', from_qty: 2, to_qty: 1}], amount: 10000});
      expect(retry.void_reason).toBe('Guest declined');
    } finally { posState.originalSentItems = []; }
  });

  it('resubmits a manager reason challenge with void_reason', async () => {
    posState.orderId = 'CHECK';
    posState.isUpdatingOrder = true;
    vi.mocked(syncOrder).mockRejectedValueOnce(new Error('[POS-AUTH-REASON] Reason required'));
    render(<OrderPanel />);
    fireEvent.click(screen.getByRole('button', {name: /^Send$/}));
    const reason = await screen.findByLabelText('Void reason');
    fireEvent.change(reason, {target: {value: 'Guest declined'}});
    fireEvent.click(screen.getByRole('button', {name: 'Apply reason'}));
    await waitFor(() => expect(syncOrder).toHaveBeenLastCalledWith(expect.objectContaining({void_reason: 'Guest declined'})));
  });

  it('keeps Order details collapsed by default when cart has items so items stay prominently visible, and expands on 1 tap', () => {
    render(<OrderPanel />);

    const toggle = screen.getByTestId('order-details-toggle');
    expect(toggle).toHaveAttribute('aria-expanded', 'false');
    expect(toggle).toHaveTextContent(/Dine In/);
    expect(toggle).toHaveTextContent(/T-01/);
    expect(toggle).toHaveTextContent(/1/);
    expect(toggle).toHaveTextContent(/Tankhill Inn By SEB Walk-in Guest/);

    // Setup forms are collapsed behind Order details while ringing items
    expect(screen.queryByTestId('order-type-select-mock')).not.toBeInTheDocument();
    expect(screen.queryByTestId('customer-select-mock')).not.toBeInTheDocument();

    // Cart items container guarantees non-zero scrolling space
    const itemsList = screen.getByTestId('order-items-list');
    expect(itemsList.className).toMatch(/\bflex-1\b/);
    expect(itemsList.className).toMatch(/\bmin-h-\[220px\]|\bmin-h-52|\bmin-h-56/);
    expect(within(itemsList).getByRole('heading', { name: 'White Rice' })).toBeInTheDocument();

    // Expanding Order details reveals all SAP/Oracle setup controls in 1 tap
    fireEvent.click(toggle);
    expect(toggle).toHaveAttribute('aria-expanded', 'true');
    expect(screen.getByTestId('order-type-select-mock')).toBeInTheDocument();
    expect(screen.getByTestId('customer-select-mock')).toBeInTheDocument();
    expect(document.querySelector('input[name="guest_label"]')).toBeInTheDocument();
  });

  it('does not strike through VAT-inclusive item prices while preserving real promo/discount strikethrough', async () => {
    const { rerender } = render(<OrderPanel />);

    const itemsList = screen.getByTestId('order-items-list');
    await waitFor(() => {
      expect(previewOrderTotals).toHaveBeenCalled();
    });
    expect(within(itemsList).getByText(/10,000/)).toBeInTheDocument();
    expect(itemsList.querySelector('.line-through')).toBeNull();

    // Genuine promotional discount still shows struck-through original price
    posState.activeOrders = [
      {
        id: 'COCKTAIL',
        item: 'COCKTAIL',
        uniqueId: 'ROW-2',
        name: 'House Cocktail',
        course: 'Cocktails',
        price: 20000,
        quantity: 1,
      },
    ];
    vi.mocked(previewOrderTotals).mockResolvedValue({
      subtotal: 16000,
      net_total: 13559,
      discount_amount: 0,
      grand_total: 16000,
      rounded_total: 16000,
      tax_rows: [{ description: 'VAT 18% Inclusive', tax_amount: 2441 }],
      item_taxes: [{ item_code: 'COCKTAIL', rate: 16000, net_amount: 13559, tax_amount: 2441 }],
      efris_warnings: [],
    } as any);
    rerender(<OrderPanel />);

    await waitFor(() => {
      expect(itemsList.querySelector('.line-through')).not.toBeNull();
    });
    expect(itemsList.querySelector('.line-through')?.textContent).toMatch(/20,000/);
    expect(within(itemsList).getByText(/16,000/)).toBeInTheDocument();
  });

  it('moves per-line Course and Seat dropdowns behind a compact tap toggle without losing setLinePlacement', () => {
    render(<OrderPanel />);

    const itemsList = screen.getByTestId('order-items-list');
    // No inline <select> cramping the cart item row by default
    expect(within(itemsList).queryByRole('combobox', { name: /Course/i })).not.toBeInTheDocument();

    const placementToggle = screen.getByTestId('line-placement-toggle-ROW-1');
    expect(placementToggle).toHaveAttribute('aria-expanded', 'false');
    fireEvent.click(placementToggle);
    expect(placementToggle).toHaveAttribute('aria-expanded', 'true');

    const courseSelect = within(itemsList).getByRole('combobox', { name: /Course/i });
    fireEvent.change(courseSelect, { target: { value: 'Mains' } });
    expect(posState.setLinePlacement).toHaveBeenCalledWith('ROW-1', { courseOverride: 'Mains' });
  });

  it('keeps tax breakdown collapsed behind a single compact toggle and hides zero Discount/Service Charge clutter until expanded', async () => {
    render(<OrderPanel />);

    const footer = screen.getByTestId('order-tax-preview-footer');
    await waitFor(() => {
      expect(within(footer).getByTestId('mobile-summary-toggle')).toBeInTheDocument();
    });

    const summaryToggle = within(footer).getByTestId('mobile-summary-toggle');
    expect(summaryToggle).toHaveAttribute('aria-expanded', 'false');
    expect(summaryToggle.textContent).toMatch(/10,000/);
    expect(summaryToggle.textContent).toMatch(/VAT 18%/);
    // Zero Discount and zero Service Charge stay hidden when collapsed
    expect(within(footer).queryByText(/-UGX 0/)).not.toBeInTheDocument();

    // Expanding shows full breakdown on demand
    fireEvent.click(summaryToggle);
    expect(summaryToggle).toHaveAttribute('aria-expanded', 'true');
    expect(within(footer).getByText('Discount')).toBeInTheDocument();
    expect(within(footer).getByText('Service Charge')).toBeInTheDocument();
  });

  it('keeps pos/index.html AGPL footer inside #root so the POS shell never exceeds 100vh', () => {
    const html = readFileSync(resolve(__dirname, '../index.html'), 'utf8');
    // Must not render a sibling <footer> after <div id="root"></div>
    expect(html).not.toMatch(/<div id="root"><\/div>\s*<footer/i);
    expect(html).toMatch(/<div id="root">[\s\S]*<footer[\s\S]*AGPL-3\.0[\s\S]*<\/footer>[\s\S]*<\/div>/i);
    expect(html).toContain('brand_source_url');
  });

  it('merges PLU onto the single filter toolbar row outside overflow-y-hidden and removes the extra 28px header status strip', () => {
    const { container: headerContainer } = render(
      <MemoryRouter initialEntries={['/register']}>
        <Header />
      </MemoryRouter>,
    );
    expect(headerContainer.querySelector('[data-testid="pos-status-strip"]')).toBeNull();

    render(<POS />);
    const toolbar = screen.getByTestId('register-toolbar');
    const pluBtn = within(toolbar).getByRole('button', { name: /^PLU/i });
    const allBtn = within(toolbar).getByRole('button', { name: 'All' });
    // Both PLU and All live inside the same single toolbar container, and PLU is not clipped by overflow-y-hidden
    expect(toolbar.contains(pluBtn)).toBe(true);
    expect(toolbar.contains(allBtn)).toBe(true);
    expect(pluBtn.closest('.overflow-y-hidden')).toBeNull();
  });

  it('gives desktop OrderPanel a scroll fallback and coordinates drawers so Send cannot be clipped on short registers', async () => {
    render(<OrderPanel />);
    const panel = screen.getByTestId('order-panel');
    expect(panel.className).toMatch(/\blg:overflow-y-auto\b/);
    expect(panel.className).not.toMatch(/\blg:overflow-hidden\b/);

    await waitFor(() => expect(screen.getByTestId('mobile-summary-toggle')).toBeInTheDocument());
    const detailsToggle = screen.getByTestId('order-details-toggle');
    const summaryToggle = screen.getByTestId('mobile-summary-toggle');

    fireEvent.click(detailsToggle);
    expect(detailsToggle).toHaveAttribute('aria-expanded', 'true');
    fireEvent.click(summaryToggle);
    expect(summaryToggle).toHaveAttribute('aria-expanded', 'true');
    expect(detailsToggle).toHaveAttribute('aria-expanded', 'false');
  });

  it('portals the open PLU keypad to document.body with viewport height constraint so phone overflow-hidden never clips submit', () => {
    const { container } = render(
      <div className="overflow-hidden h-20">
        <PLUKeypad multiplier={1} onLookup={() => true} />
      </div>,
    );
    fireEvent.click(screen.getByRole('button', { name: /^PLU/i }));
    const pluInput = screen.getByRole('textbox', { name: /Item code/i });
    const popover = pluInput.parentElement!;
    expect(container.contains(popover)).toBe(false);
    expect(document.body.contains(popover)).toBe(true);
    expect(popover.className).toMatch(/\boverflow-y-auto\b/);
  });

  it('keeps serving period and tax status accessible at 1024px and via a compact header status control on narrower viewports', () => {
    posState.activeServingPeriod = { period_name: 'Happy Hour', start_time: '16:00', end_time: '19:00' };
    posState.activeTaxSummary = { label: 'VAT 18% Inclusive - THI' };
    render(
      <MemoryRouter initialEntries={['/register']}>
        <Header />
      </MemoryRouter>,
    );
    const periodBadge = screen.getByTestId('status-serving-period');
    const taxBadge = screen.getByTestId('status-tax-badge');
    expect(periodBadge.className).toMatch(/\blg:inline-flex\b/);
    expect(taxBadge.className).toMatch(/\blg:inline-flex\b/);

    const compactStatusBtn = screen.getByTestId('header-status-toggle');
    expect(compactStatusBtn).toHaveAttribute('aria-expanded', 'false');
    fireEvent.click(compactStatusBtn);
    expect(compactStatusBtn).toHaveAttribute('aria-expanded', 'true');
    expect(screen.getByTestId('header-status-popover')).toHaveTextContent(/Happy Hour.*VAT 18% Inclusive - THI/s);
  });

  it('keeps zero-amount server service-charge rows inside the expanded breakdown and preserves override access', async () => {
    posState.orderId = 'POS-INV-001';
    posState.isUpdatingOrder = true;
    vi.mocked(previewOrderTotals).mockResolvedValue({
      subtotal: 10000,
      net_total: 8475,
      discount_amount: 0,
      grand_total: 10000,
      rounded_total: 10000,
      tax_rows: [
        { description: 'Service Charge 10%', tax_amount: 0, is_service_charge: true },
        { description: 'VAT 18% Inclusive', tax_amount: 1525 },
      ],
      item_taxes: [{ item_code: 'RICE', rate: 10000, net_amount: 8475, tax_amount: 1525 }],
      efris_warnings: [],
    } as any);

    render(<OrderPanel />);
    const footer = screen.getByTestId('order-tax-preview-footer');
    await waitFor(() => expect(within(footer).getByTestId('mobile-summary-toggle')).toBeInTheDocument());

    expect(within(footer).queryByTestId('order-panel-sc-row')).not.toBeInTheDocument();

    fireEvent.click(within(footer).getByTestId('mobile-summary-toggle'));
    const scRow = within(footer).getByTestId('order-panel-sc-row');
    expect(within(scRow).getByRole('button', { name: /Service Charge 10%/i })).toBeInTheDocument();
  });

  it('rounds base and effective totals to currency precision so 3 * 0.10 in USD does not show a false strikethrough', async () => {
    posState.currency = 'USD';
    posState.posProfile = { ...posState.posProfile, currency: 'USD' };
    posState.activeOrders = [
      { id: 'MINT', item: 'MINT', uniqueId: 'ROW-USD', name: 'Mint', course: 'Sides', price: 0.1, quantity: 3 },
    ];
    vi.mocked(previewOrderTotals).mockResolvedValue({
      subtotal: 0.3,
      net_total: 0.3,
      discount_amount: 0,
      grand_total: 0.3,
      rounded_total: 0.3,
      tax_rows: [],
      item_taxes: [{ item_code: 'MINT', rate: 0.1, net_amount: 0.3, tax_amount: 0 }],
      efris_warnings: [],
    } as any);

    render(<OrderPanel />);
    const itemsList = screen.getByTestId('order-items-list');
    await waitFor(() => expect(previewOrderTotals).toHaveBeenCalled());
    expect(itemsList.querySelector('.line-through')).toBeNull();
  });

  it('preserves AGPL-3.0 Source attribution inside both Cashier Footer and CaptainRouteGuard shells', () => {
    (window as { brand_source_url?: string }).brand_source_url = 'https://example.org/source';
    try {
      const { container } = render(
        <MemoryRouter initialEntries={['/register']}>
          <Footer />
        </MemoryRouter>,
      );
      expect(container.textContent).toContain('AGPL-3.0');
      expect(container.querySelector('a[href="https://example.org/source"]')).not.toBeNull();
    } finally {
      delete (window as { brand_source_url?: string }).brand_source_url;
    }

    const captainGuardSrc = readFileSync(
      resolve(__dirname, '../src/captain/components/CaptainRouteGuard.tsx'),
      'utf8',
    );
    expect(captainGuardSrc).toContain('AgplAttribution');
  });

  it('clamps the compact header status popover inside 320px phone viewports', () => {
    posState.activeServingPeriod = { period_name: 'Happy Hour', start_time: '16:00', end_time: '19:00' };
    posState.activeTaxSummary = { label: 'VAT 18% Inclusive - THI' };
    render(
      <MemoryRouter initialEntries={['/register']}>
        <Header />
      </MemoryRouter>,
    );
    fireEvent.click(screen.getByTestId('header-status-toggle'));
    const popover = screen.getByTestId('header-status-popover');
    expect(popover.className).toMatch(/\bfixed\b/);
    expect(popover.className).toMatch(/\binset-x-2\b/);
    expect(popover.className).toMatch(/max-w-\[calc\(100vw-1rem\)\]/);
    const spans = popover.querySelectorAll('span');
    expect(spans.length).toBe(2);
    for (const span of spans) {
      expect(span.className).toContain('min-w-0');
      expect(span.className).toContain('[overflow-wrap:anywhere]');
    }

    // Header right-action group and account button must shrink cleanly at 320px with business date visible
    const toggle = screen.getByTestId('header-status-toggle');
    const rightGroup = toggle.parentElement?.parentElement as HTMLElement;
    expect(rightGroup.className).toContain('min-w-0');
    expect(rightGroup.className).not.toMatch(/\bshrink-0\b/);
    const userButton = screen.getByRole('button', { name: /Paul Mwanje/i });
    expect(userButton.className).toContain('min-w-0');
    const userLabel = within(userButton).getByText('Paul Mwanje');
    expect(userLabel.className).toContain('sr-only');
    expect(userLabel.className).toContain('sm:not-sr-only');
  });

  it('constrains the portaled PLU keypad maxHeight from its computed top on short landscape phones and closes it when checkDetail opens', () => {
    const origHeight = window.innerHeight;
    Object.defineProperty(window, 'innerHeight', { configurable: true, value: 375 });
    try {
      const { rerender } = render(<POS />);
      fireEvent.click(screen.getByRole('button', { name: /^PLU/i }));
      const pluInput = screen.getByRole('textbox', { name: /Item code/i });
      const popover = pluInput.parentElement as HTMLElement;
      const topPx = Number.parseFloat(popover.style.top || '0');
      const maxH = Number.parseFloat(popover.style.maxHeight || '0');
      expect(maxH).toBeGreaterThan(0);
      expect(topPx + maxH).toBeLessThanOrEqual(375);

      // Opening cashier checkDetail must close/unmount the portaled PLU keypad
      rerender(<POS checkDetail={<div>Check Detail</div>} />);
      expect(screen.queryByRole('textbox', { name: /Item code/i })).not.toBeInTheDocument();
    } finally {
      Object.defineProperty(window, 'innerHeight', { configurable: true, value: origHeight });
    }
  });
});
