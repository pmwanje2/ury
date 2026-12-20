import { call } from '@ury/core';
import { describe, expect, it, vi, beforeEach } from "vitest";
import { act, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import Header from "./Header";
import { ApprovalPinProvider } from "./ApprovalPinProvider";
import { BrowserRouter } from "react-router-dom";

const { mockIsPrintStatusDisabled } = vi.hoisted(() => ({
  mockIsPrintStatusDisabled: vi.fn(),
}));

vi.mock("react-router-dom", async () => {
  const actual = await vi.importActual("react-router-dom");
  return {
    ...actual,
    useLocation: () => ({ pathname: "/register" }),
    useNavigate: () => vi.fn(),
  };
});

vi.mock("@ury/core", async (importOriginal) => ({
  ...await importOriginal<typeof import("@ury/core")>(),
  logout: vi.fn().mockResolvedValue(undefined),
  withReturnContext: (path: string) => path,
  formatCurrency: (amount: number) => `Rs. ${amount}`,
  isPrintStatusDisabled: mockIsPrintStatusDisabled,
  DESK_RETURN_STORAGE_KEY: "ury:desk_return_to",
}));

vi.mock("./PrinterWatch", () => ({
  PrinterStatusButton: () => (
    <button type="button" data-testid="printer-status-button">
      Printer Status
    </button>
  ),
}));

const queue = vi.hoisted(() => ({ offline: false, replaying: false, rows: [] as unknown[] }));
vi.mock("../offline/use-outbox", () => ({ useOutbox: () => queue }));

const mockUser = vi.hoisted(() => ({ roles: [] as string[] }));

vi.mock("../store/root-store", () => ({
  useRootStore: (selector: any) => {
    const state = {
      user: {
        name: "test_user",
        full_name: "Test User",
        roles: mockUser.roles,
      },
      orderSearchQuery: "",
      setOrderSearchQuery: vi.fn(),
    };
    return typeof selector === "function" ? selector(state) : state;
  },
}));

const mockPosProfile = vi.hoisted(() => ({ value: null as Record<string, unknown> | null }));

vi.mock("../store/pos-store", () => ({
  usePOSStore: (selector?: (state: any) => unknown) => {
    const state = {
      searchQuery: "",
      setSearchQuery: vi.fn(),
      setShowVoluntaryClosing: vi.fn(),
      posProfile: mockPosProfile.value,
      availableOutlets: [],
      requiresOutletSelection: false,
      activeOrders: [],
      switchOutlet: vi.fn(),
    };
    return typeof selector === "function" ? selector(state) : state;
  },
}));

vi.mock("@ury/ui", async () => {
  const actual = await vi.importActual("@ury/ui");
  return {
    ...actual,
    showToast: {
      success: vi.fn(),
      error: vi.fn(),
    },
  };
});

vi.mock("../i18n", async (importOriginal) => {
  const actual = await importOriginal<typeof import('../i18n')>();
  return { ...actual, t: (key: string, params?: Record<string, string | number>) =>
    key.startsWith('floor.') ? actual.t(key, params) : key,
  tUser: (name: string | null | undefined) => name ?? "",
}; });

describe("Header", () => {
  beforeEach(() => {
    localStorage.clear();
    sessionStorage.clear();
    vi.clearAllMocks();
    mockPosProfile.value = null;
    mockIsPrintStatusDisabled.mockReturnValue(false);
  });

  it('links to Sessions after the active opening exceeds 24 hours', () => {
    vi.useFakeTimers();
    try {
      mockPosProfile.value = {active_opening_entry: 'OPE', shift_started_at: '2026-12-01 08:03:00',
        shift_clock: '2026-12-02 08:03:00', shift_clock_received_at: Date.now()};
      const {unmount} = render(<BrowserRouter><Header /></BrowserRouter>);
      const warning = () => screen.queryByRole('link', {name: 'header.shift_expired_close'});
      expect(warning()).toBeNull();
      act(() => vi.advanceTimersByTime(60000));
      expect(warning()).toHaveAttribute('href', '/sessions');
      unmount();
    } finally { vi.useRealTimers(); }
  });

  it.each([
    ['closed', /business date closed/i], ['expired', /end of business day/i],
    ['unknown', /business date unavailable/i], ['audit_overdue', /2026-12-01 · Night Audit pending/i],
  ] as const)('renders the %s business date status', (state, label) => {
    mockPosProfile.value = {business_date_state: state, active_business_date: '2026-12-01',
      shift_end_reason: 'business_day_end', shift_clock: '2026-12-01 09:00:00', shift_clock_received_at: Date.now()};
    render(<BrowserRouter><Header /></BrowserRouter>);
    expect(screen.getByText(label, {exact: false})).toBeVisible();
    if (state === 'closed' || state === 'expired') expect(screen.getByRole('alert')).toHaveTextContent(label);
  });

  it('continues an unposted shift on the next hotel date', async () => {
    const post = vi.spyOn(call, 'post').mockResolvedValue({message: {business_date: '2026-12-02'}});
    mockPosProfile.value = {business_date_state: 'closed', shift_has_postings: false, shift_end_reason: 'night_audit',
      active_opening_entry: 'OPE-1', expected_business_date: '2026-12-02'};
    render(<BrowserRouter><Header /></BrowserRouter>);
    await userEvent.click(screen.getByRole('button', {name: /continue on 2026-12-02/i}));
    expect(post).toHaveBeenCalledWith('ury.ury_pos.business_date.roll_forward_unposted_shift', {pos_opening_entry: 'OPE-1'});
    post.mockRestore();
  });

  it('disables header recovery close until pending outbox rows reconcile', () => {
    mockPosProfile.value = {business_date_state: 'closed'};
    queue.rows.push({state: 'pending'});
    try {
      render(<BrowserRouter><Header /></BrowserRouter>);
      expect(screen.getByRole('button', {name: /close shift & carry over/i})).toBeDisabled();
      expect(screen.getByRole('alert')).toHaveTextContent(/outbox/i);
    } finally { queue.rows.length = 0; }
  });

  it("opens floor alerts from the bell and closes on Escape or backdrop click", async () => {
    render(<BrowserRouter><Header /></BrowserRouter>);
    const bell = screen.getByRole("button", { name: /floor alerts/i });
    await userEvent.click(bell);
    expect(screen.getByRole("dialog", { name: /floor alerts/i })).toBeVisible();
    await userEvent.keyboard("{Escape}");
    expect(screen.queryByRole("dialog")).toBeNull();
    await userEvent.click(bell);
    await userEvent.click(screen.getByLabelText("Dismiss floor alerts"));
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it.each([["lagging", "Day close due"], ["expiring", "Shift expires 10:00"], ["expired", "Shift expired"]])("shows the %s shift warning", (state, label) => {
    mockPosProfile.value = { business_date_state: state, shift_post_until: "2026-12-02 10:00:00" };
    render(<BrowserRouter><Header /></BrowserRouter>);
    expect(screen.getByText(label)).toBeVisible();
  });

  it('localizes the bell and stale business date in French', async () => {
    const { initI18n } = await import('../i18n');
    await initI18n('fr');
    mockPosProfile.value = { business_date_state: 'lagging' };
    render(<BrowserRouter><Header /></BrowserRouter>);
    expect(screen.getByText('Clôture de journée requise')).toBeVisible();
    expect(screen.getByRole('button', { name: /Alertes en salle/ })).toBeVisible();
  });

  it("renders the header", () => {
    render(
      <BrowserRouter>
        <Header />
      </BrowserRouter>
    );

    expect(screen.getByAltText("Maximus POS")).toBeInTheDocument();
  });

  it("renders the search bar with appropriate placeholder", () => {
    render(
      <BrowserRouter>
        <Header />
      </BrowserRouter>
    );

    const searchInput = screen.getByPlaceholderText("header.search_placeholder_menu");
    expect(searchInput).toBeInTheDocument();
  });

  it("opens user menu when user button is clicked", async () => {
    render(
      <BrowserRouter>
        <Header />
      </BrowserRouter>
    );

    const userButton = screen.getByRole("button", { name: /Test User/i });
    await userEvent.click(userButton);

    expect(screen.getByText("header.close_shift")).toBeInTheDocument();
  });

  it("displays user menu options when menu is open", async () => {
    render(
      <BrowserRouter>
        <Header />
      </BrowserRouter>
    );

    const userButton = screen.getByRole("button", { name: /Test User/i });
    await userEvent.click(userButton);

    expect(screen.getByText("header.logout")).toBeInTheDocument();
    expect(screen.getByText("header.clear_cache")).toBeInTheDocument();
    expect(screen.queryByText("header.switch_to_desk")).toBeNull();
  });


  it.each([
    [["URY Cashier"]],
    [["URY Cashier", "URY Manager"]],
    [["URY Cashier", "URY Admin"]],
    [["URY Cashier", "System Manager"]],
  ])("omits the Desk switch for roles %j", async (roles) => {
    mockUser.roles = roles;
    const originalLocation = window.location;
    delete (window as any).location;
    window.location = { ...originalLocation, href: "" } as any;

    render(
      <BrowserRouter>
        <Header />
      </BrowserRouter>
    );
    await userEvent.click(screen.getByRole("button", { name: /Test User/i }));
    expect(screen.queryByText("header.switch_to_desk")).toBeNull();

    window.location = originalLocation as any;
    mockUser.roles = [];
  });

  it("keeps the logo outside Desk navigation", () => {
    render(
      <BrowserRouter>
        <Header />
      </BrowserRouter>
    );

    const logoLink = screen.getByAltText("Maximus POS").closest("a");
    expect(logoLink).toBeNull();
  });


  it("renders the printer status button next to the user menu when enabled", () => {
    render(
      <BrowserRouter>
        <Header />
      </BrowserRouter>
    );

    const printerButton = screen.getByTestId("printer-status-button");
    expect(printerButton).toBeInTheDocument();

    const userButton = screen.getByRole("button", { name: /Test User/i });
    // The printer button must sit immediately before the user menu in the
    // right-side actions group.
    expect(
      printerButton.compareDocumentPosition(userButton) &
        Node.DOCUMENT_POSITION_FOLLOWING
    ).toBeTruthy();
  });

  it("hides the printer status button when print status is disabled", () => {
    mockIsPrintStatusDisabled.mockReturnValue(true);

    render(
      <BrowserRouter>
        <Header />
      </BrowserRouter>
    );

    expect(screen.queryByTestId("printer-status-button")).not.toBeInTheDocument();
  });

  it("renders only one user menu and one printer button", () => {
    render(
      <BrowserRouter>
        <Header />
      </BrowserRouter>
    );

    expect(screen.getAllByRole("button", { name: /Test User/i })).toHaveLength(1);
    expect(screen.getAllByTestId("printer-status-button")).toHaveLength(1);
  });

  it("directs managers to the owner and suppresses tablet actions in PIN sessions", async () => {
    const get = vi.spyOn(call, "get").mockResolvedValue({ message: { has_permission: true } });
    try {
      mockPosProfile.value = { name: "Main Grill POS", floor_pin_login: false, can_configure_floor_login: false };
      const view = () => <BrowserRouter><ApprovalPinProvider><Header /></ApprovalPinProvider></BrowserRouter>;
      const { rerender } = render(view());
      await userEvent.click(screen.getByRole("button", { name: /Test User/i }));
      expect(await screen.findByText("tablet_signin.owner_only")).toBeVisible();
      expect(screen.queryByText("header.staff_pins_disabled_hint")).toBeNull();
      mockPosProfile.value = { name: "Main Grill POS", floor_pin_login: true, is_pin_session: true };
      rerender(view());
      expect(screen.queryByText("header.staff_pins")).toBeNull();
      expect(screen.queryByText("header.pair_tablet")).toBeNull();
      expect(screen.getByText("tablet_signin.full_account")).toBeVisible();
    } finally {
      get.mockRestore();
    }
  });

  it("disables Staff PINs in the avatar menu when floor PIN sign-in is off and enables it when on", async () => {
    const getSpy = vi.spyOn(call, "get").mockImplementation(async (method: string) => {
      if (method === "frappe.client.has_permission") return { message: { has_permission: true } };
      return { message: [] };
    });
    try {
      mockPosProfile.value = { name: "Main Grill POS", floor_pin_login: false, can_configure_floor_login: true };
      const { rerender } = render(
        <BrowserRouter>
          <ApprovalPinProvider>
            <Header />
          </ApprovalPinProvider>
        </BrowserRouter>,
      );

      await userEvent.click(screen.getByRole("button", { name: /Test User/i }));
      const disabledBtn = await screen.findByRole("button", { name: "header.staff_pins" });
      expect(disabledBtn).toBeDisabled();
      expect(screen.getByText("header.staff_pins_disabled_hint")).toBeVisible();
      await userEvent.click(disabledBtn);
      expect(getSpy).not.toHaveBeenCalledWith("ury.ury_pos.floor_pin.pin_staff", expect.anything());
      expect(screen.queryByRole("dialog")).toBeNull();

      mockPosProfile.value = { name: "Main Grill POS", floor_pin_login: true };
      rerender(
        <BrowserRouter>
          <ApprovalPinProvider>
            <Header />
          </ApprovalPinProvider>
        </BrowserRouter>,
      );
      const enabledBtn = screen.getByRole("button", { name: "header.staff_pins" });
      expect(enabledBtn).toBeEnabled();
      expect(screen.queryByText("header.staff_pins_disabled_hint")).toBeNull();
    } finally {
      getSpy.mockRestore();
    }
  });

  it("renders G44 business date badge and Shift X/Z Report action when installed, hides when absent", async () => {
    // Absent: neither badge nor Shift Report menu item appears
    mockPosProfile.value = { name: "Main Grill POS", currency: "UGX" };
    const { rerender } = render(
      <BrowserRouter>
        <Header />
      </BrowserRouter>
    );
    expect(screen.queryByTestId("business-date-badge")).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: /Test User/i }));
    expect(screen.queryByText("header.shift_report")).toBeNull();

    // Present (siteops#8609 installed): badge displays business date & menu shows Shift Report
    mockPosProfile.value = {
      name: "Main Grill POS",
      currency: "UGX",
      active_business_date: "2026-11-24",
      active_opening_entry: "POS-OPE-001",
      shift_report_available: true,
    };
    rerender(
      <BrowserRouter>
        <Header />
      </BrowserRouter>
    );
    const badge = screen.getByTestId("business-date-badge");
    expect(badge).toBeInTheDocument();
    expect(badge.textContent).toContain("2026-11-24");
    expect(screen.getByText("header.shift_report")).toBeInTheDocument();
  });
});


it("renders the site logo with its configured accessible name", () => {
  vi.stubGlobal("frappe", { boot: { ury_brand: { name: "Example site", logo: "/files/site.png" } } });
  try {
    render(<BrowserRouter><Header /></BrowserRouter>);
    expect(screen.getByRole("img")).toHaveAttribute("src", "/files/site.png");
    expect(screen.getByRole("img")).toHaveAccessibleName("Example site");
  } finally { vi.unstubAllGlobals(); }
});

vi.mock("../lib/floor-session", async (original) => ({
  ...await original<typeof import("../lib/floor-session")>(),
  floorSignOut: vi.fn(),
}));

it("switches waiter directly on paired floor tills for transient operators", async () => {
  const { floorSignOut } = await import("../lib/floor-session");
  mockPosProfile.value = { custom_floor_stay_signed_in_roles: [{ role: "URY Manager" }] };
  mockUser.roles = ["URY Cashier"];
  const header = () => <BrowserRouter><Header /></BrowserRouter>;
  const { rerender } = render(header());
  const button = () => screen.queryByRole("button", { name: "header.switch_waiter" });
  try {
    expect(button()).toBeNull();
    window.floor_pad = { paired: true, till_open: true };
    rerender(header());
    for (const state of ["offline", "replaying"] as const) {
      queue[state] = true;
      rerender(header());
      expect(button()).toBeDisabled();
      queue[state] = false;
    }
    rerender(header());
    vi.mocked(floorSignOut).mockReturnValueOnce(new Promise(() => {}));
    await userEvent.click(button()!);
    expect(floorSignOut).toHaveBeenCalledOnce();
    expect(button()).toBeDisabled();
    mockUser.roles.push("URY Manager");
    rerender(header());
    expect(button()).toBeNull();
  } finally {
    queue.offline = queue.replaying = false;
    delete window.floor_pad;
    mockUser.roles = [];
  }
});
