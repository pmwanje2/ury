import { useCallback, useEffect, useRef, useState } from 'react';
import { call, isLinkDown } from '@ury/core';
import { getRealtimeSocket } from './realtime';
import type { BusinessDateSnapshot } from './pos-profile-api';

export function useBusinessDateRefresh(
  profile?: string, branch?: string, subscribe = true,
  onSnapshot?: (profile: string, data: BusinessDateSnapshot) => void,
) {
  const [sample, setSample] = useState<{profile: string; data: BusinessDateSnapshot; linkDown: boolean}>();
  const sequence = useRef(0);
  const refresh = useCallback(async () => {
    const request = ++sequence.current;
    if (!profile) return;
    let data: BusinessDateSnapshot;
    let linkDown = false;
    try {
      const response = await call.get<{message: BusinessDateSnapshot}>(
        'ury.ury_pos.api.get_shift_state', {pos_profile: profile},
      );
      data = {...response?.message, shift_clock_received_at: Date.now()};
      if (!data.shift_clock && data.business_date_state !== 'closed') data.business_date_state = 'unknown';
    } catch (error) {
      linkDown = isLinkDown(error);
      data = {business_date_state: 'unknown'};
    }
    if (sequence.current !== request) return;
    setSample({profile, data, linkDown});
    if (data.business_date_state !== 'unknown') onSnapshot?.(profile, data);
  }, [profile, onSnapshot]);

  useEffect(() => {
    if (!profile) return;
    void refresh();
    let active = true;
    const visible = () => { if (document.visibilityState === 'visible') void refresh(); };
    let timer: ReturnType<typeof setTimeout>;
    const changed = () => { clearTimeout(timer); timer = setTimeout(refresh, 500); };
    const channels = ['kamra_business_date_rolled'];
    if (branch) channels.push(`business_date_update_${branch}`);
    let detach: (() => void) | undefined;
    let attaching = false;
    const attach = () => {
      if (!subscribe || !navigator.onLine || attaching || detach) return;
      attaching = true;
      void getRealtimeSocket().then(socket => {
        if (!active) return;
        channels.forEach(channel => socket.on(channel, changed));
        detach = () => channels.forEach(channel => socket.off(channel, changed));
      }).catch(() => {}).finally(() => { attaching = false; });
    };
    attach();
    window.addEventListener('online', attach);
    const interval = setInterval(visible, 60_000);
    document.addEventListener('visibilitychange', visible);
    window.addEventListener('online', refresh);
    window.addEventListener('ury-business-date-refresh', refresh);
    return () => {
      active = false;
      sequence.current++;
      detach?.();
      clearTimeout(timer);
      clearInterval(interval);
      document.removeEventListener('visibilitychange', visible);
      window.removeEventListener('online', refresh);
      window.removeEventListener('online', attach);
      window.removeEventListener('ury-business-date-refresh', refresh);
    };
  }, [branch, profile, refresh, subscribe]);
  const current = sample?.profile === profile ? sample : undefined;
  return {data: current?.data, linkDown: current?.linkDown === true, refresh};
}
