import { call } from '@ury/core';
import type {
  CloseBranchDayParams,
  CloseBranchDayResult,
  CloseDayContext,
  CloseWindow,
  LastClosedDay,
  RecoverStuckDateResult,
  StuckDateInfo,
} from '../lib/dayClose';

const unwrap = <T,>(res: unknown): T => ((res as any)?.message ?? res) as T;

/** One currency's slice of a scope that spans several (e.g. "All companies"). */
export interface CurrencyBreakdownRow {
  currency: string | null;
  sales: number;
  orders: number;
  avg_order_value: number;
}

export interface DashboardSummary {
  figures_hidden?: boolean;
  /** Currency the money fields are in; ``null`` when ``currency_breakdown`` applies. */
  currency?: string | null;
  currency_breakdown?: CurrencyBreakdownRow[];
  today_sales?: number;
  today_orders?: number;
  occupied_tables: number;
  total_tables: number;
  avg_order_value?: number;
  active_cashiers?: number;
  pending_kitchen_orders: number;
  total_menu_items?: number;
}

export interface ChartSalesTrend {
  currency?: string | null;
  date: string;
  sales: number;
}

export interface ChartHourlySales {
  currency?: string | null;
  hour: string;
  sales: number;
}

export interface ChartPaymentMethod {
  currency?: string | null;
  method: string;
  total: number;
}

export interface ChartOrderType {
  currency?: string | null;
  order_type: string;
  count: number;
  total: number;
}

export interface ChartTopItem {
  currency?: string | null;
  item_name: string;
  total_qty: number;
  total_amount: number;
}

export interface ChartRevenueByBranch {
  currency?: string | null;
  branch: string;
  total: number;
}

export interface ChartSalesByCourse {
  currency?: string | null;
  course: string;
  total: number;
}

export interface DashboardChartsData {
  sales_trend: ChartSalesTrend[];
  hourly_sales: ChartHourlySales[];
  payment_methods: ChartPaymentMethod[];
  order_types: ChartOrderType[];
  top_items: ChartTopItem[];
  revenue_by_branch: ChartRevenueByBranch[];
  sales_by_course: ChartSalesByCourse[];
}

export interface TransactionRecord {
  name: string;
  customer?: string;
  posting_date: string;
  posting_time: string;
  grand_total: number;
  currency?: string | null;
  status: string;
  order_type?: string;
  restaurant_table?: string;
  cashier?: string;
}

export const dashboardService = {
  /**
   * Management summary for Service Board. Delegates to the backend summary
   * endpoint, which itself reuses ``get_dashboard_stats`` for live sales/table
   * numbers (same source as the POS dashboard).
   */
  async getSummary(branch?: string, company?: string): Promise<DashboardSummary> {
    const branchArg = !branch || branch === 'all' ? undefined : branch;
    const companyArg = !company || company === 'all' ? undefined : company;
    const res = await call.get<DashboardSummary>('ury.ury.api.dashboard.get_dashboard_summary', {
      branch: branchArg,
      company: companyArg,
    });
    const summary = unwrap<DashboardSummary>(res);
    return {
      ...summary,
      occupied_tables: summary?.occupied_tables ?? 0,
      total_tables: summary?.total_tables ?? 0,
      pending_kitchen_orders: summary?.pending_kitchen_orders ?? 0,
    };
  },

  async getCharts(branch?: string, company?: string): Promise<DashboardChartsData> {
    try {
      const branchArg = !branch || branch === 'all' ? undefined : branch;
      const companyArg = !company || company === 'all' ? undefined : company;
      let res = await call<DashboardChartsData>('ury.ury.api.dashboard.get_dashboard_charts', { branch: branchArg, company: companyArg });
      res = (res as any)?.message || res;
      return res || {
        sales_trend: [],
        hourly_sales: [],
        payment_methods: [],
        order_types: [],
        top_items: [],
        revenue_by_branch: [],
        sales_by_course: [],
      };
    } catch {
      return {
        sales_trend: [],
        hourly_sales: [],
        payment_methods: [],
        order_types: [],
        top_items: [],
        revenue_by_branch: [],
        sales_by_course: [],
      };
    }
  },

  async getRecentTransactions(branch?: string, limit: number = 10, company?: string): Promise<TransactionRecord[]> {
    try {
      const branchArg = !branch || branch === 'all' ? undefined : branch;
      const companyArg = !company || company === 'all' ? undefined : company;
      const res = await call<TransactionRecord[]>('ury.ury.api.dashboard.get_recent_transactions', { branch: branchArg, limit, company: companyArg });
      return Array.isArray(res) ? res : ((res as any)?.message || []);
    } catch {
      return [];
    }
  },

  async getModuleRecords<T = any>(doctype: string, branch?: string): Promise<T[]> {
    try {
      const res = await call<T[]>('ury.ury.api.dashboard.get_module_records', { doctype, branch });
      return Array.isArray(res) ? res : ((res as any)?.message || []);
    } catch {
      return [];
    }
  },
};

export interface DashboardStats {
  figures_hidden?: boolean;
  todays_sales?: number | null;
  orders_today?: number | null;
  avg_order_value?: number | null;
  active_tables: number;
  total_tables: number;
  currency?: string | null;
  currency_breakdown?: CurrencyBreakdownRow[];
}

export interface NeedsAttentionReference {
  doctype: string;
  names: string[];
}

export interface NeedsAttentionItem {
  type: string;
  message: string;
  severity: string;
  reference?: NeedsAttentionReference | null;
}

export interface BaselineStats {
  sample_days: number;
  median_sales?: number | null;
  currency?: string | null;
  median_covers: number;
}

export interface ShiftMetrics {
  voids_today?: { unavailable?: boolean; count: number; total_void_value: number | null; void_pct_gross: number | null; business_date: string; currency_breakdown?: { currency: string | null; total_void_value: number; void_pct_gross: number }[] };
  figures_hidden?: boolean;
  currency?: string | null;
  sales: number | null;
  covers: number;
  avg_per_cover: number | null;
  avg_ticket_minutes: number | null;
  currency_breakdown?: { currency: string; sales: number; covers: number; avg_per_cover: number }[];
}

export interface DepartmentActivityRow {
  department: string;
  tickets_fired: number;
  tickets_served: number;
  work_orders_completed: number;
  qty_produced: number;
}

export interface DepartmentActivity {
  branch: string | null;
  as_of: string;
  rows: DepartmentActivityRow[];
}

export interface DailyPnlSummaryField {
  key: string;
  label: string;
  amount: number;
  percent: number;
}

export interface DailyPnlSummary {
  exists: boolean;
  branch?: string;
  date?: string;
  summary?: DailyPnlSummaryField[];
}

export interface PlanStatus {
  name: string | null;
  status: string | null;
}

export interface CloseDayChecklistItem {
  key: string;
  label: string;
  count: number;
  blocking: boolean;
  unavailable?: boolean;
  href?: string;
  manager_pin_count?: number;
  total_void_value?: number;
  scope_note?: string;
}

export interface CloseDayChecklist {
  open_tills?: Array<{
    name: string; pos_profile: string; user: string; user_full_name: string | null;
    period_start_date: string; open_checks_count: number; close_url: string;
  }>;
  branch: string;
  service_date: string;
  items: CloseDayChecklistItem[];
  has_pos_profile: boolean;
  unposted_production_is_company_wide: boolean;
  branch_timezone?: string;
  branch_date?: string;
  branch_now?: string;
  branch_now_utc?: string;
  business_date?: string;
  last_closed_day?: LastClosedDay | null;
  close_window?: CloseWindow | null;
  effective_floor_notice?: string | null;
  managed_by_hotel_audit?: boolean;
  linked_property?: string | null;
  hotel_audit_notice?: string | null;
  stuck_date?: StuckDateInfo | null;
}

export const uryDashboardService = {
  async getCancelledInvoicesCount(branch?: string): Promise<number> {
    const res = await call.get<number>('ury.ury.api.ury_dashboard.get_cancelled_invoices_count', { branch });
    return unwrap<number>(res) ?? 0;
  },

  async getDailyPnlSummary(branch: string, date: string): Promise<DailyPnlSummary> {
    const res = await call.get<DailyPnlSummary>('ury.ury.report_api.financial.get_daily_pnl', {
      branch,
      date,
    });
    return unwrap<DailyPnlSummary>(res);
  },


  async getDashboardStats(branch?: string): Promise<DashboardStats> {
    const res = await call.get<DashboardStats>('ury.ury.api.ury_dashboard.get_dashboard_stats', { branch });
    return unwrap<DashboardStats>(res);
  },

  async getNeedsAttention(branch?: string): Promise<NeedsAttentionItem[]> {
    const res = await call.get<NeedsAttentionItem[]>('ury.ury.api.ury_dashboard.get_needs_attention', { branch });
    const unwrapped = unwrap<NeedsAttentionItem[]>(res);
    return Array.isArray(unwrapped) ? unwrapped : [];
  },

  async getBaseline(branch?: string): Promise<BaselineStats> {
    const res = await call.get<BaselineStats>('ury.ury.api.ury_dashboard.get_baseline', { branch });
    return unwrap<BaselineStats>(res);
  },

  async getShiftMetrics(branch?: string): Promise<ShiftMetrics> {
    const res = await call.get<ShiftMetrics>('ury.ury.api.ury_dashboard.get_shift_metrics', { branch });
    return unwrap<ShiftMetrics>(res);
  },

  async getDepartmentActivity(branch?: string, company?: string): Promise<DepartmentActivity> {
    const res = await call.get<DepartmentActivity>('ury.ury.api.ury_dashboard.get_department_activity', {
      branch,
      company,
    });
    return unwrap<DepartmentActivity>(res);
  },

  async getPlanStatus(branch: string, planDate: string): Promise<PlanStatus> {
    const res = await call.get<PlanStatus>('ury.ury.api.ury_sales_plan.get_plan_status', {
      branch,
      plan_date: planDate,
    });
    return unwrap<PlanStatus>(res);
  },

  async getCloseDayChecklist(branch: string, serviceDate: string): Promise<CloseDayChecklist> {
    const res = await call.get<CloseDayChecklist>('ury.ury.report_api.day_close.get_close_day_checklist', {
      branch,
      service_date: serviceDate,
    });
    return unwrap<CloseDayChecklist>(res);
  },

  async getCloseDayContext(branch: string): Promise<CloseDayContext> {
    const res = await call.get<CloseDayContext>('ury.ury.report_api.day_close.get_close_day_context', {
      branch,
    });
    return unwrap<CloseDayContext>(res);
  },

  async closeBranchDay(params: CloseBranchDayParams): Promise<CloseBranchDayResult> {
    const res = await call<CloseBranchDayResult>('ury.ury.report_api.day_close.close_branch_day', params);
    return unwrap<CloseBranchDayResult>(res);
  },

  async recoverStuckBranchBusinessDate(
    branch: string,
    expectedBusinessDate?: string,
  ): Promise<RecoverStuckDateResult> {
    const res = await call<RecoverStuckDateResult>(
      'ury.ury.report_api.day_close.recover_stuck_branch_business_date',
      {
        branch,
        ...(expectedBusinessDate ? { expected_business_date: expectedBusinessDate } : {}),
      },
    );
    return unwrap<RecoverStuckDateResult>(res);
  },
};
