export const inquirySummary = {
  total_checks: 27, gross_sales: 990, net_sales: 825, paid_total: 915, total_tax: 165,
  unpaid_count: 2, unpaid_total: 75, room_charge_count: 4, complimentary_count: 3,
  returns_count: 1, paid_count: 21,
  by_currency: {UGX: {gross_sales: 990, net_sales: 825, total_tax: 165, unpaid_total: 75, paid_total: 915}},
};
export function settledPage(rows: unknown[], total_count = rows.length) {
  return {message: {rows, total_count, summary: inquirySummary}};
}
