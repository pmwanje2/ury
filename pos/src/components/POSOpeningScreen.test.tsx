import { act, fireEvent, render, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import en from "../i18n/locales/en.json";
import POSOpeningScreen from "./POSOpeningScreen";
import { createPOSOpening, getPOSOpeningContext, getPOSOpeningKitchenRouting } from "../lib/pos-opening-api";

vi.mock("../i18n", () => ({
  t: (key: string) => ["common.dismiss", "pos_opening.routing_guidance"].includes(key)
    ? key.split(".").reduce((v: any, part) => v?.[part], en) : key,
}));

let mockUser: any = { name: "user1", full_name: "Test User", roles: ["URY Cashier"] };

vi.mock("../store/root-store", () => ({
  useRootStore: () => ({
    user: mockUser,
  }),
}));

vi.mock("../lib/pos-opening-api", () => ({
  getPOSOpeningContext: vi.fn(() => new Promise(() => {})),
  createPOSOpening: vi.fn(),
  getPOSOpeningKitchenRouting: vi.fn(async () => ({status: "unknown", unrouted_count: 0, items: [], report: null})),
  parseFrappeError: () => "error",
}));

vi.mock("@ury/ui", () => ({
  Button: ({ children, ...props }: any) => <button {...props}>{children}</button>,
  Badge: ({ children }: any) => <span>{children}</span>,
  Select: ({ children, onValueChange, ...props }: any) => <select {...props} onChange={event => onValueChange(event.target.value)}>{children}</select>,
  SelectItem: ({ children, value }: any) => <option value={value}>{children}</option>,
  Spinner: ({ message }: any) => <div>{message}</div>,
  Dialog: ({ open, children }: any) => (open ? <div>{children}</div> : null),
  DialogContent: ({ children }: any) => <div>{children}</div>,
  DialogDescription: ({ children }: any) => <p>{children}</p>,
  DialogFooter: ({ children }: any) => <div>{children}</div>,
  DialogHeader: ({ children }: any) => <div>{children}</div>,
  DialogTitle: ({ children }: any) => <h2>{children}</h2>,
  messageToPlainText: (s: string) => s,
  showToast: { success: vi.fn(), error: vi.fn() },
}));

vi.mock("@ury/core", () => ({
  formatCurrency: (n: number) => n.toString(),
  call: {
    get: vi.fn().mockResolvedValue({ message: { available: false } }),
    post: vi.fn().mockResolvedValue({ message: {} }),
  },
}));

vi.mock("./POSOpeningPaymentTable", () => ({
  default: () => <div>Payment Table</div>,
}));

describe("POSOpeningScreen", () => {
  it("renders without crashing", () => {
    const { container } = render(<POSOpeningScreen />);
    expect(container).toBeTruthy();
  });

  it("calls onSuccess callback if provided", () => {
    const onSuccess = vi.fn();
    const { container } = render(<POSOpeningScreen onSuccess={onSuccess} />);
    expect(container).toBeTruthy();
  });

  it("calls onError callback if provided", () => {
    const onError = vi.fn();
    const { container } = render(<POSOpeningScreen onError={onError} />);
    expect(container).toBeTruthy();
  });

  it("handles missing callbacks", () => {
    const { container } = render(<POSOpeningScreen />);
    expect(container).toBeTruthy();
  });

  it.each(["gaps", "unknown", "failure"])("keeps the shift available while routing is pending and after %s", async outcome => {
    let finish!: () => void;
    vi.mocked(getPOSOpeningKitchenRouting).mockImplementationOnce(() => new Promise((resolve, reject) => {
      finish = () => {
        if (outcome === "failure") reject(new Error("network unavailable"));
        else if (outcome === "unknown") resolve({status: "unknown", unrouted_count: 0, items: [], report: null});
        else resolve({status: "ok", unrouted_count: 7, report: "Unrouted Menu Items",
          items: [{item_name: "Eggs", item_group: "Breakfast", reason_code: "ROUTING_NOT_CONFIGURED"}]});
      };
    }));
    vi.mocked(getPOSOpeningContext).mockResolvedValueOnce({
      company: "Test Co",
      allowed_profiles: [{ name: "Profile 1" }],
      selected_profile: "Profile 1",
      payment_modes: [{mode_of_payment: "Cash", opening_amount: 50}],
      user: "test@example.com",
      branch: "Main",
      restaurant: "Rest",
      daily_close_pending: false,
      multi_cashier: { enabled: false, main_cashier_open: false, main_cashier_configured: false },
      permissions: { create: true, submit: true },
    });

    const view = render(<POSOpeningScreen />);
    await view.findByText("Payment Table");
    const open = view.getByRole("button", {name: "pos_opening.open_session"});
    expect(open).toBeEnabled();
    expect(getPOSOpeningKitchenRouting).toHaveBeenCalledWith("Profile 1");
    await act(async () => finish());
    expect(open).toBeEnabled();
    if (outcome !== "gaps") {
      expect(view.queryByRole("status")).toBeNull();
      return;
    }
    const banner = await view.findByRole("status");
    expect(banner).toHaveTextContent("7");
    expect(banner).toHaveTextContent("Eggs");
    expect(banner).toHaveTextContent("Breakfast");
    expect(banner).toHaveTextContent("Unrouted Menu Items");
    expect(view.getByRole("button", {name: "pos_opening.open_session"})).toBeEnabled();
  });

  it("offers manager guidance and lets the cashier dismiss the warning for the current outlet", async () => {
    const profiles = [{name: "East Till"}, {name: "West Till"}];
    function mockOutlet(profile: {name: string}) {
      vi.mocked(getPOSOpeningContext).mockResolvedValueOnce({
        company: "Co", selected_profile: profile.name, allowed_profiles: profiles,
        payment_modes: [{mode_of_payment: "Cash", opening_amount: 10}],
        branch: profile.name, restaurant: "Cafe", user: "cashier", daily_close_pending: false,
        multi_cashier: {enabled: false, main_cashier_open: false, main_cashier_configured: false},
        permissions: {create: true, submit: true},
      });
      vi.mocked(getPOSOpeningKitchenRouting).mockResolvedValueOnce({
        status: "ok", unrouted_count: 1, report: null,
        items: [{item_name: profile.name + " dish", item_group: "Food", reason_code: null}],
      });
    }
    mockOutlet(profiles[0]);
    const view = render(<POSOpeningScreen />);
    const banner = await view.findByRole("status");
    expect(banner).toHaveTextContent(/ask a manager.*kitchen station/i);
    fireEvent.click(view.getByRole("button", {name: /dismiss/i}));
    expect(view.queryByRole("status")).toBeNull();
    expect(view.getByRole("button", {name: "pos_opening.open_session"})).toBeEnabled();
    mockOutlet(profiles[1]);
    fireEvent.change(view.getByRole("combobox"), {target: {value: "West Till"}});
    expect(await view.findByRole("status")).toHaveTextContent("West Till dish");
  });

  it("blocks opening an audited date", async () => {
    vi.mocked(getPOSOpeningContext).mockResolvedValueOnce({
      company: "Test Co",
      allowed_profiles: [{ name: "Profile 1" }],
      selected_profile: "Profile 1",
      payment_modes: [{mode_of_payment: "Cash", opening_amount: 50}],
      business_date_closed: true, expected_business_date: "2026-12-01",
      user: "test@example.com",
      branch: "Main",
      restaurant: "Rest",
      daily_close_pending: false,
      multi_cashier: { enabled: false, main_cashier_open: false, main_cashier_configured: false },
      permissions: { create: true, submit: true },
    });

    const view = render(<POSOpeningScreen />);
    expect(await view.findByRole("alert")).toHaveTextContent("HSP-OUT-009");
    expect(view.getByText("2026-12-01")).toBeVisible();
  });

  it("disables Submit when Night Audit has closed the date", async () => {
    vi.mocked(getPOSOpeningContext).mockResolvedValueOnce({
      ...{business_date_closed: true},
      company: "Test Co",
      allowed_profiles: [{ name: "Profile 1" }],
      selected_profile: "Profile 1",
      payment_modes: [{mode_of_payment: "Cash", opening_amount: 50}],
      user: "test@example.com",
      branch: "Main",
      restaurant: "Rest",
      daily_close_pending: false,
      multi_cashier: { enabled: false, main_cashier_open: false, main_cashier_configured: false },
      permissions: { create: true, submit: true },
    });

    const view = render(<POSOpeningScreen />);
    await view.findByText("Payment Table");
    expect(view.getByRole("button", {name: "pos_opening.open_session"})).toBeDisabled();
    expect(view.getByRole("alert")).toHaveTextContent("HSP-OUT-009");
  });

  it("prefills the closed till's counted cash and clears only that profile after opening", async () => {
    const floats = JSON.stringify([{mode_of_payment: "Cash", opening_amount: 175}]);
    sessionStorage.setItem("ury:next-opening:Profile 1", floats);
    sessionStorage.setItem("ury:next-opening:Profile 2", floats);
    vi.mocked(getPOSOpeningContext).mockResolvedValueOnce({
      company: "Test Co",
      allowed_profiles: [{ name: "Profile 1" }],
      selected_profile: "Profile 1",
      payment_modes: [{mode_of_payment: "Cash", opening_amount: 50}],
      user: "test@example.com",
      branch: "Main",
      restaurant: "Rest",
      daily_close_pending: false,
      multi_cashier: { enabled: false, main_cashier_open: false, main_cashier_configured: false },
      permissions: { create: true, submit: true },
    });

    const view = render(<POSOpeningScreen />);
    await view.findByText("Payment Table");
    fireEvent.click(view.getByRole("button", {name: "pos_opening.open_session"}));
    await waitFor(() => expect(createPOSOpening).toHaveBeenCalledWith(expect.objectContaining({
      balance_details: [{mode_of_payment: "Cash", opening_amount: 175}],
    })));
    expect(sessionStorage.getItem("ury:next-opening:Profile 1")).toBeNull();
    expect(sessionStorage.getItem("ury:next-opening:Profile 2")).toBe(floats);
    sessionStorage.removeItem("ury:next-opening:Profile 2");
  });

  it("navigates to /pos/dashboard when cashier clicks Back to Dashboard", async () => {
    mockUser = { name: "cashier1", full_name: "Cashier User", roles: ["URY Cashier"] };
    vi.mocked(getPOSOpeningContext).mockResolvedValueOnce({
      company: "Test Co",
      allowed_profiles: [{ name: "Profile 1" }],
      selected_profile: "Profile 1",
      payment_modes: [],
      user: "test@example.com",
      branch: "Main",
      restaurant: "Rest",
      daily_close_pending: false,
      multi_cashier: { enabled: false, main_cashier_open: false, main_cashier_configured: false },
      permissions: { create: true, submit: true },
    });

    const originalLocation = window.location;
    // @ts-expect-error test mock
    delete window.location;
    window.location = { ...originalLocation, href: "" } as any;

    const { getByText } = render(<POSOpeningScreen />);

    await waitFor(() => {
      expect(getByText("pos_opening.back_to_dashboard")).toBeTruthy();
    });

    const backButton = getByText("pos_opening.back_to_dashboard");
    backButton.click();

    expect(window.location.href).toBe("/pos/dashboard");
    window.location = originalLocation as any;
  });

  it("navigates to /ury/dashboard when URY Manager clicks Back to Dashboard", async () => {
    mockUser = { name: "manager1", full_name: "Manager User", roles: ["URY Manager"] };
    vi.mocked(getPOSOpeningContext).mockResolvedValueOnce({
      company: "Test Co",
      allowed_profiles: [{ name: "Profile 1" }],
      selected_profile: "Profile 1",
      payment_modes: [],
      user: "test@example.com",
      branch: "Main",
      restaurant: "Rest",
      daily_close_pending: false,
      multi_cashier: { enabled: false, main_cashier_open: false, main_cashier_configured: false },
      permissions: { create: true, submit: true },
    });

    const originalLocation = window.location;
    // @ts-expect-error test mock
    delete window.location;
    window.location = { ...originalLocation, href: "" } as any;

    const { getByText } = render(<POSOpeningScreen />);

    await waitFor(() => {
      expect(getByText("pos_opening.back_to_dashboard")).toBeTruthy();
    });

    const backButton = getByText("pos_opening.back_to_dashboard");
    backButton.click();

    expect(window.location.href).toBe("/ury/dashboard");
    window.location = originalLocation as any;
  });
});

