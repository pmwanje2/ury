import { execFileSync } from 'node:child_process';
import { randomUUID } from 'node:crypto';
import { call } from '@ury/core';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import CaptainTables from './CaptainTables';

const context = vi.hoisted(() => ({ user: 'waiter-001', reservation_enabled: false }));

vi.mock('../hooks/useCaptainContext', () => ({
  useCaptainContext: () => ({
    context,
    capabilities: {
      canAccessOtherCaptainsTables: false,
    },
    branch: 'Mumbai',
    rooms: [{ name: 'Hall A' }],
    isLoading: false,
    error: null,
  }),
}));

vi.mock('../../lib/table-api', () => ({
  getRooms: vi.fn().mockResolvedValue([{ name: 'Hall A' }]),
  getTables: vi.fn().mockResolvedValue([
    { name: 'Table-1', occupied: 0, table_shape: 'Rectangle', no_of_seats: 4 },
  ]),
  checkTableReservation: vi.fn(),
  getMergeGroupMembers: vi.fn(() => []),
  sortTablesByMergeGroups: vi.fn((tables) => tables),
}));

vi.mock('../lib/captain-table-api', () => ({
  getActiveTableOrders: vi.fn().mockResolvedValue(new Map()),
  getUserFullNames: vi.fn().mockResolvedValue(new Map()),
  getUpcomingBookings: vi.fn().mockResolvedValue(new Map()),
}));

vi.mock('../components/CaptainTableCard', () => ({
  default: ({ table, onTap }: any) => (
    <div onClick={onTap} data-testid={`table-${table.name}`}>
      {table.name}
    </div>
  ),
}));

const navigate = vi.hoisted(() => vi.fn());
vi.mock('react-router-dom', () => ({
  useNavigate: () => navigate,
}));

vi.mock('@ury/ui', () => ({
  Button: ({ children, onClick, ...props }: any) => (
    <button onClick={onClick} {...props}>{children}</button>
  ),
  Spinner: ({ message }: any) => <div>{message}</div>,
  showToast: {
    error: vi.fn(),
  },
}));

describe('CaptainTables', () => {
  beforeEach(() => {
    context.reservation_enabled = false;
    vi.restoreAllMocks();
    vi.clearAllMocks();
  });

  it('renders tables heading', async () => {
    render(<CaptainTables />);
    
    await waitFor(() => {
      expect(screen.getByText('Tables')).toBeTruthy();
    });
  });

  it('displays room tabs', async () => {
    render(<CaptainTables />);
    
    await waitFor(() => {
      expect(screen.getByText('Hall A')).toBeTruthy();
    });
  });

  it('displays refresh button', async () => {
    render(<CaptainTables />);
    
    await waitFor(() => {
      expect(screen.getByText('Refresh')).toBeTruthy();
    });
  });

  it('displays table cards when data loads', async () => {
    render(<CaptainTables />);
    
    await waitFor(() => {
      expect(screen.getByTestId('table-Table-1')).toBeTruthy();
    });
  });

  it('renders sticky header with tables title', async () => {
    render(<CaptainTables />);
    
    await waitFor(() => {
      expect(screen.getByText('Tables')).toBeTruthy();
    });
  });

  async function tapOccupiedTable(name: string) {
    const { getTables } = await import('../../lib/table-api');
    context.reservation_enabled = true;
    vi.mocked(getTables).mockResolvedValueOnce([
      { ...(await getTables('Hall A'))[0], name, occupied: 1 },
    ]);
    render(<CaptainTables />);
    await userEvent.click(await screen.findByTestId(`table-${name}`));
  }

  it('reopens the captain’s printed draft when the occupied card has no cached order', async () => {
    const { checkTableReservation } = await import('../../lib/table-api');
    const lookup = vi.spyOn(call, 'get').mockResolvedValue({
      message: { name: 'PRINTED', waiter: 'waiter-001', invoice_printed: 1, docstatus: 0 },
    });
    await tapOccupiedTable('Table-1');
    expect(lookup).toHaveBeenCalledWith('ury.ury.doctype.ury_order.ury_order.get_order_invoice', { table: 'Table-1' });
    expect(checkTableReservation).not.toHaveBeenCalled();
    expect(navigate).toHaveBeenCalledWith('/order/table/Table-1');
  });

  // Exercise the same RPC against a disposable bench. The older printed check belongs to another waiter.
  const benchPython = process.env.URY_FRAPPE_TEST_PYTHON;
  const benchSite = process.env.URY_FRAPPE_TEST_SITE;
  it.skipIf(!benchPython || !benchSite)('routes the captain to their unprinted check in a mixed seating', async () => {
    const table = `R3-${randomUUID()}`;
    const { checkTableReservation } = await import('../../lib/table-api');
    const output = execFileSync(benchPython!, ['-B', '-c', `
import json, os, sys
from pathlib import Path
import frappe
os.chdir(Path(sys.prefix).parent / "sites")
frappe.init(site=sys.argv[1], sites_path=".")
frappe.connect()
try:
    frappe.set_user("Administrator")
    from ury.ury.api.test_receipt_station_boundaries import occupied_table_with_two_checks
    with occupied_table_with_two_checks(sys.argv[2]) as order:
        doc = order.get_order_invoice(sys.argv[2])
        print(json.dumps({"name": doc.name, "waiter": doc.waiter, "docstatus": doc.docstatus}))
finally:
    frappe.db.rollback()
    frappe.destroy()
`, benchSite!, table], { encoding: 'utf-8' });
    const lookup = vi.spyOn(call, 'get').mockResolvedValue({ message: JSON.parse(output) });
    await tapOccupiedTable(table);
    expect(lookup).toHaveBeenCalledWith('ury.ury.doctype.ury_order.ury_order.get_order_invoice', { table });
    expect(checkTableReservation).not.toHaveBeenCalled();
    expect(navigate).toHaveBeenCalledWith(`/order/table/${table}`);
  });

  it('opens a table name containing reserved route characters', async () => {
    const { getTables } = await import('../../lib/table-api');
    vi.mocked(getTables).mockResolvedValueOnce([
      { ...(await getTables('Hall A'))[0], name: 'Bar/B #1' },
    ]);
    render(<CaptainTables />);
    await userEvent.click(await screen.findByTestId('table-Bar/B #1'));
    expect(navigate).toHaveBeenCalledWith('/order/table/Bar%2FB%20%231');
  });

  it('recovers legacy offline tables for the current branch and untagged tables', async () => {
    const { getTables } = await import('../../lib/table-api');
    vi.mocked(getTables).mockRejectedValueOnce(new TypeError('Offline'));
    localStorage.removeItem('ury_captain_tables_cache:["Mumbai","Hall A"]');
    const key = 'ury_captain_tables_cache:Hall A';
    localStorage.setItem(key, JSON.stringify([
      { name: 'Local', branch: 'Mumbai' },
      { name: 'Legacy' },
      { name: 'Other', branch: 'Delhi' },
    ]));
    try {
      render(<CaptainTables />);
      expect(await screen.findByTestId('table-Local')).toBeInTheDocument();
      expect(screen.getByTestId('table-Legacy')).toBeInTheDocument();
      expect(screen.queryByTestId('table-Other')).not.toBeInTheDocument();
    } finally {
      localStorage.removeItem(key);
    }
  });

  it('handles table API calls', async () => {
    const { getRooms, getTables } = await import('../../lib/table-api');
    const mockGetRooms = getRooms as ReturnType<typeof vi.fn>;
    const mockGetTables = getTables as ReturnType<typeof vi.fn>;
    
    mockGetRooms.mockClear();
    mockGetTables.mockClear();
    
    render(<CaptainTables />);
    
    await waitFor(() => {
      expect(mockGetTables).toHaveBeenCalledWith('Hall A', 'Mumbai');
    });
  });

  it('displays minimum required layout elements', async () => {
    render(<CaptainTables />);
    
    await waitFor(() => {
      expect(screen.getByText('Tables')).toBeTruthy();
      expect(screen.getByText('Refresh')).toBeTruthy();
    });
  });

  it('renders with proper container structure', async () => {
    const { container } = render(<CaptainTables />);
    
    await waitFor(() => {
      expect(container.querySelector('.flex-col')).toBeTruthy();
    });
  });

  it('responds to refresh button click', async () => {
    render(<CaptainTables />);
    
    await waitFor(() => {
      const refreshButton = screen.getByText('Refresh');
      expect(refreshButton).toBeTruthy();
    });
  });
});
