import { useEffect, useState } from 'react';
import type { BusinessDateSnapshot } from './pos-profile-api';

// Frappe sends site-local timestamps with up to six fractional digits.
function microseconds(stamp?: string | null) {
  if (!stamp) return NaN;
  const iso = stamp.replace(' ', 'T');
  const fraction = (iso.match(/\.(\d+)/)?.[1] ?? '').padEnd(6, '0');
  const zoned = /(?:Z|[+-]\d{2}:?\d{2})$/i.test(iso) ? iso : iso + 'Z';
  return Date.parse(zoned) * 1000 + Number(fraction.slice(3, 6));
}

export const SINGLE_SHIFT_MODE = 'Single Shift per Business Day';

export function isUntimedSingleShift(profile: BusinessDateSnapshot | null | undefined): boolean {
  const maxHours = profile?.shift_max_hours;
  return (
    profile?.shift_mode === SINGLE_SHIFT_MODE &&
    maxHours !== undefined &&
    maxHours !== null &&
    Number.isFinite(maxHours) &&
    maxHours <= 0
  );
}

export function hasActiveShiftWindow(
  profile: BusinessDateSnapshot | null | undefined,
  state: string,
): boolean {
  return (
    (Boolean(profile?.shift_post_until) || isUntimedSingleShift(profile)) &&
    (state === 'current' || state === 'expiring' || state === 'audit_overdue')
  );
}

export function isOpeningExpired(profile: BusinessDateSnapshot | null, now: number) {
  if (isUntimedSingleShift(profile)) return false;
  const maxHours = profile?.shift_max_hours;
  const capHours =
    typeof maxHours === 'number' && Number.isFinite(maxHours) && maxHours > 0 ? maxHours : 24;
  const ageAtSample = microseconds(profile?.shift_clock) - microseconds(profile?.shift_started_at);
  const elapsed = now - (profile?.shift_clock_received_at ?? NaN);
  return ageAtSample + elapsed * 1000 > capHours * 60 * 60 * 1_000_000;
}

export function useShiftState(profile: BusinessDateSnapshot | null) {
  const [, tick] = useState(0);
  const elapsed = Date.now() - (profile?.shift_clock_received_at ?? NaN);
  const clock = microseconds(profile?.shift_clock);
  const until = (stamp?: string | null) => Math.ceil((microseconds(stamp) - clock) / 1000) - elapsed;
  const hasDeadline = Boolean(profile?.shift_post_until);
  const remaining = hasDeadline ? until(profile?.shift_post_until) : NaN;
  const untilLagging = until(profile?.business_date_lagging_at);
  const warningMinutes = profile?.shift_expiry_warning_minutes ?? 60;
  const warningMs = warningMinutes > 0 ? warningMinutes * 60_000 : 0;
  const transitions = [
    ...(hasDeadline && warningMs > 0 ? [remaining - warningMs + 1] : []),
    ...(hasDeadline ? [remaining] : []),
    untilLagging,
  ];
  const next = Math.min(...transitions.filter(ms => ms > 0));
  useEffect(() => {
    if (!Number.isFinite(next)) return;
    const timer = setTimeout(() => tick(n => n + 1), Math.min(next, 2147483647));
    return () => clearTimeout(timer);
  }, [next]);
  const state = profile?.business_date_state;
  if (state === 'closed' || profile?.business_date_closed) return 'closed';
  if (!state || state === 'unknown') return 'unknown';
  if (profile?.shift_clock_received_at !== undefined || profile?.shift_clock != null) {
    if (!Number.isFinite(clock) || !Number.isFinite(elapsed)) return 'unknown';
    if (hasDeadline && !Number.isFinite(remaining)) return 'unknown';
  } else if (state === 'current' || state === 'audit_overdue') {
    return 'unknown';
  }
  if (state === 'expired' || (hasDeadline && remaining <= 0)) return 'expired';
  if (state === 'expiring' || (hasDeadline && warningMs > 0 && remaining < warningMs)) return 'expiring';
  // Pre-188 cached profiles can carry the retired transition until the first refresh.
  if (untilLagging <= 0) return 'lagging';
  return profile?.audit_overdue ? 'audit_overdue' : state;
}
