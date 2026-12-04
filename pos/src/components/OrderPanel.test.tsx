import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import OrderPanel from "./OrderPanel";

const currentCheck = vi.hoisted(() => ({ id: null as string | null }));
vi.mock("../store/pos-store", () => ({
  usePOSStore: () => ({
    activeOrders: [],
    removeFromOrder: vi.fn(),
    updateQuantity: vi.fn(),
    clearOrder: vi.fn(),
    setSelectedItem: vi.fn(),
    orderLoading: false,
    isOrderInteractionDisabled: () => false,
    isUpdatingOrder: false,
    posProfile: { name: "prof1", cashier: "c1", owner: "o1" },
    selectedOrderType: "Dine In",
    selectedTable: "Table-1",
    selectedRoom: "Main",
    selectedCustomer: { name: "cust1" },
    selectedAggregator: null,
    resetOrderState: vi.fn(),
    paymentModes: ["Cash"],
    orderId: currentCheck.id,
    orderComment: "",
    setOrderComment: vi.fn(),
    noOfPax: 2,
    setNoOfPax: vi.fn(),
    lastModifiedTime: null,
  }),
}));

vi.mock("../store/root-store", () => ({
  useRootStore: () => ({
    user: { name: "user1" },
  }),
}));

vi.mock("../lib/order-api", () => ({
  syncOrder: vi.fn(),
}));

vi.mock("@ury/ui", () => ({
  Button: ({ children, ...props }: any) => <button {...props}>{children}</button>,
  Spinner: ({ message }: any) => <div>{message}</div>,
  showToast: { success: vi.fn(), error: vi.fn() },
}));

vi.mock("@ury/core", () => ({
  formatCurrency: () => "amount",
  call: {get: vi.fn(async () => ({message:[{invoice:"INV-1",item_name:"Removed tea",void_type:"Item Void",qty_voided:1}]}))},
}));

vi.mock("./CustomerSelect", () => ({
  CustomerSelect: () => <div>Customer Select</div>,
}));

vi.mock("./OrderTypeSelect", () => ({
  default: () => <div>Order Type Select</div>,
}));

vi.mock("./ProductDialog", () => ({
  default: () => <div>Product Dialog</div>,
}));

vi.mock("./CommentDialog", () => ({
  default: () => <div>Comment Dialog</div>,
}));

vi.mock("../i18n", () => ({
  t: (key: string) => key,
}));

describe("OrderPanel", () => {
  it("renders empty cart when no orders", () => {
    render(<OrderPanel />);
    expect(screen.getByRole("button", { name: "checks.send" })).toBeDisabled();
    expect(screen.getByText("cart.empty_title")).toBeInTheDocument();
  });

  it("renders order type select inside Order details", () => {
    render(<OrderPanel />);
    fireEvent.click(screen.getByTestId("order-details-toggle"));
    expect(screen.getByText("Order Type Select")).toBeInTheDocument();
  });

  it("renders customer select inside Order details", () => {
    render(<OrderPanel />);
    fireEvent.click(screen.getByTestId("order-details-toggle"));
    expect(screen.getByText("Customer Select")).toBeInTheDocument();
  });

  it("displays pax counter in Order details", () => {
    render(<OrderPanel />);
    fireEvent.click(screen.getByTestId("order-details-toggle"));
    expect(screen.getByText("cart.pax")).toBeInTheDocument();
  });
});

it("keeps the saved check's voided items collapsed initially", async () => {
  currentCheck.id = "INV-1";
  try {
    const {container} = render(<OrderPanel />);
    const line = await screen.findByText("Removed tea");
    expect(container.contains(line)).toBe(true);
    expect(line.closest("details")).not.toHaveAttribute("open");
  } finally {currentCheck.id = null;}
});
