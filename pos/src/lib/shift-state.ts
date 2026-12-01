import { useEffect, useState } from 'react';
import type { PosProfileCombined } from './pos-profile-api';

// Frappe sends site-local timestamps with up to six fractional digits.
function microseconds(stamp?: string | null) {
  if (!stamp) return NaN;
  const fraction = (stamp.split('.')[1] ?? '').padEnd(6, '0');
  return Date.parse(stamp.replace(' ', 'T') + 'Z') * 1000 + Number(fraction.slice(3, 6));
}

export function useShiftState(profile: PosProfileCombined | null) {
  const [, tick] = useState(0);
  const elapsed = Date.now() - (profile?.shift_clock_received_at ?? NaN);
  const clock = microseconds(profile?.shift_clock);
  const until = (stamp?: string | null) => Math.ceil((microseconds(stamp) - clock) / 1000) - elapsed;
  const remaining = until(profile?.shift_post_until);
  const untilLagging = until(profile?.business_date_lagging_at);
  const transitions = [remaining - 3600000 + 1, remaining, untilLagging];
  const next = Math.min(...transitions.filter(ms => ms > 0));
  useEffect(() => {
    if (!Number.isFinite(next)) return;
    const timer = setTimeout(() => tick(n => n + 1), Math.min(next, 2147483647));
    return () => clearTimeout(timer);
  }, [next]);
  if (remaining <= 0) return 'expired';
  if (remaining < 3600000) return 'expiring';
  if (untilLagging <= 0) return 'lagging';
  return profile?.business_date_state ?? 'current';
}
