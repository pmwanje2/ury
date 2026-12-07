import { expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import CaptainOrder from "./CaptainOrder";


const round = vi.hoisted(() => ({ changed: true, reload: vi.fn(), refresh: vi.fn(), navigate: vi.fn() }));
const state = vi.hoisted(() => ({
  activeOrders: [{ id: "TEA", item: "TEA", uniqueId: "ROW-1", name: "Tea", price: 100, quantity: 1 }],
  posProfile: { name: "Till A", cashier: "Cashier", owner: "Owner" },
  selectedCustomer: { id: "Walk In", name: "Walk In" }, selectedRoom: "Dining", paymentModes: ["Cash"],
  orderComment: "", guestLabel: "", noOfPax: 2, lastModifiedTime: "2026-10-22 10:00:00",
  orderId: "INV", isUpdatingOrder: false, selectedOrderType: "Dine In",
  clearTableOrder: vi.fn(), setNoOfPax: vi.fn(), setSelectedItem: vi.fn(), removeFromOrder: vi.fn(),
  updateQuantity: vi.fn(), updateItemComment: vi.fn(), setGuestLabel: vi.fn(),
  setSelectedOrderType: vi.fn(), loadTableOrder: vi.fn(),
}));

vi.mock("../../store/pos-store", () => ({
  usePOSStore: () => ({ ...state, isOrderInteractionDisabled: () => false }),
}));
vi.mock("../../store/root-store", () => ({
  useRootStore: (select: (value: { user: { name: string } }) => unknown) => select({ user: { name: "waiter@example.com" } }),
}));
vi.mock("../hooks/useTableOrderContext", () => ({
  useTableOrderContext: () => ({
    context: { order: null, assignment: null, table: { is_take_away: 0 } },
    permissions: { view: true, modify: true, reduce_items: false, remove_items: false, reprint_kot: false,
      transfer_table: false, transfer_captain: false, print_bill: true, split_bill: false },
    isContextLoading: false, contextError: null, isOrderReady: true,
    alreadyOrderedLines: [], newOrChangedLines: round.changed ? [{ ...state.activeOrders[0], baseQty: 0, curQty: 1, delta: 1 }] : [],
    reloadOrder: round.reload, refetchContext: round.refresh, reductionPendingLines: [],
  }),
}));
vi.mock("react-router-dom", () => ({ useNavigate: () => round.navigate, useParams: () => ({ table: "T-1" }) }));
vi.mock("../../lib/order-api", () => ({
  syncOrder: vi.fn(), reprintKot: vi.fn(), tableTransfer: vi.fn(), captainTransfer: vi.fn(),
  reduceOrderItemQty: vi.fn(), isOrderTypeNotAllowedError: () => false, isLastItemCannotBeRemovedError: () => false,
}));
vi.mock("../../lib/pos-opening-api", () => ({ parseFrappeError: (_e: unknown, fallback: string) => fallback }));
vi.mock("../../lib/print", () => ({ printOrder: vi.fn() }));
vi.mock("../../lib/invoice-api", () => ({ resolvePrintFormat: vi.fn(() => "default") }));
vi.mock("../../lib/table-api", () => ({ getVacantTablesForBranch: vi.fn() }));
vi.mock("@ury/ui", async (original) => ({
  ...await original<typeof import("@ury/ui")>(),
  Button: ({ children, ...props }: any) => <button {...props}>{children}</button>,
  Spinner: ({ message }: any) => <div>{message}</div>,
  ConfirmDialog: () => null,
  cn: (...args: any[]) => args.filter(Boolean).join(" "),
  showToast: { error: vi.fn(), success: vi.fn() },
}));
vi.mock("@ury/core", () => ({ call: {get: vi.fn()}, formatCurrency: (amount: number) => `UGX ${amount}` }));
vi.mock("../components/CaptainMenu", () => ({ default: () => null }));
vi.mock("../components/CaptainOrderLine", () => ({ default: () => null }));
vi.mock("../components/CaptainActionsMenu", () => ({ default: ({onPrintBill}: any) => <button onClick={onPrintBill}>Print now</button> }));
vi.mock("../../components/ProductDialog", () => ({ default: () => null }));
vi.mock("../../components/CommentDialog", () => ({ default: () => null }));
vi.mock("../../components/TableTransferDialog", () => ({ default: () => null }));
vi.mock("../../components/CaptainTransferDialog", () => ({ default: () => null }));
vi.mock("../../components/CustomerSelect", () => ({ CustomerSelect: () => null }));

import { call } from '@ury/core';
import { printOrder } from '../../lib/print';
vi.mock('../../components/ManagerApproval', () => ({default: ({open, approverMode, onApproved, onCancel}: any) => open ? <div role="dialog">
  <button onClick={() => onApproved(approverMode === 'self' ? {reason:'REPRINT-GUEST'} : {reason:'REPRINT-GUEST', token:'signed'})}>{approverMode}</button>
  <button onClick={onCancel}>Cancel print</button></div> : null}));
const first = {printed:false, next_print_number:1, is_reprint:false, requires_reason:false, approval:'none', reasons:[]};
const repeat = {...first, printed:true, next_print_number:2, is_reprint:true, requires_reason:true, approval:'self'};

it.each(['first','repeat','race','cancel'])('guards CaptainOrder printing for %s', async scenario => {
  vi.clearAllMocks();
  const print = vi.mocked(printOrder).mockResolvedValue('network');
  if (scenario === 'race') print.mockRejectedValueOnce(new Error('[POS-REASON-REQUIRED]'));
  vi.mocked(call.get).mockImplementation(async () => ({message:
    scenario === 'first' || (scenario === 'race' && !print.mock.calls.length) ? first : repeat}));
  render(<CaptainOrder />);
  fireEvent.click(await screen.findByText('Print now'));
  if (scenario !== 'first') {
    const approve = await screen.findByRole('button',{name:'self'});
    expect(print).toHaveBeenCalledTimes(scenario === 'race' ? 1 : 0);
    fireEvent.click(scenario === 'cancel' ? screen.getByText('Cancel print') : approve);
    if (scenario === 'cancel') {
      await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
      expect(print).not.toHaveBeenCalled();
      return;
    }
  }
  await waitFor(() => expect(print).toHaveBeenCalledTimes(scenario === 'race' ? 2 : 1));
  if (scenario !== 'first') expect(print.mock.lastCall?.[0].reason).toBe('REPRINT-GUEST');
  expect(call.get).toHaveBeenCalledWith('ury.ury_pos.floor_actions.bill_print_state', expect.objectContaining({invoice:'INV'}));
});
