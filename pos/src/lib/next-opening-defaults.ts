// Tab-scoped because the voluntary close flow can reload the POS.
export interface OpeningFloat {mode_of_payment: string; opening_amount: number}
function key(profile: string) { return 'ury:next-opening:' + profile; }
export function saveOpeningFloat(profile: string, rows: OpeningFloat[]) {
  sessionStorage.setItem(key(profile), JSON.stringify(rows));
}
export function readOpeningFloat(profile: string): OpeningFloat[] {
  try {
    const rows = JSON.parse(sessionStorage.getItem(key(profile)) ?? '[]');
    return Array.isArray(rows) ? rows.filter(row => row && Number.isFinite(row.opening_amount)) : [];
  } catch { return []; }
}
export function clearOpeningFloat(profile: string) { sessionStorage.removeItem(key(profile)); }
