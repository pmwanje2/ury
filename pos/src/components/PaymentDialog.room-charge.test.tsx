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

function renderDialog(existingPayments?: POSInvoicePayment[], total = 100) {
  return render(
    <PaymentDialog
      order={{ invoice_printed: 1 }}
      existingPayments={existingPayments}
      onClose={vi.fn()}
      grandTotal={total}
      roundedTotal={total}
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
  function breakfast(covered: number, remaining = covered, profile = {}, status = "available", blocked = false) {
    setProfile({ package_allowance_enabled: true, room_lookup_method: METHOD, package_allowance_mode: "Room Charge", ...profile });
    store.state.paymentModes = ["Room Charge", "Cash"];
    vi.mocked(call.get).mockResolvedValue({ message: {
      room_number: "108", reservation: "STAY-1", guest_name: "Susan K.", posting_allowed: !blocked,
      package: { status, currency: "UGX", remaining_today: remaining, valid_until: "2027-01-02" },
      covered_amount: covered, balance_due: 100 - covered,
    } });
    renderDialog();
    enterRoom("108");
    fireEvent.click(screen.getByRole("button", { name: "Find room" }));
  }

  it.each([
    ["used", "B&B already used today"], ["future", "Not valid until 2027-01-02"],
    ["room_only", "Room only"], ["unavailable", "This room can't take charges"],
  ])("shows %s status", async (status, label) => {
    breakfast(0, 0, {}, status, status === "unavailable");
    expect(await screen.findByText(label)).toBeVisible();
    expect(screen.queryByRole("button", { name: "Apply B&B" })).toBeNull();
  });

  it("offers offline fallback", () => {
    vi.spyOn(navigator, "onLine", "get").mockReturnValue(false);
    setProfile({ package_allowance_enabled: true });
    renderDialog();
    expect(screen.getByText("Checking B&B needs a connection. Charge to room or take payment.")).toBeVisible();
  });

  async function apply() {
    fireEvent.click(await screen.findByRole("button", { name: "Apply B&B" }));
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
    expect(screen.getByText(/B&B included · UGX 84.75 left today/)).toBeVisible();
    await apply();
    expect(payButton()).toBeEnabled();
  });

  it("adds allowance and room excess for the manager limit", async () => {
    breakfast(60, 60, { payment_mode_meta: { "Room Charge": { halo_max_amount: 80 } } });
    await apply();
    fireEvent.change(screen.getByTestId("payment-amount-Room Charge"), { target: { value: "40" } });
    expect(screen.getByText(/High Amount Lockout: Room Charge tender.*100/)).toBeInTheDocument();
  });

  it("settles the balance to the verified room without a second lookup", async () => {
    breakfast(60);
    await apply();
    fireEvent.change(screen.getByTestId("payment-amount-Room Charge"), { target: { value: "40" } });
    expect(screen.getAllByLabelText("Room posting")).toHaveLength(1);
    fireEvent.click(payButton());
    await waitFor(() => expect(call.post).toHaveBeenCalledWith(
      "ury.ury.doctype.ury_order.ury_order.make_invoice", expect.objectContaining({
        room_number: "108", room_charge_stay: "STAY-1", payments: expect.arrayContaining([
          { mode_of_payment: "Room Charge", amount: 40 }, { mode_of_payment: "Package Allowance", amount: 60 },
        ]),
      }),
    ));
    expect(vi.mocked(call.get).mock.calls.filter(([method]) => method === METHOD || method === "ury.ury_pos.api.room_context"))
      .toEqual([["ury.ury_pos.api.room_context", { invoice: "BILL-1", room: "108" }]]);
  });

  function splitDialog(total = 100) {
    setProfile({ package_allowance_enabled: true, room_lookup_method: METHOD });
    store.state.paymentModes = ["Room Charge", "Card"];
    renderDialog(undefined, total);
    enterRoom("108");
  }

  const contextMethod = "ury.ury_pos.api.room_context";
  const stay = {
    room_number: "108", reservation: "R2", guest_name: "Guest Smith", posting_allowed: true,
    package: { status: "available", remaining_today: 50, currency: "UGX" },
    covered_amount: 50, balance_due: 50, verified_amount: 100,
  };
  const tender = (mode: string, value: string) =>
    fireEvent.change(screen.getByTestId(`payment-amount-${mode}`), { target: { value } });
  const findRoom = () => fireEvent.click(screen.getByRole("button", { name: "Find room" }));

  function showBreakdown(extra: Record<string, unknown>, total = 100) {
    vi.mocked(call.get).mockResolvedValue({ message: { ...stay, ...extra } });
    splitDialog(total);
    findRoom();
  }

  it("shows each item's amount and its own breakfast coverage", async () => {
    const cases = [
      ["House Breakfast", "ELIGIBLE", 38000, "✓ Covered"],
      ["Pineapple Juice", "GROUP_NOT_ELIGIBLE", 0, "Not a breakfast item"],
      ["Nile Special", "ALCOHOL_EXCLUDED", 0, "Alcohol not included"],
      ["Pool snack", "OUTLET_NOT_ELIGIBLE", 0, "Not valid at this outlet"],
      ["Toast", "NO_BALANCE", 0, "Allowance used"],
      ["Tea", "ELIGIBLE", 0, "Allowance used"],
      ["Eggs", "ELIGIBLE", 500, "✓ Covered UGX 500.00"],
      ["Special", "NEW_POLICY", 0, "Not covered"],
    ] as const;
    showBreakdown({ covered_amount: 38500, lines: cases.map(([item, reason, covered], i) => ({
      item: i ? item : "BR-1", item_name: i ? undefined : item, reason, qty: 1, amount: 38000, covered,
    })) }, 304000);
    for (const [item, , , badge] of cases) {
      const row = (await screen.findByText(item)).closest("li");
      expect(row).toHaveTextContent("UGX 38000.00");
      expect(row).toHaveTextContent(badge);
    }
    expect(screen.queryByText("NEW_POLICY")).toBeNull();
  });

  it("explains the excluded tip outside the covered meal rows", async () => {
    showBreakdown({ lines: [{ item: "Breakfast", qty: 1, amount: 50, covered: 50, reason: "ELIGIBLE" }],
      tip_excluded: 10 });
    expect(await screen.findByText("Tip not included in B&B")).toBeVisible();
    const rows = screen.getAllByRole("listitem").filter(row => row.textContent?.includes("✓"));
    expect(rows).toHaveLength(1);
    expect(rows[0]).toHaveTextContent("Breakfast");
  });

  it.each([undefined, []])("preserves the summary without line reasons (%j)", async lines => {
    showBreakdown({ lines, tip_excluded: 10 });
    expect(await screen.findByRole("button", { name: "Apply B&B" })).toBeVisible();
    expect(screen.queryByText("Tip not included in B&B")).toBeNull();
  });

  it("updates the breakfast chips when a card split leaves only UGX 3000 payable", async () => {
    showBreakdown({ covered_amount: 38000, lines: [
      { item: "Breakfast", qty: 1, amount: 32000, covered: 32000, reason: "ELIGIBLE" },
      { item: "Tea", qty: 1, amount: 6000, covered: 6000, reason: "ELIGIBLE" },
    ] }, 38000);
    await screen.findByText("Breakfast");
    tender("Card", "35000");
    expect(screen.getByText("Breakfast").closest("li")).toHaveTextContent("✓ Covered UGX 3000.00");
    expect(screen.getByText("Tea").closest("li")).toHaveTextContent("Allowance used");
    expect(screen.getByText(/UGX 3000.00 covered by B&B/)).toBeVisible();
  });

  it("applies only the unpaid 30 after 70 was manually entered on Card", async () => {
    vi.mocked(call.get).mockResolvedValue({ message: stay });
    splitDialog();
    tender("Card", "70");
    findRoom();
    await apply();
    fireEvent.click(payButton());
    await waitFor(() => expect(call.post).toHaveBeenCalledWith(
      "ury.ury.doctype.ury_order.ury_order.make_invoice", expect.objectContaining({ payments: [
        { mode_of_payment: "Card", amount: 70 }, { mode_of_payment: "Package Allowance", amount: 30 },
      ] }),
    ));
  });

  it("rechecks a refused full charge for the lower room split", async () => {
    vi.mocked(call.get).mockResolvedValueOnce({ message: { ...stay, posting_allowed: false, override_required: true } })
      .mockResolvedValue({ message: { ...stay, verified_amount: 30 } });
    splitDialog();
    findRoom();
    await screen.findByText("This room can't take charges");
    tender("Card", "70");
    tender("Room Charge", "30");
    await waitFor(() => expect(call.get).toHaveBeenCalledWith(contextMethod,
      expect.objectContaining({ room_charge_amount: 30 })));
    await waitFor(() => expect(payButton()).toBeEnabled());
  });

  it("finds credit for the new tip and the meal", async () => {
    vi.mocked(call.get).mockResolvedValue({ message: { ...stay, verified_amount: 110, balance_due: 60 } });
    splitDialog();
    fireEvent.change(document.getElementById("payment-tip")!, { target: { value: "10" } });
    tender("Room Charge", "110");
    findRoom();
    await waitFor(() => expect(call.get).toHaveBeenCalledWith(contextMethod, {
      room: "108", invoice: "BILL-1", room_charge_amount: 110, tip: 10,
    }));
    expect(payButton()).toBeEnabled();
  });

  it("quotes the chosen stay after an allowance-enabled surname search", async () => {
    vi.mocked(call.get).mockResolvedValueOnce({ message: { matches: [
      { room_number: "108", reservation: "R1", guest_name: "Sam Smith" },
      { room_number: "108", reservation: "R2", guest_name: "Guest Smith" },
    ] } }).mockResolvedValue({ message: stay });
    splitDialog();
    enterRoom("Smith");
    findRoom();
    fireEvent.click(await screen.findByRole("button", { name: /Guest Smith/ }));
    await apply();
    expect(call.get).toHaveBeenCalledWith(contextMethod, expect.objectContaining({ room: "108", reservation: "R2" }));
    expect(roomBox()).toHaveValue("108");
    tender("Room Charge", "50");
    expect(payButton()).toBeEnabled();
  });

  function failAllowance(error: { message: string } | { _server_messages: string }) {
    setProfile({ package_allowance_enabled: true });
    vi.mocked(call.get).mockRejectedValue(error);
    renderDialog();
    enterRoom("108");
    fireEvent.click(screen.getByRole("button", { name: "Find room" }));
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
      const status = (await screen.findByText(/UGX 40.00 covered by B&B · UGX 60.00 to pay/)).closest('[role="status"]');
      expect(status).toHaveTextContent(/covered by B&B/);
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
    await apply();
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
    await screen.findByText(/UGX 40.00 covered by B&B · UGX 60.00 to pay/);
    await apply();
    expect(payButton()).toBeDisabled();
    fireEvent.change(screen.getByTestId("payment-amount-Cash"), { target: { value: "60" } });
    expect(payButton()).toBeEnabled();
    enterRoom("109");
    expect(payButton()).toBeDisabled();
  });

  it("refuses a stay with no eligible breakfast", async () => {
    breakfast(0, 0, {}, "room_only");
    await screen.findByText("Room only");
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
    room_number: "106", reservation: "STAY-1", guest_name: "Guest", covered_amount: 50, balance_due: 50, package: { status: "available", remaining_today: 50, currency: "UGX" },
  } });
  renderDialog();
  if (kind === "split tender") {
    fireEvent.change(screen.getByTestId("payment-amount-Room Charge"), { target: { value: "60" } });
    fireEvent.change(screen.getByTestId("payment-amount-Cash"), { target: { value: "40" } });
  }
  enterRoom("106");
  fireEvent.click(screen.getByRole("button", { name: "Find room" }));
  expect(await screen.findByRole("button", { name: "Apply B&B" })).toBeVisible();
  expect(call.get).toHaveBeenCalledWith("ury.ury_pos.api.room_context", { invoice: "BILL-1", room: "106",
    room_charge_amount: kind === "default tender" ? 100 : 60 });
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
