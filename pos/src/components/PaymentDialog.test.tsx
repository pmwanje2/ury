import '../test/confirmed-bill';
import { describe, expect, it, vi, beforeEach } from "vitest";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import PaymentDialog from "./PaymentDialog";
import { printOrder } from "../lib/print";
import { call } from "@ury/core";
import { showToast } from "@ury/ui";

const mockUsePOSStore = vi.fn();

vi.mock("../store/pos-store", () => ({
  usePOSStore: () => mockUsePOSStore(),
}));

vi.mock("../lib/print", () => ({
  printOrder: vi.fn().mockResolvedValue("qz"),
}));

vi.mock("@ury/core", () => ({
  formatCurrency: (amount: number) => `Rs. ${amount.toFixed(2)}`,
  parseFrappeError: vi.fn((err: any, fallback: string) => err?.message || fallback),
  call: {
    get: vi.fn(),
    post: vi.fn().mockResolvedValue({ ok: true }),
  },
}));

vi.mock("@ury/ui", () => ({
  Button: ({ children, ...props }: any) => <button {...props}>{children}</button>,
  Input: ({ ...props }: any) => <input {...props} />,
  Dialog: ({ children, open }: any) => open ? <div>{children}</div> : null,
  DialogContent: ({ children }: any) => <div data-testid="dialog-content">{children}</div>,
  showToast: {
    success: vi.fn(),
    error: vi.fn(),
  },
}));

vi.mock("../i18n", () => ({
  t: (key: string, params?: any) => {
    if (params) return `${key}: ${JSON.stringify(params)}`;
    return key;
  },
}));

describe("PaymentDialog", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockUsePOSStore.mockReturnValue({
      paymentModes: ["Cash", "Card"],
      fetchPaymentModes: vi.fn(),
      posProfile: { default_payment_mode: "Cash", enable_discount: 1, enable_payment_without_printing: 0 },
    });
  });

  it("blocks tender on a newly closed business date", async () => {
    vi.mocked(call.get).mockResolvedValueOnce({ message: { business_date_state: "closed" } });
    render(
      <PaymentDialog
        onClose={vi.fn()}
        grandTotal={1000}
        roundedTotal={1000}
        invoice="INV001"
        customer="CUST001"
        posProfile="POS001"
        table={null}
        cashier="user1"
        owner="user1"
        fetchOrders={vi.fn()}
        clearSelectedOrder={vi.fn()}
      />
    );
    
    expect(await screen.findByRole("alert")).toBeVisible();
    expect(call.get).toHaveBeenCalledWith("ury.ury_pos.api.get_shift_state", { pos_profile: "POS001" });
    expect(screen.getByRole("button", { name: /floor.close_carry/ })).toBeVisible();
  });

  it("renders payment dialog", () => {
    render(
      <PaymentDialog
        onClose={vi.fn()}
        grandTotal={1000}
        roundedTotal={1000}
        invoice="INV001"
        customer="CUST001"
        posProfile="POS001"
        table={null}
        cashier="user1"
        owner="user1"
        fetchOrders={vi.fn()}
        clearSelectedOrder={vi.fn()}
      />
    );
    
    expect(screen.getByTestId("dialog-content")).toBeInTheDocument();
  });

  it("displays order summary with subtotal", () => {
    render(
      <PaymentDialog
        onClose={vi.fn()}
        grandTotal={1000}
        roundedTotal={1000}
        invoice="INV001"
        customer="CUST001"
        posProfile="POS001"
        table={null}
        cashier="user1"
        owner="user1"
        fetchOrders={vi.fn()}
        clearSelectedOrder={vi.fn()}
      />
    );
    
    expect(screen.getByText(/payment.subtotal/)).toBeInTheDocument();
  });

  it("displays payment mode labels", () => {
    render(
      <PaymentDialog
        onClose={vi.fn()}
        grandTotal={1000}
        roundedTotal={1000}
        invoice="INV001"
        customer="CUST001"
        posProfile="POS001"
        table={null}
        cashier="user1"
        owner="user1"
        fetchOrders={vi.fn()}
        clearSelectedOrder={vi.fn()}
      />
    );
    
    expect(screen.getByText("Cash")).toBeInTheDocument();
    expect(screen.getByText("Card")).toBeInTheDocument();
  });

  it("renders pay button", () => {
    render(
      <PaymentDialog
        onClose={vi.fn()}
        grandTotal={1000}
        roundedTotal={1000}
        invoice="INV001"
        customer="CUST001"
        posProfile="POS001"
        table={null}
        cashier="user1"
        owner="user1"
        fetchOrders={vi.fn()}
        clearSelectedOrder={vi.fn()}
      />
    );
    
    const buttons = screen.getAllByRole("button");
    expect(buttons.length).toBeGreaterThan(0);
  });

  it("never renders a discount entry box in PaymentDialog (Simphony: discounts live on open check)", () => {
    render(
      <PaymentDialog
        onClose={vi.fn()}
        grandTotal={1000}
        roundedTotal={1000}
        invoice="INV001"
        customer="CUST001"
        posProfile="POS001"
        table={null}
        cashier="user1"
        owner="user1"
        fetchOrders={vi.fn()}
        clearSelectedOrder={vi.fn()}
      />
    );
    
    expect(screen.queryByText(/payment.apply_discount/)).not.toBeInTheDocument();
    expect(screen.queryByPlaceholderText(/payment.discount_placeholder/)).not.toBeInTheDocument();
  });

  it("displays an already-applied check discount read-only with its reason in Order Summary", () => {
    render(
      <PaymentDialog
        onClose={vi.fn()}
        grandTotal={900}
        roundedTotal={900}
        invoice="INV001"
        customer="CUST001"
        posProfile="POS001"
        table={null}
        cashier="user1"
        owner="user1"
        fetchOrders={vi.fn()}
        clearSelectedOrder={vi.fn()}
        discountPercentage={10}
        discountAmount={100}
        discountReason="Guest complaint"
        couponCode="LUNCH10"
      />
    );

    const summaryRow = screen.getByTestId("payment-discount-summary");
    expect(summaryRow).toHaveTextContent("Guest complaint");
    expect(summaryRow).toHaveTextContent("LUNCH10");
    expect(summaryRow).toHaveTextContent("100");
    expect(screen.queryByText(/payment.apply_discount/)).not.toBeInTheDocument();
  });

  it("displays table name when provided", () => {
    render(
      <PaymentDialog
        onClose={vi.fn()}
        grandTotal={1000}
        roundedTotal={1000}
        invoice="INV001"
        customer="CUST001"
        posProfile="POS001"
        table="TABLE1"
        tableLabel="Table A"
        cashier="user1"
        owner="user1"
        fetchOrders={vi.fn()}
        clearSelectedOrder={vi.fn()}
      />
    );
    
    expect(screen.getByText("Table A")).toBeInTheDocument();
  });

  it("displays order summary section", () => {
    render(
      <PaymentDialog
        onClose={vi.fn()}
        grandTotal={1000}
        roundedTotal={1000}
        invoice="INV001"
        customer="CUST001"
        posProfile="POS001"
        table={null}
        cashier="user1"
        owner="user1"
        fetchOrders={vi.fn()}
        clearSelectedOrder={vi.fn()}
      />
    );
    
    expect(screen.getByText(/payment.order_summary/)).toBeInTheDocument();
  });

  it("shows print invoice checkbox checked by default when enable_payment_without_printing is 1", () => {
    mockUsePOSStore.mockReturnValue({
      paymentModes: ["Cash", "Card"],
      fetchPaymentModes: vi.fn(),
      posProfile: { default_payment_mode: "Cash", enable_discount: 1, enable_payment_without_printing: 1 },
    });

    render(
      <PaymentDialog
        onClose={vi.fn()}
        grandTotal={1000}
        roundedTotal={1000}
        invoice="INV001"
        customer="CUST001"
        posProfile="POS001"
        table={null}
        cashier="user1"
        owner="user1"
        fetchOrders={vi.fn()}
        clearSelectedOrder={vi.fn()}
      />
    );

    const checkbox = screen.getByRole("checkbox") as HTMLInputElement;
    expect(checkbox).toBeInTheDocument();
    expect(checkbox.checked).toBe(true);
    expect(checkbox.disabled).toBe(false);
  });

  it("shows print invoice checkbox checked by default even when enable_payment_without_printing is 0", () => {
    mockUsePOSStore.mockReturnValue({
      paymentModes: ["Cash", "Card"],
      fetchPaymentModes: vi.fn(),
      posProfile: { default_payment_mode: "Cash", enable_discount: 1, enable_payment_without_printing: 0 },
    });

    render(
      <PaymentDialog
        onClose={vi.fn()}
        grandTotal={1000}
        roundedTotal={1000}
        invoice="INV001"
        customer="CUST001"
        posProfile="POS001"
        table={null}
        cashier="user1"
        owner="user1"
        fetchOrders={vi.fn()}
        clearSelectedOrder={vi.fn()}
      />
    );

    const checkbox = screen.getByRole("checkbox") as HTMLInputElement;
    expect(checkbox).toBeInTheDocument();
    expect(checkbox.checked).toBe(true);
    expect(checkbox.disabled).toBe(true);
  });

  it("prints invoice and completes payment when print invoice is checked", async () => {
    mockUsePOSStore.mockReturnValue({
      paymentModes: ["Cash"],
      fetchPaymentModes: vi.fn(),
      posProfile: { default_payment_mode: "Cash", enable_discount: 1, enable_payment_without_printing: 1, print_format: "Standard" },
    });

    render(
      <PaymentDialog
        onClose={vi.fn()}
        grandTotal={1000}
        roundedTotal={1000}
        invoice="INV001"
        customer="CUST001"
        posProfile="POS001"
        table={null}
        cashier="user1"
        owner="user1"
        fetchOrders={vi.fn()}
        clearSelectedOrder={vi.fn()}
      />
    );
    await act(async () => {});

    const checkbox = screen.getByRole("checkbox");
    expect((checkbox as HTMLInputElement).checked).toBe(true);

    const payButton = screen.getByText(/payment.pay_button/);
    fireEvent.click(payButton);

    await waitFor(() => {
      // Step 1: make_invoice with submit_invoice: 0
      expect(call.post).toHaveBeenCalledWith(
        "ury.ury.doctype.ury_order.ury_order.make_invoice",
        expect.objectContaining({ submit_invoice: 0 })
      );
      // Step 2: printOrder called
      expect(printOrder).toHaveBeenCalledWith(
        expect.objectContaining({ orderId: "INV001" })
      );
      // Step 3: submit_order_invoice called
      expect(call.post).toHaveBeenCalledWith(
        "ury.ury.doctype.ury_order.ury_order.submit_order_invoice",
        { invoice: "INV001" }
      );
    });
  });

  it("records the payment before the receipt print, so a print failure cannot undo it", async () => {
    mockUsePOSStore.mockReturnValue({
      paymentModes: ["Cash"],
      fetchPaymentModes: vi.fn(),
      posProfile: { default_payment_mode: "Cash", enable_discount: 1, enable_payment_without_printing: 1, print_format: "Standard" },
    });

    vi.mocked(printOrder).mockRejectedValueOnce(new Error("Printer is offline"));

    render(
      <PaymentDialog
        onClose={vi.fn()}
        grandTotal={1000}
        roundedTotal={1000}
        invoice="INV001"
        customer="CUST001"
        posProfile="POS001"
        table={null}
        cashier="user1"
        owner="user1"
        fetchOrders={vi.fn()}
        clearSelectedOrder={vi.fn()}
      />
    );
    await act(async () => {});

    const payButton = screen.getByText(/payment.pay_button/);
    fireEvent.click(payButton);

    await waitFor(() => {
      // Step 1 was called
      expect(call.post).toHaveBeenCalledWith(
        "ury.ury.doctype.ury_order.ury_order.make_invoice",
        expect.objectContaining({ submit_invoice: 0 })
      );
      // print was called
      expect(printOrder).toHaveBeenCalled();
      // the invoice was already submitted (fiscal receipts print after settlement)
      expect(call.post).toHaveBeenCalledWith(
        "ury.ury.doctype.ury_order.ury_order.submit_order_invoice",
        { invoice: "INV001" }
      );
    });
  });

  it("completes payment directly without printing when enable_payment_without_printing is 1 and print invoice is unchecked", async () => {
    mockUsePOSStore.mockReturnValue({
      paymentModes: ["Cash"],
      fetchPaymentModes: vi.fn(),
      posProfile: { default_payment_mode: "Cash", enable_discount: 1, enable_payment_without_printing: 1, print_format: "Standard" },
    });

    render(
      <PaymentDialog
        onClose={vi.fn()}
        grandTotal={1000}
        roundedTotal={1000}
        invoice="INV001"
        customer="CUST001"
        posProfile="POS001"
        table={null}
        cashier="user1"
        owner="user1"
        fetchOrders={vi.fn()}
        clearSelectedOrder={vi.fn()}
        order={{ invoice_printed: 0 }}
      />
    );
    await act(async () => {});

    const checkbox = screen.getByRole("checkbox");
    fireEvent.click(checkbox);
    expect((checkbox as HTMLInputElement).checked).toBe(false);

    const payButton = screen.getByText(/payment.pay_button/);
    fireEvent.click(payButton);

    await waitFor(() => {
      // Payment completes directly without printing and without error
      expect(call.post).toHaveBeenCalledWith(
        "ury.ury.doctype.ury_order.ury_order.make_invoice",
        expect.objectContaining({ submit_invoice: 1 })
      );
    });
    expect(printOrder).not.toHaveBeenCalled();
    expect(showToast.error).not.toHaveBeenCalled();
  });

  it("prints fiscal receipt after settlement when enable_payment_without_printing is 0 and bill was printed", async () => {
    mockUsePOSStore.mockReturnValue({
      paymentModes: ["Cash"],
      fetchPaymentModes: vi.fn(),
      posProfile: { default_payment_mode: "Cash", enable_discount: 1, enable_payment_without_printing: 0, print_format: "Standard" },
    });

    render(
      <PaymentDialog
        onClose={vi.fn()}
        grandTotal={1000}
        roundedTotal={1000}
        invoice="INV001"
        customer="CUST001"
        posProfile="POS001"
        table={null}
        cashier="user1"
        owner="user1"
        fetchOrders={vi.fn()}
        clearSelectedOrder={vi.fn()}
        order={{ invoice_printed: 1 }}
      />
    );
    await act(async () => {});

    // Print receipt checkbox stays visible and checked so the fiscal receipt is never silently dropped
    const checkbox = screen.getByRole("checkbox") as HTMLInputElement;
    expect(checkbox).toBeInTheDocument();
    expect(checkbox.checked).toBe(true);

    const payButton = screen.getByText(/payment.pay_button/);
    fireEvent.click(payButton);

    await waitFor(() => {
      expect(call.post).toHaveBeenCalledWith(
        "ury.ury.doctype.ury_order.ury_order.make_invoice",
        expect.objectContaining({ submit_invoice: 0 })
      );
      expect(call.post).toHaveBeenCalledWith(
        "ury.ury.doctype.ury_order.ury_order.submit_order_invoice",
        { invoice: "INV001" }
      );
      expect(printOrder).toHaveBeenCalledWith(expect.objectContaining({ orderId: "INV001" }));
    });
  });

  it("completes payment directly if print invoice is unchecked but invoice was already printed", async () => {
    mockUsePOSStore.mockReturnValue({
      paymentModes: ["Cash"],
      fetchPaymentModes: vi.fn(),
      posProfile: { default_payment_mode: "Cash", enable_discount: 1, enable_payment_without_printing: 1, print_format: "Standard" },
    });

    render(
      <PaymentDialog
        onClose={vi.fn()}
        grandTotal={1000}
        roundedTotal={1000}
        invoice="INV001"
        customer="CUST001"
        posProfile="POS001"
        table={null}
        cashier="user1"
        owner="user1"
        fetchOrders={vi.fn()}
        clearSelectedOrder={vi.fn()}
        order={{ invoice_printed: 1 }}
      />
    );
    await act(async () => {});

    const checkbox = screen.getByRole("checkbox");
    fireEvent.click(checkbox);
    expect((checkbox as HTMLInputElement).checked).toBe(false);

    const payButton = screen.getByText(/payment.pay_button/);
    fireEvent.click(payButton);

    await waitFor(() => {
      expect(call.post).toHaveBeenCalledWith(
        "ury.ury.doctype.ury_order.ury_order.make_invoice",
        expect.objectContaining({ submit_invoice: 1 })
      );
    });
  });

  it("P0-1: enables Pay UGX 0 and settles a 100% comped check cleanly", async () => {
    mockUsePOSStore.mockReturnValue({
      paymentModes: ["Cash", "Card"],
      fetchPaymentModes: vi.fn(),
      posProfile: {
        name: "POS001",
        currency: "UGX",
        default_payment_mode: "Cash",
        enable_payment_without_printing: 1,
      },
      currency: "UGX",
    });

    render(
      <PaymentDialog
        onClose={vi.fn()}
        grandTotal={0}
        roundedTotal={0}
        invoice="INV-COMP-1"
        customer="Walk-in Guest"
        posProfile="POS001"
        table="T-02"
        cashier="cashier@example.com"
        owner="cashier@example.com"
        fetchOrders={vi.fn().mockResolvedValue(undefined)}
        clearSelectedOrder={vi.fn()}
        discountPercentage={100}
        discountAmount={60000}
        discountReason="Complaint"
        order={{ invoice_printed: 1 }}
      />
    );
    await act(async () => {});

    const checkbox = screen.getByRole("checkbox");
    fireEvent.click(checkbox);

    const payButton = screen.getByRole("button", { name: /payment.pay_button/ }) as HTMLButtonElement;
    expect(payButton.disabled).toBe(false);

    fireEvent.click(payButton);
    await waitFor(() => {
      expect(call.post).toHaveBeenCalledWith(
        "ury.ury.doctype.ury_order.ury_order.make_invoice",
        expect.objectContaining({
          invoice: "INV-COMP-1",
          payments: [{ mode_of_payment: "Cash", amount: 0 }],
          submit_invoice: 1,
        }),
      );
    });
  });

  it("P0-1 guard: keeps Pay disabled on an un-discounted zero check with no received tender", () => {
    mockUsePOSStore.mockReturnValue({
      paymentModes: ["Cash", "Card"],
      fetchPaymentModes: vi.fn(),
      posProfile: {
        name: "POS001",
        currency: "UGX",
        default_payment_mode: "Cash",
        enable_payment_without_printing: 1,
      },
      currency: "UGX",
    });

    render(
      <PaymentDialog
        onClose={vi.fn()}
        grandTotal={0}
        roundedTotal={0}
        invoice="INV-ZERO-EMPTY"
        customer="Walk-in Guest"
        posProfile="POS001"
        table={null}
        cashier="cashier@example.com"
        owner="cashier@example.com"
        fetchOrders={vi.fn()}
        clearSelectedOrder={vi.fn()}
      />
    );

    const payButton = screen.getByRole("button", { name: /payment.pay_button/ }) as HTMLButtonElement;
    expect(payButton.disabled).toBe(true);
  });

  it("P1-7a: renders read-only discount summary when only line discounts exist (appliedDiscount = 0)", () => {
    render(
      <PaymentDialog
        onClose={vi.fn()}
        grandTotal={45000}
        roundedTotal={45000}
        invoice="INV-LINE-ONLY"
        customer="Walk-in Guest"
        posProfile="POS001"
        table="T-01"
        cashier="cashier@example.com"
        owner="cashier@example.com"
        fetchOrders={vi.fn()}
        clearSelectedOrder={vi.fn()}
        discountPercentage={0}
        discountAmount={0}
        lineDiscountTotal={5000}
        discountReason="Complaint"
      />
    );

    const summaryRow = screen.getByTestId("payment-discount-summary");
    expect(summaryRow).toHaveTextContent("Complaint");
    expect(summaryRow).toHaveTextContent("5000");
  });

  it("G23: dispatches pos:payment-settled with tendered modes and drawer profile settings on settlement success", async () => {
    mockUsePOSStore.mockReturnValue({
      paymentModes: ["R1 Register Notes", "Card"],
      fetchPaymentModes: vi.fn(),
      posProfile: {
        name: "R1 Till A",
        pos_profile: "R1 Till A",
        default_payment_mode: "R1 Register Notes",
        enable_discount: 1,
        enable_payment_without_printing: 1,
        print_format: "Standard",
        custom_drawer_pin: 5,
        custom_drawer_kick_hex: "1b700119fa",
        custom_auto_kick_on_cash_tender: 1,
        drawer_opening_modes: ["R1 Register Notes"],
      },
    });

    const settledEvents: CustomEvent[] = [];
    const listener = (ev: Event) => settledEvents.push(ev as CustomEvent);
    window.addEventListener("pos:payment-settled", listener);

    try {
      render(
        <PaymentDialog
          onClose={vi.fn()}
          grandTotal={1000}
          roundedTotal={1000}
          invoice="INV-G23-1"
          customer="CUST001"
          posProfile="R1 Till A"
          table={null}
          cashier="user1"
          owner="user1"
          fetchOrders={vi.fn().mockResolvedValue(undefined)}
          clearSelectedOrder={vi.fn()}
          order={{ invoice_printed: 1 }}
        />
      );
      await act(async () => {});

      const checkbox = screen.getByRole("checkbox");
      fireEvent.click(checkbox);

      const payButton = screen.getByRole("button", { name: /payment.pay_button/ });
      fireEvent.click(payButton);

      await waitFor(() => {
        expect(settledEvents).toHaveLength(1);
      });
      expect(settledEvents[0].detail).toMatchObject({
        invoice: "INV-G23-1",
        posProfile: "R1 Till A",
        modes: ["R1 Register Notes"],
        payments: [{ mode_of_payment: "R1 Register Notes", amount: 1000 }],
        pin: 5,
        hex: "1b700119fa",
        autoKickEnabled: 1,
        drawerModes: ["R1 Register Notes"],
      });
    } finally {
      window.removeEventListener("pos:payment-settled", listener);
    }
  });
});
