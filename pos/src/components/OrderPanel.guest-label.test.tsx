import { beforeEach, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { showToast } from "@ury/ui";
import type { ManagerApprovalProps } from "./ManagerApproval";
import OrderPanel from "./OrderPanel";
import { syncOrder } from "../lib/order-api";

// Ported from the fork (order-guest-label.test.tsx, M03): a short guest label
// (Susan, Seat 2) on the cart, sent with sync_order so it reaches the kitchen
// ticket, with no Customer master. An existing order always sends its label,
// so clearing the box clears it on the server.

const state = vi.hoisted(() => ({
  activeOrders: [{ id: "SOUP", item: "SOUP", uniqueId: "ROW-1", name: "Soup", price: 18000, quantity: 1 }],
  posProfile: { name: "Till A", cashier: "Cashier", owner: "Owner" },
  selectedOrderType: "Take Away", selectedTable: null, selectedRoom: "Dining",
  selectedCustomer: { id: "Walk-in", name: "Walk-in" }, selectedAggregator: null,
  isUpdatingOrder: false, orderId: null as string | null, lastModifiedTime: null,
  orderComment: "", guestLabel: "", noOfPax: 1, paymentModes: ["Cash"], orderLoading: false,
  resetOrderState: vi.fn(), clearOrder: vi.fn(), setNoOfPax: vi.fn(), removeFromOrder: vi.fn(),
  updateQuantity: vi.fn(), setSelectedItem: vi.fn(), setOrderComment: vi.fn(), setGuestLabel: vi.fn(),
}));

vi.mock("../store/pos-store", () => ({
  usePOSStore: () => ({ ...state, isOrderInteractionDisabled: () => false }),
}));
vi.mock("../store/root-store", () => ({
  useRootStore: (select: (value: { user: { name: string } }) => unknown) => select({ user: { name: "waiter@example.com" } }),
}));
vi.mock("../lib/order-api", () => ({ syncOrder: vi.fn() }));
vi.mock("../lib/kot-status-api", () => ({ getOrderKotStatus: vi.fn(async () => ({ items: {} })) }));
vi.mock("../lib/cart-capacity", () => ({
  useCartAvailability: () => ({ availabilityByItem: {} }),
  cartQtyForItem: () => 0,
  remainingHeadroom: () => undefined,
}));
vi.mock("@ury/ui", () => ({
  Button: ({ children, ...props }: any) => <button {...props}>{children}</button>,
  Badge: ({ children }: any) => <span>{children}</span>,
  Spinner: ({ message }: any) => <div>{message}</div>,
  cn: (...args: any[]) => args.filter(Boolean).join(" "),
  showToast: { success: vi.fn(), error: vi.fn() },
}));
vi.mock("@ury/core", () => ({
  formatCurrency: (amount: number) => `UGX ${amount}`,
  parseFrappeError: (_error: unknown, fallback: string) => fallback,
}));
vi.mock("./CustomerSelect", () => ({ CustomerSelect: () => null }));
vi.mock("./ProductDialog", () => ({ default: () => null }));
vi.mock("./OrderTypeSelect", () => ({ default: () => null }));
vi.mock("./CommentDialog", () => ({ default: () => null }));

beforeEach(() => {
  vi.clearAllMocks();
  Object.assign(state, { guestLabel: "", isUpdatingOrder: false, orderId: null });
  vi.mocked(syncOrder).mockResolvedValue({ message: { name: "INV-1" } } as never);
});

const box = () => document.querySelector<HTMLInputElement>('input[name="guest_label"]');

async function submit() {
  render(<OrderPanel />);
  const button = screen.getByRole("button", {name:"Send"});
  fireEvent.click(button);
  await waitFor(() => expect(syncOrder).toHaveBeenCalled());
  return vi.mocked(syncOrder).mock.calls[0][0] as unknown as Record<string, unknown>;
}

it("the cart has a short guest label box bound to the store", () => {
  render(<OrderPanel />);
  fireEvent.click(screen.getByTestId("order-details-toggle"));
  expect(box()).not.toBeNull();
  expect(box()!.maxLength).toBe(40);
  fireEvent.change(box()!, { target: { value: "David" } });
  expect(state.setGuestLabel).toHaveBeenCalledWith("David");
});

it("sends the trimmed guest label with a new order, keeping the customer", async () => {
  state.guestLabel = "  Susan ";
  const payload = await submit();
  expect(payload).toEqual(expect.objectContaining({ guest_label: "Susan", customer: "Walk-in" }));
});

it("a new order without a label sends none", async () => {
  const payload = await submit();
  expect(payload).not.toHaveProperty("guest_label");
});

it("clearing the label on an existing order sends it blank so the server clears it", async () => {
  Object.assign(state, { guestLabel: "", isUpdatingOrder: true, orderId: "INV-1" });
  const payload = await submit();
  expect(payload).toEqual(expect.objectContaining({ invoice: "INV-1", guest_label: "" }));
});

it("shows the check guest field before adding items and names the selected seat", () => {
  const previous = state.activeOrders;
  const setSeatName = vi.fn();
  Object.assign(state, {
    activeOrders: [], selectedOrderType: "Dine In", activeSeat: 1, setActiveSeat: vi.fn(),
    seatNames: { 1: "Grace" }, setSeatName,
  });
  try {
    render(<OrderPanel />);
    fireEvent.click(screen.getByTestId("order-details-toggle"));
    expect(box()).toBeVisible();
    const pill = screen.getByRole("button", { name: "S1 · Grace" });
    expect(box()!.compareDocumentPosition(pill) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    fireEvent.click(screen.getByTestId("seat-name-toggle"));
    fireEvent.change(screen.getByDisplayValue("Grace"), { target: { value: "Jo" } });
    expect(setSeatName).toHaveBeenCalledWith(1, "Jo");
  } finally {
    Object.assign(state, { activeOrders: previous, selectedOrderType: 'Take Away', activeSeat: 0,
      seatNames: {}, setSeatName: undefined, setActiveSeat: undefined });
  }
});

it("shows an unoccupied named seat immediately when reopening a dine-in check", () => {
  const previous = { ...state };
  Object.assign(state, {
    selectedOrderType: "Dine In", isUpdatingOrder: true, orderId: "INV-1", noOfPax: 2,
    seatNames: { 5: "Ada" }, setActiveSeat: vi.fn(),
    activeOrders: [1, 2].map((seatNo) => ({ ...previous.activeOrders[0], uniqueId: `ROW-${seatNo}`, seatNo })),
  });
  try {
    render(<OrderPanel />);
    expect(screen.getByRole("button", { name: "S4" })).toBeVisible();
    expect(screen.getByRole("button", { name: "S5 · Ada" })).toBeVisible();
  } finally {
    Object.assign(state, { seatNames: {}, setActiveSeat: undefined, ...previous });
  }
});

it('blocks Send on a closed business date even with a dirty cart', () => {
  const saved = state.posProfile;
  try {
    state.posProfile = {...saved, ...{business_date_state: 'closed'}};
    render(<OrderPanel />);
    const send = screen.getByRole('button', {name: 'Send'});
    expect(send).toBeDisabled();
    fireEvent.click(send);
    expect(syncOrder).not.toHaveBeenCalled();
  } finally { state.posProfile = saved; }
});

const approval = vi.hoisted(() => vi.fn());
vi.mock('./ManagerApproval', () => ({
  default: (props: ManagerApprovalProps) => {
    approval(props);
    return <button onClick={() => props.onApproved({token: 'PIN', approverName: 'Manager', reason: 'Reason', note: 'Note'})}>Approve</button>;
  },
}));

it.each([
  ['pickup_other_check', {owner_waiter: 'Sam'}, 'pickup_approval_token', 'Sam'],
  ['order_type_change', {from_order_type: 'Delivery', to_order_type: 'Take Away'}, 'order_type_approval_token', 'Delivery → Take Away'],
  ['guest_count_change', {from_pax: 2, to_pax: 4}, 'guest_count_approval_token', '2 → 4'],
  ['reduce_sent_qty', {reductions: [{delta: -1}]}, 'approval_token', 'UGX 500'],
  ['void_sent_item', {lines: [{delta: -2}]}, 'approval_token', 'UGX 500'],
] as const)('uses the %s challenge on Orders → Edit', async (privilege, claim, token, summary) => {
  Object.assign(state, {isUpdatingOrder: true, orderId: 'INV-1'});
  vi.mocked(syncOrder).mockRejectedValueOnce(Object.assign(new Error('POS-AUTH-REQUIRED'), {
    pos_auth_challenge: {privilege, claim, amount: 500},
  }));
  await submit();
  expect(approval).toHaveBeenCalledWith(expect.objectContaining({privilege, claim, amount: 500,
    summaryLines: expect.arrayContaining([expect.stringContaining(summary)])}));
  fireEvent.click(screen.getByText('Approve'));
  await waitFor(() => expect(syncOrder).toHaveBeenCalledTimes(2));
  expect(vi.mocked(syncOrder).mock.calls[1][0]).toMatchObject({[token]: 'PIN'});
});

it('asks for a reload when neither the server nor the cart identifies a reduction', async () => {
  Object.assign(state, {isUpdatingOrder: true, orderId: 'INV-1'});
  vi.mocked(syncOrder).mockRejectedValueOnce(new Error('POS-AUTH-REQUIRED'));
  await submit();
  expect(showToast.error).toHaveBeenCalledWith(expect.stringMatching(/reload the order/i));
  expect(approval).not.toHaveBeenCalled();
});
