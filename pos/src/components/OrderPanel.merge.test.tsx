import { beforeEach, afterEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, within } from '@testing-library/react';
import { call } from '@ury/core';
import OrderPanel from './OrderPanel';
import { previewOrderTotals } from '../lib/order-api';

// Round-aware consolidation in the register cart: `+` grows a mergeable sent
// line in place, `-` freely corrects only the unsent delta above the sent
// floor, and the sent floor itself stays behind Void + Manager PIN.

const posState = vi.hoisted(() => ({
  activeOrders: [] as any[],
  categories: [],
  categoriesDerived: true,
  posProfile: { name: 'Tankhill Grill Room POS', branch: 'Tankhill', currency: 'UGX' } as any,
  latestShift: undefined,
  currency: 'UGX',
  selectedOrderType: 'Dine In',
  selectedTable: 'T-01',
  selectedRoom: 'Grill Room',
  tableOrder: null,
  editCustomer: null,
  selectedCustomer: { id: 'Walk-in', name: 'Walk-in Guest' },
  selectedAggregator: null,
  isUpdatingOrder: true,
  orderId: 'CHECK' as string | null,
  originalSentItems: [] as any[],
  pendingErrorCorrects: [],
  lastModifiedTime: null,
  orderComment: '',
  guestLabel: '',
  activeSeat: 0,
  seatNames: {} as Record<number, string>,
  dirtySeatNames: {} as Record<number, string>,
  noOfPax: 1,
  paymentModes: ['Cash'],
  orderLoading: false,
  setActiveSeat: vi.fn(),
  setSeatName: vi.fn(),
  setLinePlacement: vi.fn(),
  resetOrderState: vi.fn(),
  setNoOfPax: vi.fn(),
  removeFromOrder: vi.fn(),
  updateQuantity: vi.fn(),
  setSelectedItem: vi.fn(),
  addConfiguredItems: vi.fn(),
  setOrderComment: vi.fn(),
  setGuestLabel: vi.fn(),
  isOrderInteractionDisabled: () => false,
}));

vi.mock('../store/pos-store', () => ({ usePOSStore: () => posState }));
vi.mock('../store/root-store', () => ({
  useRootStore: (selector?: (s: any) => any) => {
    const rootState = { user: { name: 'waiter@example.com', full_name: 'Waiter', roles: ['URY Captain'] } };
    return typeof selector === 'function' ? selector(rootState) : rootState;
  },
}));
vi.mock('../lib/order-api', () => ({
  syncOrder: vi.fn(async () => ({ message: { name: 'CHECK' } })),
  previewOrderTotals: vi.fn(),
}));
vi.mock('../lib/kot-status-api', () => ({ getOrderKotStatus: vi.fn(async () => ({ items: {} })) }));
vi.mock('./CustomerSelect', () => ({ CustomerSelect: () => null }));
vi.mock('./OrderTypeSelect', () => ({ default: () => null }));
vi.mock('./ProductDialog', () => ({ default: () => null }));
vi.mock('./CommentDialog', () => ({ default: () => null }));
vi.mock('./HoldFireControls', () => ({ HoldFireControls: () => null }));
vi.mock('./ManagerApproval', () => ({ default: () => <div role="dialog">Manager approval</div> }));

const juice = (quantity: number, extra: Record<string, unknown> = {}) => ({
  id: 'WJ', item: 'WJ', name: 'Watermelon juice', price: 8000, quantity, course: 'Drinks',
  courseOverride: 'Drinks', seatNo: 0, comment: '', uniqueId: 'ROW-1', invoiceItemName: 'ROW-1',
  reservationLineKey: 'K1', ury_held: 0, lineRole: 'Standard', isModifier: false, ...extra,
});

function seed(row: Record<string, unknown>, sentQty: number, mode?: string) {
  posState.activeOrders = [row];
  posState.originalSentItems = [{
    invoice_item_name: 'ROW-1', item_code: 'WJ', item_name: 'Watermelon juice', reservation_line_key: 'K1',
    qty: sentQty, rate: 8000, comment: '', ury_held: 0,
  }];
  posState.posProfile = { name: 'Tankhill Grill Room POS', branch: 'Tankhill', currency: 'UGX',
    ...(mode ? { item_consolidation_mode: mode } : {}) };
}

const list = () => within(screen.getByTestId('order-items-list'));

beforeEach(() => {
  vi.clearAllMocks();
  vi.spyOn(navigator, 'onLine', 'get').mockReturnValue(true);
  vi.spyOn(call, 'get').mockResolvedValue({ message: [] });
  vi.mocked(previewOrderTotals).mockResolvedValue({
    subtotal: 0, net_total: 0, discount_amount: 0, grand_total: 0, rounded_total: 0,
    tax_rows: [], item_taxes: [], efris_warnings: [],
  } as any);
});
afterEach(() => { vi.restoreAllMocks(); });

describe('OrderPanel round-aware consolidation', () => {
  it('grows a mergeable sent line in place on +', () => {
    seed(juice(2), 2);
    render(<OrderPanel />);
    fireEvent.click(list().getByRole('button', { name: '+' }));
    expect(posState.updateQuantity).toHaveBeenCalledWith('ROW-1', 3);
    expect(posState.addConfiguredItems).not.toHaveBeenCalled();
  });

  it.each([
    ['a discounted line', juice(2, { discount_percentage: 10 }), undefined],
    ['a comped line', juice(2, { custom_is_complimentary: 1 }), undefined],
    ['a shared split line', juice(2, { custom_kitchen_anchor: 'ROW-A' }), undefined],
    ['a line with a scheduled fire time', juice(2, { fireAt: '2026-12-21 20:00:00' }), undefined],
    ['Separate Per Round', juice(2), 'Separate Per Round'],
    ['Unfired Only', juice(2), 'Unfired Only'],
  ])('repeats %s into a new unsent line on +', (_label, row, mode) => {
    seed(row, 2, mode);
    render(<OrderPanel />);
    fireEvent.click(list().getByRole('button', { name: '+' }));
    expect(posState.updateQuantity).not.toHaveBeenCalled();
    expect(posState.addConfiguredItems).toHaveBeenCalledWith(
      expect.objectContaining({ id: 'WJ', quantity: 1, invoiceItemName: undefined, reservationLineKey: undefined }),
      [],
    );
  });

  it('repeats into a new unsent line while offline (append=1 never names a sent row)', () => {
    vi.spyOn(navigator, 'onLine', 'get').mockReturnValue(false);
    seed(juice(2), 2);
    render(<OrderPanel />);
    fireEvent.click(list().getByRole('button', { name: '+' }));
    expect(posState.updateQuantity).not.toHaveBeenCalled();
    expect(posState.addConfiguredItems).toHaveBeenCalled();
  });

  it('shows the sent/new split and corrects the unsent delta with - and no Manager PIN', () => {
    seed(juice(3), 2);
    const { rerender } = render(<OrderPanel />);
    expect(list().getByText('2 sent · +1 new')).toBeVisible();
    fireEvent.click(list().getByRole('button', { name: '-' }));
    expect(posState.updateQuantity).toHaveBeenCalledWith('ROW-1', 2);
    expect(posState.removeFromOrder).not.toHaveBeenCalled();
    expect(screen.queryByRole('dialog')).toBeNull();

    seed(juice(2), 2);
    rerender(<OrderPanel />);
    expect(list().queryByRole('button', { name: '-' })).toBeNull();
    expect(list().queryByText(/sent · \+/)).toBeNull();
    expect(list().getByRole('button', { name: 'Void…' })).toBeVisible();
  });

  it('counts delta units as unsent: Send enables and Discard unsent returns the line to its sent floor', () => {
    seed(juice(3), 2);
    render(<OrderPanel />);
    expect(screen.getByRole('button', { name: 'Send' })).toBeEnabled();
    fireEvent.click(list().getByRole('button', { name: 'Discard unsent' }));
    expect(posState.updateQuantity).toHaveBeenCalledWith('ROW-1', 2);
    expect(posState.removeFromOrder).not.toHaveBeenCalled();
  });

  it('keeps comment and placement locked on a sent line that carries new units', () => {
    seed(juice(3), 2);
    render(<OrderPanel />);
    expect(list().queryByTitle('Edit item')).toBeNull();
    expect(screen.queryByTestId('line-placement-toggle-ROW-1')).toBeNull();
  });
});
