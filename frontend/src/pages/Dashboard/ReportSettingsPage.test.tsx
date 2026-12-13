import { describe, expect, it, vi, beforeEach, afterEach } from 'vitest';
import { cleanup, render, screen } from '@testing-library/react';
import ReportSettingsPage from './ReportSettingsPage';

// A stable object, not a literal returned fresh from the mock factory on
// every call: ReportSettingsPage's data-fetch effect depends on `activeBranch`
// by reference, and a new object identity on every render re-triggers the
// fetch forever, so `loading` never settles and every test here times out
// waiting on a heading that never appears.
const mockBranchContext = {
  activeBranchId: 'Kozhikode',
  activeBranch: { name: 'Kozhikode' },
};

vi.mock('../../context/BranchContext', () => ({
  useBranchContext: () => mockBranchContext,
}));

vi.mock('@ury/core', async (importOriginal) => {
  const actual = await importOriginal<any>();
  return {
    ...actual,
    call: vi.fn().mockResolvedValue({ message: {
      name: 'REPORT-SET-001',
      branch: 'Kozhikode',
      extended_hours: false,
      hours: 4,
      buying_price_list: 'Standard Buying',
      depreciation: 5.0,
      electricity_charges: 1200,
      direct_fixed_expenses: [],
      indirect_fixed_expenses: [],
      percentage_expenses: [],
      employee_costs: [],
      monthly_fixed_expenses: [],
      consumables: [],
    }}),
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
    },
  };
});

describe('ReportSettingsPage', () => {
  beforeEach(() => {
    cleanup();
  });

  afterEach(() => {
    cleanup();
  });

  it('renders the page', async () => {
    render(<ReportSettingsPage />);
    await screen.findByRole('heading', { level: 1 });
    expect(screen.getByRole('heading', { level: 1 })).toBeInTheDocument();
  });

  it('renders business hours section', async () => {
    render(<ReportSettingsPage />);
    expect(await screen.findByText(/Business Hours/i)).toBeInTheDocument();
  });

  it('renders cost configuration section', async () => {
    render(<ReportSettingsPage />);
    expect(await screen.findByText(/Cost Configuration/i)).toBeInTheDocument();
  });

  it('displays page structure', async () => {
    render(<ReportSettingsPage />);
    const heading = await screen.findByRole('heading', { level: 1 });
    expect(heading).toBeInTheDocument();
  });

  it('renders Day-Close Guardrails card and company floor notice when policy_source is company_floor', async () => {
    const { call } = await import('@ury/core');
    vi.mocked(call).mockImplementation(async (method: string) => {
      if (method === 'frappe.client.get_list') {
        return { message: [{ name: 'REPORT-SET-001' }] };
      }
      if (method === 'frappe.client.get') {
        return {
          message: {
            name: 'REPORT-SET-001',
            branch: 'Kozhikode',
            extended_hours: false,
            hours: 4,
            buying_price_list: 'Standard Buying',
            depreciation: 5.0,
            electricity_charges: 1200,
            day_close_earliest_time: '21:00',
            day_close_cooldown_minutes: 90,
            day_close_override_roles_preset: 'Finance & Admin',
            direct_fixed_expenses: [],
            indirect_fixed_expenses: [],
            percentage_expenses: [],
            employee_costs: [],
            monthly_fixed_expenses: [],
            consumables: [],
          },
        };
      }
      if (method === 'ury.ury.report_api.day_close.get_close_day_context') {
        return {
          message: {
            branch: 'Kozhikode',
            effective_floor_notice: 'Company finance policy enforces an earliest close time of 22:30 and a post-close cooldown of 180 minutes.',
            close_window: { policy_source: 'company_floor' },
          },
        };
      }
      return { message: {} };
    });

    render(<ReportSettingsPage />);
    expect(await screen.findByTestId('day-close-guardrails-section')).toBeInTheDocument();
    expect(screen.getByTestId('day-close-earliest-time')).toHaveValue('21:00');
    expect(screen.getByTestId('day-close-cooldown-minutes')).toHaveValue(90);
    expect(screen.getByTestId('day-close-override-roles')).toHaveValue('Finance & Admin');
    const floorNotice = await screen.findByTestId('day-close-floor-notice');
    expect(floorNotice).toHaveTextContent('22:30');
    expect(floorNotice).toHaveTextContent('180');
  });
});
