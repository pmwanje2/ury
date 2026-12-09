import '../test/confirmed-bill';
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { call } from "@ury/core";
import type { POSInvoicePayment } from "../lib/invoice-api";
import PaymentDialog from "./PaymentDialog";

// Ported from the fork (#65/#68 PaymentDialog room charge, M02 room-charge-lookup):
// a Room Charge tender asks for the room or folio and sends it as room_number.
// With a room lookup method on the POS Profile the cashier checks the room
// first; Pay waits for a verified match of the room as typed now.

const METHOD = "pms_bridge.room_charge_lookup";
const store = vi.hoisted(() => ({
  state: {} as Record<string, unknown>,
}));

vi.mock("../store/pos-store", () => ({
  usePOSStore: () => store.state,
}));

vi.mock("./ManagerApproval", () => ({
  default: ({ privilege, claim }: { privilege: string; claim: { amount: number } }) =>
    <output aria-label={privilege}>{claim.amount}</output>,
}));

vi.mock("../lib/print", () => ({
  printOrder: vi.fn().mockResolvedValue("qz"),
}));

vi.mock("@ury/core", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@ury/core")>();
  return {
    ...actual,
    formatCurrency: (amount: number) => `UGX ${Number(amount).toFixed(2)}`,
    call: { get: vi.fn(), post: vi.fn().mockResolvedValue({ message: { name: "BILL-1" } }) },
  };
});

vi.mock("@ury/ui", () => ({
  Button: ({ children, ...props }: any) => <button {...props}>{children}</button>,
  Input: ({ size: _size, ...props }: any) => <input {...props} />,
  Dialog: ({ children, open }: any) => (open ? <div>{children}</div> : null),
  DialogContent: ({ children }: any) => <div>{children}</div>,
  showToast: { success: vi.fn(), error: vi.fn() },
}));

function setProfile(extra: Record<string, unknown> = {}) {
  store.state = {
    paymentModes: ["Room Charge"],
    fetchPaymentModes: vi.fn(),
    posProfile: { name: "Till A", enable_discount: 0, enable_payment_without_printing: 0, room_charge_modes: ["Room Charge"], ...extra },
  };
}

function renderDialog(existingPayments?: POSInvoicePayment[]) {
  return render(
    <PaymentDialog
      order={{ invoice_printed: 1 }}
      existingPayments={existingPayments}
      onClose={vi.fn()}
      grandTotal={100}
      roundedTotal={100}
      invoice="BILL-1"
      customer="Walk-in Customer"
      posProfile="Till A"
      table={null}
      cashier="cashier@example.com"
      owner="waiter@example.com"
      fetchOrders={vi.fn(async () => {})}
      clearSelectedOrder={vi.fn()}
    />,
  );
}

const amount = () => document.querySelector<HTMLInputElement>('input[type="number"]')!;
const roomBox = () => document.querySelector<HTMLInputElement>("#room-charge-reference");

function enterRoom(value: string) {
  const box = roomBox();
  expect(box, "no room/folio box for the Room Charge tender").not.toBeNull();
  fireEvent.change(box!, { target: { value } });
}
const payButton = () => screen.getByRole("button", { name: /^Pay / }) as HTMLButtonElement;
const checkRoomButton = () => screen.queryByRole("button", { name: "Check room" });

async function checkRoom() {
  fireEvent.click(checkRoomButton()!);
  await waitFor(() => expect(vi.mocked(call.get)).toHaveBeenCalled());
  await waitFor(() => expect(screen.queryByText("Checking room...")).toBeNull());
}

beforeEach(() => {
  vi.mocked(call.get).mockReset();
  vi.mocked(call.post).mockClear();
  setProfile();
});

afterEach(() => {
  vi.restoreAllMocks();
});

describe("Room Charge without a room lookup method", () => {
  it("asks for a room or folio only once Room Charge has an amount", () => {
    renderDialog();
    expect(roomBox()).toBeNull();
    fireEvent.change(amount(), { target: { value: "100" } });
    expect(screen.getByText("Room / Folio")).toBeInTheDocument();
    expect(roomBox()).not.toBeNull();
    expect(checkRoomButton()).toBeNull();
  });

  it("sends the cashier's room/folio text as room_number with settlement", async () => {
    renderDialog();
    fireEvent.change(amount(), { target: { value: "100" } });
    enterRoom("  ROOM-101  ");
    expect(payButton().disabled).toBe(false);
    fireEvent.click(payButton());
    await waitFor(() => expect(call.post).toHaveBeenCalledWith(
      "ury.ury.doctype.ury_order.ury_order.make_invoice",
      expect.objectContaining({
        invoice: "BILL-1", room_number: "  ROOM-101  ", submit_invoice: 0,
        payments: [{ mode_of_payment: "Room Charge", amount: 100 }],
      }),
    ));
    await waitFor(() => expect(call.post).toHaveBeenCalledWith(
      "ury.ury.doctype.ury_order.ury_order.submit_order_invoice",
      { invoice: "BILL-1" },
    ));
    expect(call.get).not.toHaveBeenCalledWith(METHOD, expect.anything());
  });

  it("a settlement without Room Charge sends no room_number", async () => {
    store.state = { ...store.state, paymentModes: ["Cash"] };
    renderDialog();
    fireEvent.change(amount(), { target: { value: "100" } });
    fireEvent.click(payButton());
    await waitFor(() => expect(call.post).toHaveBeenCalled());
    expect(vi.mocked(call.post).mock.calls[0][1]).not.toHaveProperty("room_number");
  });
});

describe("Room Charge with a room lookup method on the POS Profile", () => {
  beforeEach(() => setProfile({ room_lookup_method: METHOD }));

  it("labels the section, checks the room and enables Pay on a match", async () => {
    vi.mocked(call.get).mockResolvedValue({ message: {
      room_number: "108", guest_name: "Susan K.", departure: "2026-11-16", no_post: 0,
    } });
    renderDialog();
    fireEvent.change(amount(), { target: { value: "100" } });
    expect(screen.getByText("Room posting")).toBeInTheDocument();
    enterRoom("108");
    expect(payButton().disabled).toBe(true);
    expect(screen.getByText("Check the room before taking Room Charge")).toBeInTheDocument();

    await checkRoom();
    expect(call.get).toHaveBeenCalledExactlyOnceWith(METHOD, { pos_profile: "Till A", room: "108" });
    expect(screen.getByText("Room 108 · Susan K. · departs 2026-11-16")).toBeInTheDocument();
    expect(payButton().disabled).toBe(false);

    fireEvent.click(payButton());
    await waitFor(() => expect(call.post).toHaveBeenCalledWith(
      "ury.ury.doctype.ury_order.ury_order.make_invoice",
      expect.objectContaining({ room_number: "108" }),
    ));
  });

  it("editing the room after a match disables Pay until it is checked again", async () => {
    vi.mocked(call.get).mockResolvedValue({ message: {
      room_number: "108", guest_name: "Susan K.", departure: "2026-11-16", no_post: 0,
    } });
    renderDialog();
    fireEvent.change(amount(), { target: { value: "100" } });
    enterRoom("108");
    await checkRoom();
    expect(payButton().disabled).toBe(false);
    enterRoom("109");
    expect(payButton().disabled).toBe(true);
    expect(screen.queryByText(/Susan K\./)).toBeNull();
  });

  it("a No Post guest is shown as refused and Pay stays disabled", async () => {
    vi.mocked(call.get).mockResolvedValue({ message: {
      room_number: "108", guest_name: "Susan K.", departure: "2026-11-16", no_post: 1,
    } });
    renderDialog();
    fireEvent.change(amount(), { target: { value: "100" } });
    enterRoom("108");
    await checkRoom();
    expect(screen.getByText("This guest's bill is closed to room charges")).toBeInTheDocument();
    expect(payButton().disabled).toBe(true);
  });

  it("a refused lookup shows the server message and keeps Pay disabled", async () => {
    vi.mocked(call.get).mockRejectedValue({ message: "KMR-RC-004: no guest is checked in to room 999" });
    renderDialog();
    fireEvent.change(amount(), { target: { value: "100" } });
    enterRoom("999");
    await checkRoom();
    expect(screen.getByText("KMR-RC-004: no guest is checked in to room 999")).toBeInTheDocument();
    expect(payButton().disabled).toBe(true);
    expect(call.post).not.toHaveBeenCalled();
  });

  it("an empty lookup answer is a failed check, not a match", async () => {
    vi.mocked(call.get).mockResolvedValue({ message: null });
    renderDialog();
    fireEvent.change(amount(), { target: { value: "100" } });
    enterRoom("108");
    await checkRoom();
    expect(screen.getByText("Could not check this room")).toBeInTheDocument();
    expect(payButton().disabled).toBe(true);
  });

  it("a lookup configured for another till is not used", () => {
    setProfile({ name: "Till B", room_lookup_method: METHOD });
    renderDialog();
    fireEvent.change(amount(), { target: { value: "100" } });
    expect(screen.getByText("Room / Folio")).toBeInTheDocument();
    expect(checkRoomButton()).toBeNull();
  });
});

vi.mock('../lib/business-date-refresh', () => import('../test/current-shift'));

describe("Package Allowance", () => {
  function breakfast(covered: number, remaining = covered, profile = {}, existingPayments?: POSInvoicePayment[]) {
    setProfile({ package_allowance_enabled: true, package_allowance_mode: "Room Charge", ...profile });
    store.state.paymentModes = ["Room Charge", "Cash"];
    vi.mocked(call.get).mockResolvedValue({ message: {
      room_number: "108", reservation: "STAY-1", guest_name: "Susan K.",
      remaining_allowance: remaining, covered_amount: covered,
    } });
    renderDialog(existingPayments);
    fireEvent.change(screen.getByLabelText("Breakfast room"), { target: { value: "108" } });
    fireEvent.click(screen.getByRole("button", { name: "Check allowance" }));
  }

  it("labels the package tender in the active language", async () => {
    const { initI18n } = await import("../i18n");
    await initI18n("fr");
    try {
      setProfile({ package_allowance_enabled: true });
      renderDialog();
      expect(screen.getByRole("heading", { name: "Forfait repas" })).toBeVisible();
    } finally {
      await initI18n("en");
    }
  });

  it("applies gross cover even when the ledger balance is net of VAT", async () => {
    breakfast(100, 84.75);
    await screen.findByText(/Susan K/);
    expect(screen.getByLabelText("Absorbed amount")).toHaveValue(100);
    expect(payButton()).toBeEnabled();
  });

  it("adds allowance and room excess for the manager limit", async () => {
    breakfast(60, 60, { payment_mode_meta: { "Room Charge": { halo_max_amount: 80 } } });
    await screen.findByText(/Susan K/);
    fireEvent.change(screen.getByTestId("payment-amount-Room Charge"), { target: { value: "40" } });
    expect(screen.getByText(/High Amount Lockout: Room Charge tender.*100/)).toBeInTheDocument();
  });

  it.each([100, 60])("requests room credit approval for the combined 100 with %s package coverage", async covered => {
    const verifier = "hotel.verify_room_charge";
    breakfast(covered, covered, { currency: "UGX", room_lookup_method: verifier });
    await screen.findByText(/Susan K/);
    if (covered < 100) {
      fireEvent.change(screen.getByTestId("payment-amount-Room Charge"), { target: { value: "40" } });
    }
    vi.mocked(call.get).mockResolvedValue({ message: {
      room_number: "108", reservation: "STAY-1", guest_name: "Susan K.", override_required: true,
      posting_allowed: false, currency: "UGX", reason: "Room credit limit exceeded",
    } });
    fireEvent.click(screen.getByRole("button", { name: "Check room" }));
    expect(call.get).toHaveBeenCalledWith(verifier, expect.objectContaining({ amount: 100, currency: "UGX" }));
    expect(payButton()).toBeDisabled();
    fireEvent.click(await screen.findByRole("button", { name: "Request manager approval" }));
    expect(screen.getByLabelText("room_charge_over_limit")).toHaveTextContent(/^100$/);
  });

  it("requires a fresh room check when the room tender amount changes", async () => {
    const verifier = "hotel.verify_room_charge";
    breakfast(60, 60, { currency: "UGX", room_lookup_method: verifier });
    await screen.findByText(/Susan K/);
    const cash = screen.getByTestId("payment-amount-Cash");
    fireEvent.change(cash, { target: { value: "40" } });
    await checkRoom();
    expect(call.get).toHaveBeenLastCalledWith(verifier, expect.objectContaining({ amount: 60 }));
    expect(payButton()).toBeEnabled();

    fireEvent.change(cash, { target: { value: "20" } });
    fireEvent.change(screen.getByTestId("payment-amount-Room Charge"), { target: { value: "20" } });
    expect(payButton()).toBeDisabled();
    await checkRoom();
    expect(call.get).toHaveBeenLastCalledWith(verifier, expect.objectContaining({ amount: 80 }));
    expect(payButton()).toBeEnabled();
  });

  it("requires the verified stay to match the allowance stay for the same room", async () => {
    breakfast(100, 100, { room_lookup_method: METHOD });
    await screen.findByText(/Susan K/);
    vi.mocked(call.get).mockResolvedValueOnce({ message: {
      room_number: "108", reservation: "STAY-2", guest_name: "Another guest", posting_allowed: true,
    } });
    await checkRoom();
    expect(payButton()).toBeDisabled();

    await checkRoom(); // The default lookup returns the allowance holder, STAY-1.
    expect(payButton()).toBeEnabled();
  });

  it("includes previously received room charges in the approval amount", async () => {
    const verifier = "hotel.verify_room_charge";
    breakfast(65, 65, { currency: "UGX", room_lookup_method: verifier }, [
      { mode_of_payment: "Room Charge", amount: 25, custom_tender_received: 1 },
      { mode_of_payment: "Cash", amount: 10, custom_tender_received: 1 },
    ]);
    await screen.findByText(/Susan K/);
    vi.mocked(call.get).mockResolvedValueOnce({ message: {
      room_number: "108", reservation: "STAY-1", posting_allowed: false, override_required: true,
    } });
    await checkRoom();
    expect(call.get).toHaveBeenLastCalledWith(verifier, expect.objectContaining({ amount: 90, currency: "UGX" }));
    fireEvent.click(await screen.findByRole("button", { name: "Request manager approval" }));
    expect(screen.getByLabelText("room_charge_over_limit")).toHaveTextContent(/^90$/);
  });

  function failAllowance(error: { message: string } | { _server_messages: string }) {
    setProfile({ package_allowance_enabled: true });
    vi.mocked(call.get).mockRejectedValue(error);
    renderDialog();
    fireEvent.change(screen.getByLabelText("Breakfast room"), { target: { value: "108" } });
    fireEvent.click(screen.getByRole("button", { name: "Check allowance" }));
  }

  it.each([
    ["HSP-PKG-001", "Check the guest, property and allowance currency.", "Staff read access is required."],
    ["HSP-PKG-002", "Verify the room and signing guest again.", "Signing stay and outlet must share a property."],
    ["HSP-PKG-003", "Refresh the check and verify the breakfast allowance again.", "Allowance balance changed."],
    ["HSP-PKG-004", "The hotel could not reconcile the package payment.", "Reconcile the signed package split."],
  ])("shows the %s title and server detail", async (code, title, detail) => {
    failAllowance({ message: `${code}: ${detail}` });
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent(title);
    expect(alert).toHaveTextContent(detail);
    expect(alert.textContent?.split(code)).toHaveLength(2);
  });

  it.each([
    "Reconcile the signed split.",
    "Reconcile the signed split. See HSP-PKG-004 in the log.",
  ])("collapses repeated structured error prefixes while keeping the detail: %s", async detail => {
    const code = "HSP-PKG-004";
    const entry = { title: code, message: `${code}: ${detail}` };
    failAllowance({ _server_messages: JSON.stringify([JSON.stringify(entry)]) });

    const alert = await screen.findByRole("alert");
    const title = "The hotel could not reconcile the package payment. Check the room split and settle any tip separately.";
    expect(alert.textContent).toBe(`${code}: ${title} ${detail}`);
  });

  describe("scrolling to the allowance result", () => {
    const scroll = vi.fn();
    const original = Object.getOwnPropertyDescriptor(HTMLElement.prototype, "scrollIntoView");

    beforeEach(() => {
      scroll.mockClear();
      Object.defineProperty(HTMLElement.prototype, "scrollIntoView", { configurable: true, value: scroll });
    });

    afterEach(() => {
      if (original) Object.defineProperty(HTMLElement.prototype, "scrollIntoView", original);
      else Reflect.deleteProperty(HTMLElement.prototype, "scrollIntoView");
    });

    it("reveals the covered amount and excess", async () => {
      breakfast(40);
      const status = (await screen.findByText(/Excess due.*60/)).closest('[role="status"]');
      expect(status).toHaveTextContent(/Available for this check.*40/);
      expect(scroll).toHaveBeenCalledWith({ block: "nearest" });
      expect(scroll.mock.contexts).toContain(status);
    });

    it("reveals the assertive alert and preserves an uncoded error", async () => {
      failAllowance({ message: "Stay lookup timed out." });
      const alert = await screen.findByRole("alert");
      expect(alert.textContent).toBe("Stay lookup timed out.");
      expect(scroll).toHaveBeenCalledWith({ block: "nearest" });
      expect(scroll.mock.contexts).toContain(alert);
      expect(alert).toHaveAttribute("aria-live", "assertive");
    });
  });

  it("applies full breakfast coverage to the verified room", async () => {
    breakfast(100);
    await screen.findByText(/Susan K/);
    expect(payButton()).toBeEnabled();
    fireEvent.click(payButton());
    await waitFor(() => expect(call.post).toHaveBeenCalledWith(
      "ury.ury.doctype.ury_order.ury_order.make_invoice",
      expect.objectContaining({ room_number: "108", room_charge_stay: "STAY-1", submit_invoice: 1,
        payments: [{ mode_of_payment: "Package Allowance", amount: 100 }] }),
    ));
  });

  it("shows excess and enables payment once another tender covers it", async () => {
    breakfast(40);
    await screen.findByText(/Excess due.*60/);
    expect(payButton()).toBeDisabled();
    fireEvent.change(screen.getByTestId("payment-amount-Cash"), { target: { value: "60" } });
    expect(payButton()).toBeEnabled();
    fireEvent.change(screen.getByLabelText("Breakfast room"), { target: { value: "109" } });
    expect(payButton()).toBeDisabled();
  });

  it("refuses a stay with no eligible breakfast", async () => {
    breakfast(0);
    await screen.findByText(/No eligible package allowance/);
    expect(payButton()).toBeDisabled();
  });
});

describe("Room posting status", () => {
  it.each([0, null, undefined])("shows no posting limit for an approved limit of %s", async limit => {
    setProfile({ room_lookup_method: METHOD });
    vi.mocked(call.get).mockResolvedValue({ message: {
      room_number: "106", guest_name: "Guest", limit, balance: 950000,
    } });
    renderDialog();
    fireEvent.change(amount(), { target: { value: "100" } });
    enterRoom("106");
    await checkRoom();
    const status = screen.getByTestId("room-charge-limits");
    expect(status).toHaveTextContent("No posting limit");
    expect(status).not.toHaveTextContent("Limit: UGX 0");
    expect(status).toHaveTextContent("Balance: UGX 950000.00");
  });

  const guidance = "Could not complete payment due to a system validation error. Try again or use another payment method, and notify support.";
  it.each([
    ["Argument 'docname' in 'frappe.client.has_permission' should be of type 'str | int' but got 'NoneType' instead.", guidance],
    ["Traceback (most recent call last):\nTypeError: unsupported operand", guidance],
    ["[HSP-RC-004] Room limit exceeded", "[HSP-RC-004] Room limit exceeded"],
    ["POS-001: Shift closed", "POS-001: Shift closed"],
  ])("formats the settlement refusal %s", async (message, expected) => {
    vi.mocked(call.post).mockRejectedValueOnce({ message });
    renderDialog();
    fireEvent.change(amount(), { target: { value: "100" } });
    enterRoom("106");
    fireEvent.click(payButton());
    expect(await screen.findByText(expected)).toBeVisible();
  });
});

it.each(["default tender", "split tender"])("can check package eligibility on a fully covered %s", async kind => {
  setProfile({ package_allowance_enabled: true, default_payment_mode: kind === "default tender" ? "Room Charge" : "" });
  store.state.paymentModes = ["Room Charge", "Cash"];
  vi.mocked(call.get).mockResolvedValue({ message: {
    room_number: "106", reservation: "STAY-1", guest_name: "Guest", covered_amount: 50,
  } });
  renderDialog();
  if (kind === "split tender") {
    fireEvent.change(screen.getByTestId("payment-amount-Room Charge"), { target: { value: "60" } });
    fireEvent.change(screen.getByTestId("payment-amount-Cash"), { target: { value: "40" } });
  }
  fireEvent.click(screen.getByRole("button", { name: "Check package allowance" }));
  fireEvent.change(screen.getByLabelText("Breakfast room"), { target: { value: "106" } });
  fireEvent.click(screen.getByRole("button", { name: "Check allowance" }));
  expect(await screen.findByLabelText("Absorbed amount")).toBeVisible();
  expect(call.get).toHaveBeenCalledWith("ury.ury_pos.api.preview_package_allowance", { invoice: "BILL-1", room: "106" });
});

it("uses the same No Post flag for the shared-room picker and selected guest", async () => {
  setProfile({ room_lookup_method: METHOD });
  vi.mocked(call.get).mockResolvedValue({ message: { matches: [
    { room_number: "106", guest_name: "Blocked guest", reservation: "R1", limit: 0, no_post: "true" },
    { room_number: "106", guest_name: "Eligible guest", reservation: "R2", limit: 0, no_post: "0" },
  ] } });
  renderDialog();
  fireEvent.change(amount(), { target: { value: "100" } });
  enterRoom("106");
  await checkRoom();
  const blocked = screen.getByRole("button", { name: /Blocked guest/ });
  expect(blocked).not.toHaveTextContent("No posting limit");
  expect(screen.getByRole("button", { name: /Eligible guest/ })).toHaveTextContent("No posting limit");
  fireEvent.click(blocked);
  expect(screen.getByText("This guest's bill is closed to room charges")).toBeVisible();
  expect(payButton()).toBeDisabled();
});
