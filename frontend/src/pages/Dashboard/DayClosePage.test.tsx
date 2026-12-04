import { describe, expect, it, vi, beforeEach } from 'vitest';
import { cleanup, render, screen, waitFor } from '@testing-library/react';
import DayClosePage from './DayClosePage';
import { uryDashboardService } from '../../services/dashboard';

vi.mock('../../context/BranchContext', () => ({
  useBranchContext: () => ({
    activeBranchId: 'Kozhikode',
    selectedBranch: 'Kozhikode',
    activeBranch: { id: 'Kozhikode', name: 'Kozhikode' },
  }),
}));

vi.mock('@ury/core', async (importOriginal) => {
  const actual = await importOriginal<any>();
  return {
    ...actual,
    call: vi.fn().mockImplementation(async (method: string) => {
      if (method === 'frappe.client.get_value') {
        return { message: { company: 'TestCompany' }, company: 'TestCompany' };
      }
      return { message: [] };
    }),
    getLoggedUser: vi.fn().mockResolvedValue('test@example.com'),
    getUserRoles: vi.fn().mockResolvedValue({ roles: ['System Manager'], full_name: 'Test User' }),
  };
});

vi.mock('@ury/ui', async (importOriginal) => {
  const actual = await importOriginal<any>();
  return {
    ...actual,
    showToast: {
      error: vi.fn(),
      success: vi.fn(),
      warning: vi.fn(),
      info: vi.fn(),
    },
  };
});

vi.mock('../../services/dashboard', async (importOriginal) => {
  const actual = await importOriginal<any>();
  return {
    ...actual,
    uryDashboardService: {
      getDailyPnlSummary: vi.fn().mockResolvedValue(null),
      getPlanStatus: vi.fn().mockResolvedValue(null),
      getCloseDayChecklist: vi.fn().mockResolvedValue({ items: ['void_review', 'void_dispositions'].map(key => ({
        key, label: key, count: 1, blocking: false, href: '/' + key,
      })), open_tills: [{
        name: 'OPEN-1', pos_profile: 'Till', user: 'jane', user_full_name: 'Jane', period_start_date: '2026-09-03 15:07:00',
        open_checks_count: 2, close_url: '/pos?close_opening=OPEN-1',
      }] }),
    },
  };
});

vi.mock('../../services/departmentProfitability', async (importOriginal) => {
  const actual = await importOriginal<any>();
  return {
    ...actual,
    departmentProfitabilityService: {
      getPlanVsActual: vi.fn().mockResolvedValue({ rows: [] }),
    },
  };
});

describe('DayClosePage', () => {
  beforeEach(() => {
    cleanup();
  });

  it('renders without crashing', async () => {
    render(<DayClosePage />);
    await waitFor(() => {
      expect(screen.getByTestId('day-close-page')).toBeInTheDocument();
    }, { timeout: 5000 });
  });

  it('links to the exact open shift', async () => {
    render(<DayClosePage />);
    await screen.findByText(new Date(2026, 8, 3, 15, 7).toLocaleString(undefined, {dateStyle: 'medium', timeStyle: 'short'}));
    expect(await screen.findByRole('link', {name: 'Close shift'})).toHaveAttribute('href', '/pos?close_opening=OPEN-1');
    await waitFor(() => {
      expect(screen.getByTestId('day-close-page')).toBeInTheDocument();
    }, { timeout: 5000 });
  });
});

it('links both advisory items with outstanding counts', async () => {
  cleanup();
  render(<DayClosePage />);
  for (const key of ['void_review', 'void_dispositions']) {
    expect(await screen.findByRole('link', {name: key})).toHaveAttribute('href', '/' + key);
    expect(screen.getByTestId('close-day-checklist-item-' + key)).toHaveTextContent('1 to review');
  }
});

it('shows Unavailable for a failed void review without displaying a zero total', async () => {
  cleanup();
  vi.mocked(uryDashboardService.getCloseDayChecklist).mockResolvedValueOnce({
    branch: 'Kozhikode', service_date: '2026-12-04', has_pos_profile: true,
    unposted_production_is_company_wide: false,
    items: [{key: 'void_review', label: 'Void review', count: 0, blocking: false, unavailable: true,
      total_void_value: 0, manager_pin_count: 0}],
  });
  render(<DayClosePage />);
  const review = await screen.findByTestId('close-day-checklist-item-void_review');
  expect(review).toHaveTextContent('Unavailable');
  expect(review).not.toHaveTextContent(/Clear|manager PIN approvals/);
});
