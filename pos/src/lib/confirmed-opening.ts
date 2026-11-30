import { getUserSessionStorageKey } from '@ury/core';

export const POS_SHIFT_CLOSED = 'ury:pos-shift-closed';

export function revokeConfirmedOpening(user: string | undefined) {
  const key = getUserSessionStorageKey('ury_offline_opening', user);
  if (!key) return;
  sessionStorage.removeItem(key);
  window.dispatchEvent(new CustomEvent(POS_SHIFT_CLOSED, { detail: { user } }));
}
