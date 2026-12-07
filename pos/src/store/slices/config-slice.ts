import { syncProfilePairing } from '../profile-pairing';
import { getSessionUser, ownedSessionKey } from '@ury/core';
import { StateCreator } from 'zustand';
import { bindOfflineUser, cachedOfflineProfile } from '../../pwa/register-offline';
import { usePOSStore, withdrawOutletProfile } from '../pos-store';
import { AuthSlice } from './auth-slice';
import {
  getCombinedPosProfile,
  getPosProfileOrSelection,
  isOutletSelectionRequiredError,
  PosProfileCombined,
} from '../../lib/pos-profile-api';
import type { AvailableOutlet } from '../../lib/outlet-api';

interface RolePermission {
  name: string;
  owner: string;
  creation: string;
  modified: string;
  modified_by: string;
  docstatus: number;
  idx: number;
  role: string;
  parent: string;
  parentfield: string;
  parenttype: string;
  doctype: string;
}

export interface ConfigState {
  allowedRoles: string[];
  isLoading: boolean;
  error: string | null;
  hasAccess: boolean;
  posProfile: PosProfileCombined | null;
  requiresOutletSelection: boolean;
  availableOutlets: AvailableOutlet[];
}

/**
 * The app's fixed POS role vocabulary, defined by `ury/fixtures/role.json`
 * (not per-installation POS Profile config) — the same way `Administrator`/
 * `System Manager` are already treated as fixed platform concepts elsewhere
 * in this file. These are always allowed to enter the app; POS Profile's
 * role-permission child tables (below) are opt-in CAPABILITY grants layered
 * on top (billing, transfer, table-order restriction-exemption), not a
 * registry of "who is a POS user" — verified against a real restored POS
 * Profile, where `role_allowed_for_billing` / `transfer_role_permissions` /
 * `role_restricted_for_table_order` do NOT reference "URY Captain" at all,
 * which would leave Captain locked out if this set were config-only.
 */
const URY_POS_ROLES = ['URY Captain', 'URY Cashier', 'URY Manager'];

/**
 * Allowed-to-enter-the-app role set: the fixed URY POS role vocabulary
 * (above) unioned with every role the POS Profile additionally references
 * across its role-permission child tables — not just `role_allowed_for_billing`
 * (billing/cashier capability, which remains the separate, actual billing
 * check used elsewhere, e.g. in `@ury/core`'s `derivePOSCapabilities`).
 *
 * Fixes a real bug: `AuthGuard` previously derived `allowedRoles` solely
 * from `role_allowed_for_billing`, and the shipped default POS Profile
 * setup (`ury/ury/api/minimal/business_setup.py`) only puts "URY Cashier"
 * there — so a pure Captain role was locked out of the entire app, not
 * just billing actions, out of the box. This is a strict superset of the
 * previous role set, so no existing Cashier/Manager access changes.
 */
const deriveAllowedRoles = (
  profile: Pick<
    PosProfileCombined,
    'role_allowed_for_billing' | 'transfer_role_permissions' | 'role_restricted_for_table_order'
  >
): string[] => {
  const roleSets = [
    profile.role_allowed_for_billing,
    profile.transfer_role_permissions,
    profile.role_restricted_for_table_order,
  ];
  const configuredRoles = roleSets.flatMap((rows) => rows?.map((row: RolePermission) => row.role) || []);
  return Array.from(new Set([...URY_POS_ROLES, ...configuredRoles]));
};

export interface ConfigActions {
  syncOutletProfile: () => void;
  checkAccess: () => void;
  setAllowedRoles: (roles: string[]) => void;
  fetchPosProfile: (forceRefresh?: boolean) => Promise<void>;
}

export type ConfigSlice = ConfigState & ConfigActions;

const initialState: ConfigState = {
  allowedRoles: [],
  isLoading: false,
  error: null,
  hasAccess: false,
  posProfile: null,
  requiresOutletSelection: false,
  availableOutlets: [],
};

function profileConfig(profile: PosProfileCombined) {
  return {
    posProfile: profile, requiresOutletSelection: false, availableOutlets: [],
    allowedRoles: deriveAllowedRoles(profile), isLoading: false, error: null,
  };
}

let configRequestId = 0;

export const createConfigSlice: StateCreator<
  ConfigSlice & AuthSlice,
  [],
  [],
  ConfigSlice
> = (set, get) => ({
  ...initialState,

  syncOutletProfile: () => {
    const { outletTarget, posProfile, availableOutlets } = usePOSStore.getState();
    const owner = getSessionUser();
    if (!outletTarget || outletTarget.owner !== owner || get().user?.name !== owner) return;
    ++configRequestId;
    if (!posProfile || !outletTarget.name || posProfile.name !== outletTarget.name) {
      set({ posProfile: null, requiresOutletSelection: true,
        availableOutlets: availableOutlets.length ? availableOutlets : get().availableOutlets,
        allowedRoles: [], hasAccess: false, error: null, isLoading: false });
      return;
    }
    set(profileConfig(posProfile));
    get().checkAccess();
  },

  fetchPosProfile: async (forceRefresh = false) => {
    const owner = getSessionUser();
    const id = ++configRequestId;
    const { outletGeneration, outletTarget } = usePOSStore.getState();
    const isCurrent = () => {
      const current = usePOSStore.getState();
      return id === configRequestId && owner === getSessionUser() &&
        current.outletGeneration === outletGeneration && current.outletTarget === outletTarget;
    };
    try {
      set({ isLoading: true, error: null });

      // Check session storage first if not forcing refresh
      await bindOfflineUser(owner);
      if (!isCurrent()) return;
      const pos = usePOSStore.getState();
      if ((outletTarget && outletTarget.owner === owner) ||
          (forceRefresh && !outletTarget && (pos.posProfile || get().posProfile))) {
        try {
          if (forceRefresh || !pos.posProfile) await pos.fetchPosProfile(forceRefresh);
        } finally {
          // Reconciliation may change the generation or withdraw an unverified profile.
          if (id === configRequestId && owner === getSessionUser()) get().syncOutletProfile();
        }
        return;
      }
      const key = ownedSessionKey('posProfile');
      const cached = key && sessionStorage.getItem(key);
      if (cached && !forceRefresh) {
        const profile = JSON.parse(cached);
        if (profile && profile.country && profile.enable_payment_without_printing !== undefined) {
          set(profileConfig({ ...profile, floor_pin_login: false }));
          get().checkAccess();
          return;
        }
      }

      // If not in cache or forcing refresh, fetch from API without calling getPosProfileFull(undefined)
      const bootstrap = typeof getPosProfileOrSelection === 'function'
        ? await getPosProfileOrSelection(undefined, forceRefresh, cachedOfflineProfile(owner))
        : { requiresOutletSelection: false, availableOutlets: [], profile: await getCombinedPosProfile() };

      if (!isCurrent()) return;

      if (bootstrap.requiresOutletSelection || !bootstrap.profile) {
        usePOSStore.setState(withdrawOutletProfile());
        set({
          posProfile: null,
          requiresOutletSelection: true,
          availableOutlets: bootstrap.availableOutlets,
          error: null,
          isLoading: false,
        });
        return;
      }

      const profile = bootstrap.profile;
      // Cache the profile
      if (key) sessionStorage.setItem(key, JSON.stringify(profile));
      set(profileConfig(profile));
      get().checkAccess();
      syncProfilePairing(profile);
    } catch (error) {
      if (!isCurrent()) return;
      if (isOutletSelectionRequiredError(error)) {
        usePOSStore.setState(withdrawOutletProfile());
        set({
          posProfile: null,
          requiresOutletSelection: true,
          availableOutlets: error.availableOutlets,
          error: null,
          isLoading: false,
        });
        return;
      }
      syncProfilePairing(null);
      set({
        error: (error as Error).message,
        isLoading: false,
      });
    } finally {
      if (id === configRequestId && owner === getSessionUser() && get().isLoading) set({ isLoading: false });
    }
  },

  checkAccess: () => {
    const { user } = get();
    const { allowedRoles } = get();

    if (!user || !user.roles || !allowedRoles.length) {
      set({ hasAccess: false });
      return;
    }

    // Check if user has any of the allowed roles
    const hasAccess = user.name === 'Administrator' || user.roles.some(role => allowedRoles.includes(role));
    set({ hasAccess });

    // If no access, we could redirect or show an error message
    if (!hasAccess) {
      set({ error: 'You do not have permission to access this application.' });
    }
  },

  setAllowedRoles: (roles) => {
    set({ allowedRoles: roles });
    // After setting new roles, recheck access
    get().checkAccess();
  },
}); 