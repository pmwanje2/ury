import { t } from '../i18n';
export type VoidLine = {
  name?: string;
  invoice: string;
  void_type: string;
  item_name?: string;
  item_code?: string;
  line_key?: string;
  parent_line_key?: string;
  qty_before?: number;
  qty_after?: number;
  qty_voided?: number;
  event_time?: string;
  source?: string;
  approval_mode?: string;
  requested_by?: string;
  approved_by?: string;
  voided_amount?: number;
  is_waste?: number;
  reason_code?: string;
  reason_text?: string;
  reason_note?: string;
  kot?: string;
  authorisation_log?: string;
  waste_stock_entry?: string;
  after_served?: number;
  currency?: string;
};
export type VoidAmounts = { item_void_value: number; item_void_count: number; cancelled_check_count: number };
export type Bill = {
  detail_loaded?: boolean;
  docstatus?: number;
  modified?: string;
  cancel_reason?: string;
  custom_return_approver?: string;
  void_count?: number;
  void_value?: number;
  error_correct_count?: number;
  voided_items?: VoidLine[];
  can_print_audit_copy?: boolean;
  name: string;
  customer: string;
  status: string;
  posting_date: string;
  posting_time: string;
  currency: string;
  restaurant_table: string;
  pos_profile: string;
  consolidated_invoice: string | null;
  is_return?: number;
  return_against?: string | null;
  custom_reopened_from?: string | null;
  room_number?: string | null;
  custom_room_charge_stay?: string | null;
  is_room_charge?: boolean;
  efris_irn?: string | null;
  efris_status?: string | null;
  grand_total: number;
  rounded_total: number;
  outstanding_amount: number;
  total_taxes_and_charges: number;
  custom_charged_tip?: number;
  order_type?: string;
  cashier?: string;
  custom_business_date?: string;
  custom_is_complimentary?: number;
  custom_comp_type?: string;
  custom_comp_reason?: string;
  custom_comp_approver?: string;
  net_total?: number;
  discount_amount?: number;
  paid_amount?: number;
  change_amount?: number;
  waiter?: string;
  items: {
    name?: string;
    custom_is_complimentary?: number;
    discount_percentage?: number;
    item_code?: string;
    item_name: string;
    qty: number;
    rate?: number;
    amount: number;
  }[];
  taxes: { description: string; tax_amount: number }[];
  payments: {
    mode_of_payment: string;
    amount: number;
    reference_no?: string | null;
    reference_date?: string | null;
    custom_tender_currency?: string | null;
    custom_tender_amount?: number | null;
    custom_exchange_rate?: number | null;
  }[];
};

export const label = (key: string) => t('inquiry.' + key);
export const quickFilters = [
  ['all', 'All', 'total_checks'],
  ['paid', 'Paid', 'paid_count'],
  ['unpaid', 'On Account / Unpaid', 'unpaid_count'],
  ['room_charge', 'Room Charge', 'room_charge_count'],
  ['complimentary', 'Complimentary', 'complimentary_count'],
  ['returns', 'Returns', 'returns_count'],
  ['with_voids', 'With Voids', 'with_voids_count'],
  ['cancelled', 'Cancelled', 'cancelled_count'],
] as const;
type Amounts = Record<'net_sales' | 'gross_sales' | 'unpaid_total' | 'paid_total' | 'total_tax', number>;
export type InquirySummary = Amounts &
  Record<(typeof quickFilters)[number][2], number> & {
    by_currency: Record<string, Amounts>;
    void_summary?: { by_currency: Record<string, VoidAmounts> };
  };
export type CheckPage = { rows: Bill[]; summary: InquirySummary; total_count: number };
