import { useEffect, useState } from 'react';
import type { PosProfileCombined } from './pos-profile-api';

export function useShiftState(profile: PosProfileCombined | null) {
  const [, tick] = useState(0);
  const parse = (stamp?: string | null) => stamp ? Date.parse(stamp.replace(' ', 'T') + 'Z') + (/\.\d{3}\d*[1-9]\d*$/.test(stamp) ? 1 : 0) : NaN;
  const deadline = parse(profile?.shift_post_until) - parse(profile?.shift_clock) + (profile?.shift_clock_received_at ?? NaN);
  const remaining = deadline - Date.now();
  useEffect(() => {
    if (!Number.isFinite(remaining) || remaining <= 0) return;
    const delay = remaining >= 3600000 ? remaining - 3600000 + 1 : remaining;
    const timer = setTimeout(() => tick(n => n + 1), delay);
    return () => clearTimeout(timer);
  }, [remaining]);
  if (remaining <= 0) return 'expired';
  if (remaining < 3600000) return 'expiring';
  return profile?.business_date_state ?? 'current';
}
