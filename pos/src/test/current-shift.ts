// Tender-specific suites start after the till preflight has confirmed an open shift.
export function useBusinessDateRefresh() {
  return {data: {business_date_state: 'current', shift_clock: '2026-12-01 09:00:00', shift_clock_received_at: Date.now()}, refresh: async () => {}};
}
