import type { PosProfileCombined } from './pos-profile-api';
import { getFloorPad } from './floor-session';

export function tabletAccess(profile: PosProfileCombined | null | undefined, canManagePins: boolean) {
  const pad = getFloorPad();
  const isPinSession = profile?.is_pin_session === true || pad.auth_method === 'pin';
  const writer = canManagePins && profile?.can_write_pos_profile !== false;
  const canAdminister = writer && !isPinSession;
  const canConfigureFloorLogin = canAdminister && profile?.can_configure_floor_login === true;
  return {
    pad, isPinSession, writer, canAdminister, canConfigureFloorLogin,
    // Offline hydration can turn pairing off while retaining a cached profile.
    readiness: profile?.floor_pairing_readiness?.ready && !profile.floor_pin_login
      ? null : profile?.floor_pairing_readiness ?? null,
    disabledHint: canConfigureFloorLogin ? 'header.staff_pins_disabled_hint' : 'tablet_signin.owner_only',
  };
}
