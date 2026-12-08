import type { KpiStripProps } from "@ury/ui";
import userEvent from '@testing-library/user-event';
import { render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi, beforeEach } from "vitest";

vi.mock("@ury/ui", async (importOriginal) => ({
  ...await importOriginal<typeof import("@ury/ui")>(),
  Card: ({ children, padding }) => <div>{children}</div>,
  CardContent: ({ children }) => <div>{children}</div>,
  KpiStrip: ({ items }: KpiStripProps) => <div>{items.map(item => <div key={item.label}><span>{item.label}</span><span>{item.value}</span></div>)}</div>,
  AttentionFeed: () => <div>AttentionFeed</div>,
  cn: (...args) => args.filter(Boolean).join(" "),
}));

vi.mock('../store/root-store', () => ({
  useRootStore: (select?: (state: { user: { name: string } }) => unknown) => {
    const state = { user: { name: 'cashier@example.test' } };
    return select ? select(state) : state;
  },
}));

vi.mock("../store/pos-store", () => ({
  usePOSStore: () => ({
    posProfile: { branch: "Kozhikode" },
  }),
}));

vi.mock("../lib/pos-closing-api", () => ({
  getOpenPosOpeningEntries: vi.fn().mockResolvedValue([]),
}));

vi.mock("../components/dashboard/InsightFeed", () => ({
  default: () => <div>InsightFeed</div>,
}));

vi.mock("../components/chat/AskBar", () => ({
  default: () => <div>AskBar</div>,
}));

vi.mock('../lib/realtime', () => ({
  getRealtimeSocket: async () => ({ on: vi.fn(), off: vi.fn() }),
}));

const { get } = vi.hoisted(() => ({ get: vi.fn() }));

vi.mock("@ury/core", () => ({
  getSessionUser: () => 'cashier@example.test',
  formatCurrency: (amount: number, currency?: string) => `${currency} ${amount}`,
  call: {
    get,
  },
}));

import Dashboard from "./Dashboard";

describe("Dashboard", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    get.mockResolvedValue({ message: {} });
  });

  it.each(['pending', 'failed', 'missing visibility', 'missing stats visibility'])('withholds financial KPIs for a %s shift', async state => {
    get.mockImplementation(async (method: string) => {
      if (method.endsWith('.get_dashboard_stats')) {
        return { message: { figures_hidden: state === 'missing stats visibility' ? undefined : false, orders_today: 4, todays_sales: 100,
          avg_order_value: 25, active_tables: 1, total_tables: 2, currency: 'USD' } };
      }
      if (method.endsWith('.get_shift_metrics')) {
        if (state === 'pending') return new Promise(() => {});
        if (state === 'failed') throw new Error('Shift unavailable');
        return { message: { sales: 100, currency: 'USD', figures_hidden: state === 'missing stats visibility' ? false : undefined } };
      }
      return { message: {} };
    });
    render(<Dashboard />);
    expect(await screen.findByText('Active Tables')).toBeInTheDocument();
    await waitFor(() => expect(get).toHaveBeenCalledWith(
      'ury.ury.api.ury_dashboard.get_shift_metrics', { branch: 'Kozhikode' },
    ));
    expect(screen.queryByText("Today's Sales")).not.toBeInTheDocument();
    expect(screen.queryByText('USD 100')).not.toBeInTheDocument();
  });

  it.each([
    { figures_hidden: true, todays_sales: 100, orders_today: 4, avg_order_value: 25 },
    { todays_sales: null, orders_today: null, avg_order_value: null },
  ])("shows occupancy alone for operational stats %#", async fields => {
    get.mockImplementation(async method => ({
      message: method === "ury.ury.api.ury_dashboard.get_dashboard_stats"
        ? { ...fields, active_tables: 2, total_tables: 5 } : {},
    }));
    render(<Dashboard />);
    expect(await screen.findByText("Active Tables")).toBeInTheDocument();
    expect(screen.getByText(/2 \/ 5/)).toBeInTheDocument();
    for (const label of ["Today's Sales", "Orders Today", "Avg. Order Value", "Could not load stats"]) {
      expect(screen.queryByText(label)).not.toBeInTheDocument();
    }
  });

  it("renders manager order count and each currency in a mixed scope", async () => {
    get.mockImplementation(async method => ({ message: method.endsWith(".get_dashboard_stats")
      ? { figures_hidden: false, orders_today: 5, todays_sales: null, avg_order_value: null,
          active_tables: 1, total_tables: 4, currency_breakdown: [
            { currency: "AED", sales: 30, avg_order_value: 10 },
            { currency: "OMR", sales: 8, avg_order_value: 4 },
          ] } : { figures_hidden: false } }));
    render(<Dashboard />);
    expect(await screen.findByText("Orders Today")).toBeInTheDocument();
    expect(screen.getByText("5")).toBeInTheDocument();
    expect(screen.getByText(/AED 30.*OMR 8/)).toBeInTheDocument();
    expect(screen.getByText(/AED 10.*OMR 4/)).toBeInTheDocument();
  });

  it.each([[true, false], [false, true], [false, false]])(
    "respects summary hidden=%s and shift hidden=%s for shift amounts", async (summaryHidden, shiftHidden) => {
      const hidden = summaryHidden || shiftHidden;
      get.mockImplementation(async method => ({ message:
        method.endsWith(".get_dashboard_stats") ? { figures_hidden: summaryHidden, orders_today: 4, todays_sales: 100, avg_order_value: 25, active_tables: 1, total_tables: 2 } :
        method.endsWith(".get_shift_metrics") ? { figures_hidden: shiftHidden, covers: 7,
          sales: hidden ? 999 : null, avg_per_cover: hidden ? 333 : null, currency_breakdown: [
            { currency: "USD", sales: 40, avg_per_cover: 20 }, { currency: "EUR", sales: 12, avg_per_cover: 4 },
          ] } : {} }));
      render(<Dashboard />);
      expect(await screen.findByText("Covers")).toBeInTheDocument();
      if (hidden) {
        expect(screen.queryByText("Orders Today")).not.toBeInTheDocument();
        expect(screen.queryByText("Sales")).not.toBeInTheDocument();
        expect(screen.queryByText("Avg per Cover")).not.toBeInTheDocument();
      } else {
        expect(screen.getByText(/USD 40.*EUR 12/)).toBeInTheDocument();
        expect(screen.getByText(/USD 20.*EUR 4/)).toBeInTheDocument();
      }
    },
  );

  it.each(["EUR", "", "USD"])("compares USD sales only with a USD baseline (%s)", async currency => {
    get.mockImplementation(async method => ({ message:
      method.endsWith(".get_shift_metrics") ? { figures_hidden: false, sales: 40, covers: 2, avg_per_cover: 20, currency: "USD" } :
      method.endsWith(".get_baseline") ? { sample_days: 1, median_sales: 80, currency } : { figures_hidden: false },
    }));
    render(<Dashboard />);
    expect(await screen.findByText("USD 40")).toBeInTheDocument();
    expect(Boolean(screen.queryByText(/-50%/))).toBe(currency === "USD");
  });

  it("renders dashboard title components", async () => {
    render(<Dashboard />);

    await waitFor(() => {
      expect(screen.getByRole("heading", { level: 1, name: "Shift Overview" })).toBeInTheDocument();
    });
  });

  it("discloses the full native notification behind a compact headline", async () => {
    const subject = 'Long notification '.repeat(9).trim();
    vi.stubGlobal('fetch', vi.fn(async url => ({ ok: true, json: async () => ({
      message: String(url).includes('Notification+Log') ? [{ name: 'N1', for_user: 'cashier@example.test', subject, creation: '2026-01-01' }] : [],
    }) })));
    try {
      render(<Dashboard />);
      const full = await screen.findByText(subject);
      const details = full.closest('details');
      expect(details).not.toBeNull();
      expect(details).not.toHaveAttribute('open');
      expect(details!.querySelector('summary')!.textContent).toContain(subject.slice(0, 96).trimEnd() + '…');
    } finally { vi.unstubAllGlobals(); }
  });

  it.each(['Short notice', 'Long notification '.repeat(9).trim()])(
    'discloses the full subject and distinct safe notification body for %s', async (subject) => {
      const row: Record<string, string> = { name: 'N1', for_user: 'cashier@example.test', subject: `<b>${subject}</b>`,
        email_content: '<strong>Collect &amp; verify</strong><script>bad()</script>', creation: '2026-01-01' };
      const getList = vi.fn(async (url: string) => {
        const params = new URL(url, location.origin).searchParams;
        const fields: string[] = JSON.parse(params.get('fields') || '[]');
        const message = params.get('doctype') === 'Notification Log'
          ? [Object.fromEntries(fields.map(key => [key, row[key]]))] : [];
        return { ok: true, json: async () => ({ message }) };
      });
      vi.stubGlobal('fetch', getList);
      try {
        render(<Dashboard />);
        const body = await screen.findByText('Collect & verify');
        const details = body.closest('details')!;
        const summary = details.querySelector('summary')!;
        expect(summary.firstElementChild?.textContent).toBe(subject.length > 96 ? subject.slice(0, 96).trimEnd() + '…' : subject);
        expect(details.querySelector('p')?.textContent).toBe(subject);
        expect(details.querySelector('b, strong, script')).toBeNull();
        expect(details.textContent).not.toContain('bad()');
        expect(details).not.toHaveAttribute('open');
        summary.focus();
        expect(summary).toHaveFocus();
        await userEvent.click(summary);
        expect(details).toHaveAttribute('open');
        const requests = getList.mock.calls.map(([url]) => new URL(url, location.origin).searchParams)
          .filter(params => params.get('doctype') === 'Notification Log');
        expect(requests).toHaveLength(1);
        expect(JSON.parse(requests[0].get('filters') || '{}')).toEqual({ for_user: 'cashier@example.test' });
      } finally { vi.unstubAllGlobals(); }
    },
  );

  it("renders main panels", async () => {
    render(<Dashboard />);

    await waitFor(() => {
      expect(screen.getByText("InsightFeed")).toBeInTheDocument();
      expect(screen.getByText("AskBar")).toBeInTheDocument();
    });
  });

  it("loads with posProfile from store", async () => {
    render(<Dashboard />);

    await waitFor(() => {
      expect(screen.getByText("InsightFeed")).toBeInTheDocument();
    });
  });

  it("renders dashboard structure", () => {
    const { container } = render(<Dashboard />);
    expect(container.querySelector("div")).toBeTruthy();
  });
});
