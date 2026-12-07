import { render, screen, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { getUserRoles } from '@ury/core';
import App from './App';
import { uryDashboardService } from './services/dashboard';
import { departmentProfitabilityService } from './services/departmentProfitability';

vi.mock('@ury/core', async (importOriginal) => ({
  ...await importOriginal<typeof import('@ury/core')>(),
  call: Object.assign(vi.fn(async (method: string) => method.endsWith('get_wizard_status')
    ? { step1_complete: true, step2_complete: true }
    : { company: 'Test Co' }), { get: vi.fn().mockResolvedValue({ enabled: false }) }),
  getLoggedUser: vi.fn().mockResolvedValue('tester@example.com'),
  getUserRoles: vi.fn(),
}));

vi.mock('./components/layout/DashboardLayout', async () => ({
  default: (await import('react-router-dom')).Outlet,
}));
vi.mock('./context/BranchContext', () => ({
  useBranchContext: () => ({ activeBranch: { id: 'Main' }, selectedBranch: 'Main' }),
}));
vi.mock('./services/dashboard', () => ({
  uryDashboardService: {
    getDailyPnlSummary: vi.fn().mockResolvedValue({ exists: false }),
    getPlanStatus: vi.fn().mockResolvedValue({}),
    getCloseDayChecklist: vi.fn().mockResolvedValue({ items: [{ key: 'test', label: 'Review tills' }] }),
  },
}));
vi.mock('./services/departmentProfitability', () => ({
  departmentProfitabilityService: {
    getPlanVsActual: vi.fn().mockResolvedValue({ rows: [{ item_or_component: 'Soup', actual_qty: 17 }] }),
    getDepartmentProfitability: vi.fn().mockResolvedValue({ rows: [{ item_or_component: 'Soup', net_revenue: 420 }] }),
  },
}));
vi.mock('./services/departmentStock', () => ({
  departmentStockService: { listDepartments: vi.fn().mockResolvedValue([]) },
}));

function visit(path: string, roles: string[]) {
  vi.mocked(getUserRoles).mockResolvedValue({ roles, full_name: 'Test User' });
  render(<MemoryRouter basename="/ury" initialEntries={['/ury/' + path]}><App /></MemoryRouter>);
}

describe('report routes under SetupGuard', () => {
  beforeEach(() => vi.clearAllMocks());

  it.each(['URY Admin', 'URY Manager'])('opens day close for %s with a cashier role', async role => {
    visit('close-day', [role, 'URY Cashier']);
    expect(await screen.findByText('Review tills')).toBeInTheDocument();
    expect(uryDashboardService.getDailyPnlSummary).toHaveBeenCalledTimes(role === 'URY Manager' ? 1 : 0);
  });

  it.each(['Chef', 'URY Manager'])('opens profitability with scoped columns for %s with a cashier role', async role => {
    visit('department-profitability', [role, 'URY Cashier']);
    const table = within(await screen.findByTestId('profitability-table'));
    expect(table.getByText('Soup')).toBeInTheDocument();
    expect(within(screen.getByTestId('plan-vs-actual-table')).getByText('17')).toBeInTheDocument();
    expect(!!table.queryByText('Net Revenue')).toBe(role === 'URY Manager');
    expect(!!table.queryByText('420.00')).toBe(role === 'URY Manager');
    expect(!!table.queryByText('Posted Cost')).toBe(role === 'URY Manager');
  });

  describe.each(['URY Cashier', 'URY Captain'])('%s alone', role => {
    it.each(['close-day', 'department-profitability'])('denies %s before requesting reports', async path => {
      visit(path, [role]);
      expect(await screen.findByRole('heading', { name: 'Access Denied' })).toBeInTheDocument();
      expect(uryDashboardService.getDailyPnlSummary).not.toHaveBeenCalled();
      expect(uryDashboardService.getCloseDayChecklist).not.toHaveBeenCalled();
      expect(departmentProfitabilityService.getDepartmentProfitability).not.toHaveBeenCalled();
    });
  });
});
