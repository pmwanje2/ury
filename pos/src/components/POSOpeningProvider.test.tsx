import 'fake-indexeddb/auto';
import { render, screen, waitFor, fireEvent } from "@testing-library/react";
import { describe, expect, it, vi, beforeEach } from "vitest";
import POSOpeningProvider from "./POSOpeningProvider";

let mockSearch = "";
let mockPathname = "/register";

vi.mock("react-router-dom", async () => {
  const actual = await vi.importActual("react-router-dom");
  return {
    ...actual,
    useLocation: () => ({ pathname: mockPathname, search: mockSearch }),
  };
});

const {
  mockCheckPOSOpening,
  mockValidatePOSClose,
  mockGetChecklist,
  mockFetchPosProfile,
  mockFetchAvailableOutlets,
  mockPosProfile,
} = vi.hoisted(() => ({
  mockCheckPOSOpening: vi.fn(),
  mockValidatePOSClose: vi.fn(),
  mockGetChecklist: vi.fn(),
  mockFetchPosProfile: vi.fn(),
  mockFetchAvailableOutlets: vi.fn(),
  // Stable identity: a fresh object per render would re-trigger the
  // provider's posProfile effect on every state change and re-run
  // checkPOSStatus mid-assertion.
  mockPosProfile: { name: "POS-001", company: "Test", custom_daily_pos_close: 0 },
}));

vi.mock("../lib/pos-opening-api", () => ({
  checkPOSOpening: mockCheckPOSOpening,
  validatePOSClose: mockValidatePOSClose,
  parseFrappeError: (error: any) => {
    if (error?.httpStatus === 403) return "Permission denied";
    return null;
  },
  POSOpeningEntryRef: {},
}));

vi.mock("../lib/checklist-api", () => ({
  getChecklist: mockGetChecklist,
}));

vi.mock("./POSOpeningDialog", () => ({
  default: ({ state }: any) => <div data-testid="opening-dialog">{state}</div>,
}));

vi.mock("./POSOpeningScreen", () => ({
  default: ({ onSuccess }: any) => (
    <div data-testid="opening-screen">
      <button onClick={() => onSuccess()}>Open</button>
    </div>
  ),
}));

vi.mock("./ChecklistGateDialog", () => ({
  default: ({ onComplete }: any) => (
    <div data-testid="checklist-dialog">
      <button onClick={() => onComplete()}>Complete</button>
    </div>
  ),
}));

vi.mock("./POSClosingDialog", () => ({
  default: ({requiredOpeningId}: {requiredOpeningId?: string}) => <div data-testid="closing-dialog">{requiredOpeningId || 'Closing'}</div>,
}));

vi.mock("../store/pos-store", () => ({
  usePOSStore: () => ({
    posProfile: mockPosProfile,
    showVoluntaryClosing: false,
    setShowVoluntaryClosing: vi.fn(),
    fetchPosProfile: mockFetchPosProfile,
    fetchAvailableOutlets: mockFetchAvailableOutlets,
  }),
}));

vi.mock("../store/root-store", () => ({
  useRootStore: () => ({
    user: { name: "user1", roles: ["System Manager"] },
  }),
}));

vi.mock("../i18n", () => ({
  t: (key: string) => key,
}));

describe("POSOpeningProvider", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockCheckPOSOpening.mockReset();
    mockValidatePOSClose.mockReset();
    mockSearch = "";
    mockPathname = "/register";
    mockGetChecklist.mockResolvedValue({ logStatus: "Complete" });
  });

  it("opens the exact shift from a Close Day deep link", async () => {
    mockPathname = "/";
    mockSearch = "?close_opening=OPEN%201";
    render(<POSOpeningProvider><div>Workspace</div></POSOpeningProvider>);
    expect(await screen.findByTestId("closing-dialog")).toHaveTextContent("OPEN 1");
  });

  it("renders loading state initially", () => {
    mockCheckPOSOpening.mockImplementation(() => new Promise(() => {}));

    render(
      <POSOpeningProvider>
        <div>Test Content</div>
      </POSOpeningProvider>
    );

    expect(screen.getByText(/common.checking_pos_status/i)).toBeInTheDocument();
  });

  it("renders children when no blocking state", async () => {
    mockCheckPOSOpening.mockResolvedValueOnce({
      message: [{ name: "OPEN-001", company: "Test", pos_profile: "POS-001", period_start_date: "2024-01-01" }],
    });
    mockValidatePOSClose.mockResolvedValueOnce({ message: "Success" });

    render(
      <POSOpeningProvider>
        <div>Test Content</div>
      </POSOpeningProvider>
    );

    await waitFor(() => {
      expect(screen.getByText("Test Content")).toBeInTheDocument();
    }, { timeout: 2000 });
  });

  it("shows opening screen when no existing entry", async () => {
    mockCheckPOSOpening.mockResolvedValueOnce({ message: 1 });
    mockValidatePOSClose.mockResolvedValueOnce({ message: "Success" });

    render(
      <POSOpeningProvider>
        <div>Test Content</div>
      </POSOpeningProvider>
    );

    await waitFor(() => {
      expect(screen.getByTestId("opening-screen")).toBeInTheDocument();
    });
  });

  it("shows opening screen when check_opening_entry returns an empty list (ERPNext v16)", async () => {
    // v16's check_opening_entry returns [] where older versions returned 1;
    // both must land on the opening screen, not on a bare content render.
    mockCheckPOSOpening.mockResolvedValueOnce({ message: [] });
    mockValidatePOSClose.mockResolvedValueOnce({ message: "Success" });

    render(
      <POSOpeningProvider>
        <div>Test Content</div>
      </POSOpeningProvider>
    );

    await waitFor(() => {
      expect(screen.getByTestId("opening-screen")).toBeInTheDocument();
    });
    expect(screen.queryByText("Test Content")).not.toBeInTheDocument();
  });

  it("gates the opening screen on a pending Opening checklist when check_opening_entry returns [] (ERPNext v16)", async () => {
    mockCheckPOSOpening.mockResolvedValue({ message: [] });
    mockValidatePOSClose.mockResolvedValue({ message: "Success" });
    mockGetChecklist
      .mockResolvedValueOnce({ logStatus: null })
      .mockResolvedValue({ logStatus: "Complete" });

    render(
      <POSOpeningProvider>
        <div>Test Content</div>
      </POSOpeningProvider>
    );

    await waitFor(() => {
      expect(screen.getByTestId("checklist-dialog")).toBeInTheDocument();
    });

    fireEvent.click(await screen.findByRole("button", { name: "Complete" }));
    await waitFor(() => {
      expect(screen.getByTestId("opening-screen")).toBeInTheDocument();
    });
  });

  it("gates the opening screen on a pending Opening checklist (no entry yet)", async () => {
    mockCheckPOSOpening.mockResolvedValue({ message: 1 });
    mockValidatePOSClose.mockResolvedValue({ message: "Success" });
    // First poll: checklist pending (role-based Dependent Checklist goal
    // without a Quality Review). After completion: Complete.
    mockGetChecklist
      .mockResolvedValueOnce({ logStatus: null })
      .mockResolvedValue({ logStatus: "Complete" });

    render(
      <POSOpeningProvider>
        <div>Test Content</div>
      </POSOpeningProvider>
    );

    await waitFor(() => {
      expect(screen.getByTestId("checklist-dialog")).toBeInTheDocument();
    });
    expect(screen.queryByTestId("opening-screen")).not.toBeInTheDocument();

    // Completing the checklist re-runs the status check and lands on the
    // opening screen.
    fireEvent.click(await screen.findByRole("button", { name: "Complete" }));
    await waitFor(() => {
      expect(screen.getByTestId("opening-screen")).toBeInTheDocument();
    });
  });

  it("shows dialog when permission denied", async () => {
    mockCheckPOSOpening.mockRejectedValueOnce({ httpStatus: 403 });

    render(
      <POSOpeningProvider>
        <div>Test Content</div>
      </POSOpeningProvider>
    );

    await waitFor(() => {
      expect(screen.getByTestId("opening-dialog")).toBeInTheDocument();
    });
  });

  it("handles cross-company open error", async () => {
    mockCheckPOSOpening.mockResolvedValueOnce({
      message: [{ name: "OPEN-001", company: "Other", pos_profile: "POS-001", period_start_date: "2024-01-01" }],
    });

    render(
      <POSOpeningProvider>
        <div>Test Content</div>
      </POSOpeningProvider>
    );

    await waitFor(() => {
      expect(screen.getByTestId("opening-dialog")).toBeInTheDocument();
    });
  });

  it("does not show opening screen on /dashboard when no existing entry", async () => {
    mockPathname = "/dashboard";
    mockCheckPOSOpening.mockResolvedValueOnce({ message: 1 });
    mockValidatePOSClose.mockResolvedValueOnce({ message: "Success" });

    render(
      <POSOpeningProvider>
        <div>Dashboard Content</div>
      </POSOpeningProvider>
    );

    await waitFor(() => {
      expect(screen.getByText("Dashboard Content")).toBeInTheDocument();
    });
    expect(screen.queryByTestId("opening-screen")).not.toBeInTheDocument();
  });

  it("does not show blocking dialog on /dashboard when daily close pending", async () => {
    mockPathname = "/dashboard";
    mockCheckPOSOpening.mockResolvedValueOnce({ message: 1 });
    mockValidatePOSClose.mockResolvedValueOnce({ message: "Failed" });
    mockPosProfile.custom_daily_pos_close = 1;

    render(
      <POSOpeningProvider>
        <div>Dashboard Content</div>
      </POSOpeningProvider>
    );

    await waitFor(() => {
      expect(screen.getByText("Dashboard Content")).toBeInTheDocument();
    });
    expect(screen.queryByTestId("opening-dialog")).not.toBeInTheDocument();
    mockPosProfile.custom_daily_pos_close = 0;
  });

  it("shows opening screen when accessing /tables without existing entry", async () => {
    mockPathname = "/tables";
    mockCheckPOSOpening.mockResolvedValueOnce({ message: 1 });
    mockValidatePOSClose.mockResolvedValueOnce({ message: "Success" });

    render(
      <POSOpeningProvider>
        <div>Tables Content</div>
      </POSOpeningProvider>
    );

    await waitFor(() => {
      expect(screen.getByTestId("opening-screen")).toBeInTheDocument();
    });
    expect(screen.queryByText("Tables Content")).not.toBeInTheDocument();
  });

  it("shows opening screen when accessing /orders without existing entry", async () => {
    mockPathname = "/orders";
    mockCheckPOSOpening.mockResolvedValueOnce({ message: 1 });
    mockValidatePOSClose.mockResolvedValueOnce({ message: "Success" });

    render(
      <POSOpeningProvider>
        <div>Orders Content</div>
      </POSOpeningProvider>
    );

    await waitFor(() => {
      expect(screen.getByTestId("opening-screen")).toBeInTheDocument();
    });
    expect(screen.queryByText("Orders Content")).not.toBeInTheDocument();
  });
});

beforeEach(() => {
  mockValidatePOSClose.mockResolvedValue({ message: 'Success' });
});

describe('offline opening confirmation', () => {
  const profile = mockPosProfile as typeof mockPosProfile & { ury_offline_capture?: number };
  const opening = { name: 'OPEN-1', pos_profile: profile.name, company: profile.company };
  const workspace = <POSOpeningProvider><div>Register</div></POSOpeningProvider>;
  beforeEach(() => {
    sessionStorage.clear();
    mockPathname = '/register';
    mockGetChecklist.mockResolvedValue({ logStatus: 'Complete' });
  });
  it.each([502, 503, 504, 520, 524, 403, 500])('reuses a confirmed opening only for a link failure (%i)', async (status) => {
    profile.ury_offline_capture = 1;
    mockCheckPOSOpening.mockResolvedValue({message: [opening]});
    const first = render(workspace);
    await screen.findByText('Register');
    first.unmount();
    mockCheckPOSOpening.mockRejectedValue({httpStatus: status});
    render(workspace);
    if ([403, 500].includes(status)) await screen.findByTestId('opening-dialog');
    else await screen.findByText('Register');
    delete profile.ury_offline_capture;
  });
  it('an authoritative closed opening invalidates the old confirmation before the next outage', async () => {
    profile.ury_offline_capture = 1;
    mockCheckPOSOpening.mockResolvedValue({message: [opening]});
    const first = render(workspace);
    await screen.findByText('Register');
    first.unmount();
    mockCheckPOSOpening.mockResolvedValue({message: []});
    const closed = render(workspace);
    await screen.findByTestId('opening-screen');
    closed.unmount();
    mockCheckPOSOpening.mockRejectedValue({httpStatus: 502});
    render(workspace);
    await screen.findByTestId('opening-dialog');
    delete profile.ury_offline_capture;
  });
});

it('a confirmed opening cannot be reused for another opening when its checklist times out', async () => {
  const profile = mockPosProfile as typeof mockPosProfile & {ury_offline_capture?: number};
  profile.ury_offline_capture = 1;
  const key = 'ury_offline_opening:user1';
  const old = {name: 'OPEN-OLD', company: 'Test', pos_profile: 'POS-001'};
  sessionStorage.setItem(key, JSON.stringify(old));
  mockCheckPOSOpening.mockResolvedValue({message: [{...old, name: 'OPEN-NEW'}]});
  mockGetChecklist.mockRejectedValue({httpStatus: 502});
  render(<POSOpeningProvider>Register</POSOpeningProvider>);
  await screen.findByTestId('opening-dialog');
  expect(sessionStorage.getItem(key)).toBeNull();
  delete profile.ury_offline_capture;
});

it('refreshes posProfile and availableOutlets immediately after opening a shift so active_business_date hydrates without reload', async () => {
  mockCheckPOSOpening
    .mockResolvedValueOnce({ message: [] })
    .mockResolvedValueOnce({
      message: [{ name: 'POS-OPE-NEW', company: 'Test', pos_profile: 'POS-001' }],
    });
  mockGetChecklist.mockResolvedValue({ logStatus: 'Complete' });

  render(
    <POSOpeningProvider>
      <div>POS Workspace</div>
    </POSOpeningProvider>
  );

  const openBtn = await screen.findByRole('button', { name: 'Open' });
  fireEvent.click(openBtn);

  await screen.findByText('POS Workspace');
  expect(mockFetchPosProfile).toHaveBeenCalledTimes(1);
  expect(mockFetchAvailableOutlets).toHaveBeenCalledTimes(1);
});

it('does not lock out a hotel profile with custom_daily_pos_close=1 when validatePOSClose returns null business_day_end_ms', async () => {
  mockPosProfile.custom_daily_pos_close = 1;
  try {
    mockCheckPOSOpening.mockResolvedValueOnce({
      message: [{ name: 'OPEN-HOTEL-1', company: 'Test', pos_profile: 'POS-001', period_start_date: '2026-12-18 06:00:00' }],
    });
    mockValidatePOSClose.mockResolvedValueOnce({
      message: 'Success',
      business_day_end_ms: null as any,
      night_audit_controlled: true,
    });

    render(
      <POSOpeningProvider>
        <div>Hotel POS Workspace</div>
      </POSOpeningProvider>
    );

    expect(await screen.findByText('Hotel POS Workspace')).toBeInTheDocument();
  } finally {
    mockPosProfile.custom_daily_pos_close = 0;
  }
});
