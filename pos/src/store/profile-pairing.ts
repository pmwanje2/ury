import { getSessionUser, ownedSessionKey } from '@ury/core';
import type { PosProfileCombined } from '../lib/pos-profile-api';

type UpdateProfile = (profile: PosProfileCombined | null, retainedOwner: string | null | undefined) => PosProfileCombined | null;
const listeners = new Set<(update: UpdateProfile) => void>();

export function onProfilePairing(listener: (update: UpdateProfile) => void) {
  listeners.add(listener);
}

// Both stores retain their own profile and operational state. Only a fresh
// response for the matching profile can grant pairing.
export function syncProfilePairing(verified: PosProfileCombined | null) {
  const owner = getSessionUser();
  const update: UpdateProfile = (profile, retainedOwner) => {
    if (!profile || (verified && (!owner || retainedOwner !== owner || verified.name !== profile.name))) return profile;
    const enabled = verified?.floor_pin_login === true;
    return (profile.floor_pin_login === true) === enabled ? profile : { ...profile, floor_pin_login: enabled };
  };
  for (const listener of listeners) listener(update);

  // Successful reads already write their complete profile. On failure, only
  // downgrade the current cashier's existing cache, including on cold boot.
  if (!verified) {
    try {
      const key = ownedSessionKey('posProfile');
      const raw = key && sessionStorage.getItem(key);
      if (key && raw) {
        const profile = JSON.parse(raw);
        if (profile?.floor_pin_login === true) sessionStorage.setItem(key, JSON.stringify(update(profile, owner)));
      }
    } catch { /* An unavailable or unreadable cache cannot provide a profile. */ }
  }
}
