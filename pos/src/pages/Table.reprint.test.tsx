import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { expect, it, vi } from "vitest";
import Table from "./Table";

// Mock the API calls
const getRoomsMock = vi.fn();
const getTablesMock = vi.fn();
const getTableCountMock = vi.fn();
vi.mock("../lib/table-api", () => ({
  getRooms: (...args: any[]) => getRoomsMock(...args),
  getTables: (...args: any[]) => getTablesMock(...args),
  getTableCount: (...args: any[]) => getTableCountMock(...args),
  getVacantTablesForBranch: vi.fn().mockResolvedValue([]),
  mergeTablesBatch: vi.fn().mockResolvedValue(undefined),
  unmergeTables: vi.fn().mockResolvedValue(undefined),
  getActiveReservations: vi.fn().mockResolvedValue([]),
  checkTableReservation: vi.fn().mockResolvedValue(null),
  createTableReservation: vi.fn().mockResolvedValue({}),
  getBranchReservationSettings: vi.fn().mockResolvedValue({
    enable_reservation: 0,
    buffer_time: 30,
    grace_period: 15,
    avg_table_time_last_day: 0,
    avg_table_time_last_week: 0,
    calculated_duration: 90,
  }),
}));

// Mock table utilities
vi.mock("../lib/table-utils", () => ({
  getMergeGroupMembers: vi.fn(() => []),
  formatMergedTableLabelFromGroup: vi.fn(() => ""),
  getTableRenderGroups: (tables: any[]) => tables.map((t) => [t]),
  sortTablesByMergeGroups: (tables: any[]) => tables,
  formatReservationTime: vi.fn(() => ""),
  isReservationLockWindowActive: vi.fn(() => false),
}));

// Mock order API
vi.mock("../lib/order-api", () => ({
  getTableOrder: vi.fn().mockResolvedValue({ message: {name:"INV"} }),
  captainTransfer: vi.fn().mockResolvedValue(undefined),
  tableTransfer: vi.fn().mockResolvedValue(undefined),
}));

// Mock print API
vi.mock("../lib/print", () => ({
  printOrder: vi.fn().mockResolvedValue(undefined),
}));

vi.mock("../lib/invoice-api", () => ({
  searchPosInvoice: vi.fn().mockResolvedValue({data:[{name:'INV', status:'Draft', invoice_printed:0}]}),
  resolvePrintFormat: vi.fn(() => "Thermal"),
}));

// Mock stores
const mockPosStore = {
  posProfile: { name: "POS-001", branch: "Kozhikode", print_format: "Thermal" },
  setSelectedTable: vi.fn(),
  setSelectedOrderType: vi.fn(),
};

const mockRootStore = {
  user: { name: "user1", roles: [] },
};

vi.mock("../store/pos-store", () => ({
  usePOSStore: () => mockPosStore,
}));

vi.mock("../store/root-store", () => ({
  useRootStore: (select: (state: typeof mockRootStore) => unknown) => select(mockRootStore),
}));

// Mock react-router-dom
const navigateMock = vi.fn();
vi.mock("react-router-dom", () => ({
  useNavigate: () => navigateMock,
}));

// Mock core functions
vi.mock("@ury/core", () => ({
  call: {get: vi.fn()},
  formatCurrency: (amount: number) => `Rs. ${amount}`,
  canCaptainTransfer: vi.fn(() => false),
  isUserRestrictedFromTableOrders: vi.fn(() => false),
}));

// Mock UI components
vi.mock("@ury/ui", () => ({
  Spinner: () => <div data-testid="spinner">Loading...</div>,
  Button: ({ children, onClick, ...props }: any) => (
    <button onClick={onClick} {...props}>
      {children}
    </button>
  ),
  Badge: ({ children }: any) => <span data-testid="badge">{children}</span>,
  showToast: {
    info: vi.fn(),
    success: vi.fn(),
    error: vi.fn(),
  },
  Card: ({ children }: any) => <div data-testid="card">{children}</div>,
  CardContent: ({ children }: any) => <div>{children}</div>,
}));

// Mock dialog components
vi.mock("../components/TableMergeDialog", () => ({
  default: () => <div data-testid="merge-dialog" />,
}));

vi.mock("../components/TableUnmergeDialog", () => ({
  default: () => <div data-testid="unmerge-dialog" />,
}));

vi.mock("../components/TableTransferDialog", () => ({
  default: () => <div data-testid="transfer-dialog" />,
}));

vi.mock("../components/CaptainTransferDialog", () => ({
  default: () => <div data-testid="captain-transfer-dialog" />,
}));

vi.mock("../components/TableCard", () => ({
  default: ({ table, onPrint, onPay }: any) => (
    <div data-testid={`table-${table.name}`} onClick={onPrint}>
      {table.name}<button onClick={e => {e.stopPropagation(); onPay();}}>Pay {table.name}</button>
    </div>
  ),
  TABLE_STATE_STYLES: {},
}));

vi.mock("../components/LayoutView", () => ({
  default: ({ selectedRoom }: { selectedRoom: string }) => <div data-testid="layout-view">{selectedRoom}</div>,
}));

vi.mock("../components/MergeLinkConnector", () => ({
  default: () => null,
}));

// Mock i18n
vi.mock("../i18n", () => ({
  t: (key: string) => key,
}));

// Mock data constants
vi.mock("../data/order-types", () => ({
  DINE_IN: "DINE_IN",
}));

function getSetup() {
  vi.clearAllMocks();
    getRoomsMock.mockResolvedValue([
      { name: "Main Hall", branch: "Kozhikode" },
      { name: "VIP", branch: "Kozhikode" },
    ]);
    getTableCountMock.mockResolvedValue(5);
    getTablesMock.mockResolvedValue([
      { name: "T1", occupied: 0, restaurant_room: "Main Hall" },
      { name: "T2", occupied: 1, restaurant_room: "Main Hall" },
    ]);
}
import { call } from '@ury/core';
import { showToast } from '@ury/ui';
import { getTableOrder } from '../lib/order-api';
import { billJobKey, pendingJobs, replaceJobs } from '../lib/pending-bill-jobs';
import { printOrder } from '../lib/print';
vi.mock('../components/ManagerApproval', () => ({default: ({open, approverMode, onApproved, onCancel}: any) => open ? <div role="dialog">
  <button onClick={() => onApproved(approverMode === 'self' ? {reason:'REPRINT-GUEST'} : {reason:'REPRINT-GUEST', token:'signed'})}>{approverMode}</button>
  <button onClick={onCancel}>Cancel print</button></div> : null}));
const first = {printed:false, next_print_number:1, is_reprint:false, requires_reason:false, approval:'none', reasons:[]};
const repeat = {...first, printed:true, next_print_number:2, is_reprint:true, requires_reason:true, approval:'self'};

it.each(['first','repeat','race','cancel'])('guards Table printing for %s', async scenario => {
  vi.clearAllMocks();
  getSetup();
  const print = vi.mocked(printOrder).mockResolvedValue('network');
  if (scenario === 'race') print.mockRejectedValueOnce(new Error('[POS-REASON-REQUIRED]'));
  vi.mocked(call.get).mockImplementation(async () => ({message:
    scenario === 'first' || (scenario === 'race' && !print.mock.calls.length) ? first : repeat}));
  render(<Table />);
  fireEvent.click(await screen.findByTestId('table-T2'));
  if (scenario !== 'first') {
    const approve = await screen.findByRole('button',{name:'self'});
    expect(print).toHaveBeenCalledTimes(scenario === 'race' ? 1 : 0);
    fireEvent.click(scenario === 'cancel' ? screen.getByText('Cancel print') : approve);
    if (scenario === 'cancel') {
      await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
      expect(print).not.toHaveBeenCalled();
      return;
    }
  }
  await waitFor(() => expect(print).toHaveBeenCalledTimes(scenario === 'race' ? 2 : 1));
  if (scenario !== 'first') expect(print.mock.lastCall?.[0].reason).toBe('REPRINT-GUEST');
  expect(call.get).toHaveBeenCalledWith('ury.ury_pos.floor_actions.bill_print_state', expect.objectContaining({invoice:'INV'}));
});

it('hands the active unprinted check to Orders for floor Pay', async () => {
  getSetup();
  render(<Table />);
  fireEvent.click(await screen.findByText('Pay T2'));
  await waitFor(() => expect(navigateMock).toHaveBeenCalledWith('/orders', {state: {floorPaymentCheck: expect.objectContaining({name:'INV', invoice_printed:0})}}));
});


it('releases the table print lock after five seconds and keeps the stalled invoice reserved', async () => {
  getSetup();
  const ids = ['stalled-job'];
  const key = billJobKey('INV', 'POS-001', 'user1');
  replaceJobs(key, undefined, ids);
  vi.mocked(getTableOrder).mockResolvedValueOnce({message: {name: 'INV'}} as Awaited<ReturnType<typeof getTableOrder>>)
    .mockResolvedValueOnce({message: {name: 'OTHER'}} as Awaited<ReturnType<typeof getTableOrder>>);
  vi.mocked(call.get).mockImplementation(async name => name.endsWith('get_print_job_status')
    ? new Promise<never>(() => {}) : {message: first});
  vi.mocked(printOrder).mockResolvedValue('network');
  render(<Table />);
  const stalled = await screen.findByTestId('table-T2');
  vi.useFakeTimers();
  try {
    await act(async () => fireEvent.click(stalled));
    expect(call.get).toHaveBeenCalledWith(expect.stringContaining('get_print_job_status'), {invoice: 'INV', print_job_id: ids[0]});
    await act(async () => vi.advanceTimersByTimeAsync(5000));
    expect(showToast.info).toHaveBeenCalledWith('payment.bill_pending');
    expect(pendingJobs(key)).toBe(ids);
    expect(printOrder).not.toHaveBeenCalled();
    await act(async () => fireEvent.click(screen.getByTestId('table-T1')));
    expect(printOrder).toHaveBeenCalledWith(expect.objectContaining({orderId: 'OTHER'}));
    expect(pendingJobs(key)).toBe(ids);
  } finally { vi.useRealTimers(); replaceJobs(key, ids); }
});
