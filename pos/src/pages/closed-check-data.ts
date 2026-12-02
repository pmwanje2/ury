import { t } from '../i18n';
export type Bill = {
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
] as const;
type Amounts = Record<'net_sales' | 'gross_sales' | 'unpaid_total' | 'paid_total' | 'total_tax', number>;
export type InquirySummary = Amounts &
  Record<(typeof quickFilters)[number][2], number> & {
    by_currency: Record<string, Amounts>;
  };
export type CheckPage = { rows: Bill[]; summary: InquirySummary; total_count: number };
