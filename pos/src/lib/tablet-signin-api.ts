import { floorFetch } from '@ury/core/floor-request';
import { ownedSessionKey, parseFrappeError } from '@ury/core';
import { usePOSStore } from '../store/pos-store';
import { useRootStore } from '../store/root-store';
import { syncProfilePairing } from '../store/profile-pairing';
import { getPosProfileFull, type PosProfileCombined } from './pos-profile-api';

export interface FloorConfigSnapshot {
  floor_pin_login: boolean;
  raw_floor_pin_login: boolean;
  floor_idle_signout_seconds: number;
  floor_signout_after_send: boolean;
  floor_device_epoch: number;
  modified?: string;
}

export interface TabletSignInSettingsInput {
  floor_pin_login?: boolean;
  floor_idle_signout_seconds?: number;
  floor_signout_after_send?: boolean;
}

export interface SaveTabletSignInResult {
  matched: boolean;
  actual: FloorConfigSnapshot;
}

export interface UnpairAllTabletsResult {
  incremented: boolean;
  previousEpoch: number;
  actual: FloorConfigSnapshot;
}

export class TabletSignInApiError extends Error {
  readonly httpStatus: number;
  readonly isPermissionError: boolean;

  constructor(message: string, httpStatus: number) {
    super(message);
    this.name = 'TabletSignInApiError';
    this.httpStatus = httpStatus;
    this.isPermissionError = httpStatus === 403;
  }
}

export function posProfileResourceUrl(profileName: string): string {
  return `/api/resource/POS%20Profile/${encodeURIComponent(profileName)}`;
}

function parseNonNegativeInt(value: unknown, fallback = 0): number {
  if (typeof value === 'boolean') return value ? 1 : 0;
  if (typeof value === 'number' && Number.isFinite(value)) {
    return Math.max(0, Math.trunc(value));
  }
  if (typeof value === 'string' && value.trim() !== '') {
    const parsed = Number(value.trim());
    if (Number.isFinite(parsed)) return Math.max(0, Math.trunc(parsed));
  }
  return fallback;
}

function buildRestHeaders(includeJsonBody: boolean): Record<string, string> {
  const headers: Record<string, string> = { Accept: 'application/json' };
  if (includeJsonBody) {
    headers['Content-Type'] = 'application/json; charset=utf-8';
  }
  const csrf = typeof window !== 'undefined'
    ? (window as Window & { csrf_token?: string }).csrf_token
    : undefined;
  if (csrf && csrf !== '{{ csrf_token }}') {
    headers['X-Frappe-CSRF-Token'] = csrf;
  }
  return headers;
}

async function parseErrorResponse(response: Response, fallback: string): Promise<TabletSignInApiError> {
  const payload = await response.clone().json().catch(() => undefined);
  const message = typeof parseFrappeError === 'function'
    ? parseFrappeError(payload ?? { httpStatus: response.status }, fallback)
    : fallback;
  return new TabletSignInApiError(message || fallback, response.status);
}

function extractFloorConfig(payload: unknown): FloorConfigSnapshot {
  const root = payload && typeof payload === 'object' ? (payload as Record<string, unknown>) : {};
  const doc = (root.data && typeof root.data === 'object' ? root.data : root) as Record<string, unknown>;
  const rawPinLogin = parseNonNegativeInt(doc.custom_floor_pin_login, 0) === 1;
  const disabled = parseNonNegativeInt(doc.disabled, 0) === 1;
  return {
    floor_pin_login: rawPinLogin && !disabled,
    raw_floor_pin_login: rawPinLogin,
    floor_idle_signout_seconds: parseNonNegativeInt(doc.custom_floor_idle_signout_seconds, 0),
    floor_signout_after_send: parseNonNegativeInt(doc.custom_floor_signout_after_send, 0) === 1,
    floor_device_epoch: parseNonNegativeInt(doc.custom_floor_device_epoch, 0),
    ...(typeof doc.modified === 'string' ? { modified: doc.modified } : {}),
  };
}

export async function readPosProfileFloorConfig(profileName: string): Promise<FloorConfigSnapshot> {
  const response = await floorFetch(posProfileResourceUrl(profileName), {
    method: 'GET',
    cache: 'no-store',
    credentials: 'same-origin',
    headers: buildRestHeaders(false),
  });
  if (!response.ok) {
    throw await parseErrorResponse(response, `Failed to read tablet sign-in settings (HTTP ${response.status})`);
  }
  return extractFloorConfig(await response.json());
}

export async function saveTabletSignInSettings(
  profileName: string,
  requested: TabletSignInSettingsInput,
): Promise<SaveTabletSignInResult> {
  const payload: Record<string, number> = {};
  if (requested.floor_pin_login !== undefined) {
    payload.custom_floor_pin_login = requested.floor_pin_login ? 1 : 0;
  }
  if (requested.floor_idle_signout_seconds !== undefined) {
    payload.custom_floor_idle_signout_seconds = parseNonNegativeInt(requested.floor_idle_signout_seconds);
  }
  if (requested.floor_signout_after_send !== undefined) {
    payload.custom_floor_signout_after_send = requested.floor_signout_after_send ? 1 : 0;
  }
  if (Object.keys(payload).length === 0) {
    throw new Error('No tablet sign-in settings to save');
  }
  const putResponse = await floorFetch(posProfileResourceUrl(profileName), {
    method: 'PUT',
    cache: 'no-store',
    credentials: 'same-origin',
    headers: buildRestHeaders(true),
    body: JSON.stringify(payload),
  });
  if (!putResponse.ok) {
    throw await parseErrorResponse(putResponse, `Failed to save tablet sign-in settings (HTTP ${putResponse.status})`);
  }
  const actual = await readPosProfileFloorConfig(profileName);
  const matched =
    (requested.floor_pin_login === undefined || actual.raw_floor_pin_login === requested.floor_pin_login) &&
    (requested.floor_idle_signout_seconds === undefined ||
      actual.floor_idle_signout_seconds === payload.custom_floor_idle_signout_seconds) &&
    (requested.floor_signout_after_send === undefined ||
      actual.floor_signout_after_send === requested.floor_signout_after_send);
  return { matched, actual };
}

export async function unpairAllFloorTablets(profileName: string): Promise<UnpairAllTabletsResult> {
  const before = await readPosProfileFloorConfig(profileName);
  const nextEpoch = before.floor_device_epoch + 1;
  const putResponse = await floorFetch(posProfileResourceUrl(profileName), {
    method: 'PUT',
    cache: 'no-store',
    credentials: 'same-origin',
    headers: buildRestHeaders(true),
    body: JSON.stringify({ custom_floor_device_epoch: nextEpoch }),
  });
  if (!putResponse.ok) {
    throw await parseErrorResponse(putResponse, `Failed to unpair all tablets (HTTP ${putResponse.status})`);
  }
  const actual = await readPosProfileFloorConfig(profileName);
  return {
    incremented: actual.floor_device_epoch >= nextEpoch,
    previousEpoch: before.floor_device_epoch,
    actual,
  };
}

export function applyFloorConfigToStores(profileName: string, actual: FloorConfigSnapshot): void {
  patchProfile(profileName, {
    floor_pin_login: actual.floor_pin_login,
    floor_idle_signout_seconds: actual.floor_idle_signout_seconds,
    floor_signout_after_send: actual.floor_signout_after_send ? 1 : 0,
    floor_device_epoch: actual.floor_device_epoch,
    ...(actual.modified ? { modified: actual.modified } : {}),
  });
}

const pending = new Map<string, symbol>();

export async function refreshPosProfileReadiness(profileName: string): Promise<void> {
  const request = Symbol();
  const owner = useRootStore.getState?.().user?.name;
  const sessionKey = ownedSessionKey('posProfile');
  const current = () => pending.get(profileName) === request &&
    useRootStore.getState?.().user?.name === owner && sessionKey === ownedSessionKey('posProfile');
  pending.set(profileName, request);
  // A mutation invalidates the previous answer, even if the follow-up read fails.
  patchProfile(profileName, { floor_pairing_readiness: null });
  try {
    const full = await getPosProfileFull(profileName);
    if (!current() || full?.name !== profileName) return;
    patchProfile(profileName, {
      floor_pairing_readiness: full.floor_pairing_readiness ?? null,
      is_pin_session: full.is_pin_session === true,
      can_write_pos_profile: full.can_write_pos_profile === true,
      can_configure_floor_login: full.can_configure_floor_login === true,
      can_configure_floor_locks: full.can_configure_floor_locks === true,
      can_unpair_all_tablets: full.can_unpair_all_tablets === true,
      floor_pin_login: full.floor_pin_login === true,
    });
  } catch (error) {
    // A denied refresh removes admin access. A transport failure leaves readiness unavailable.
    const status = (error as { httpStatus?: number } | null)?.httpStatus;
    if (current() && (status === 401 || status === 403)) {
      patchProfile(profileName, { can_write_pos_profile: false });
    }
  } finally {
    if (pending.get(profileName) === request) pending.delete(profileName);
  }
}

function patchProfile(profileName: string, patch: Partial<PosProfileCombined>): void {
  const merge = (profile?: PosProfileCombined | null) =>
    profile?.name === profileName ? { ...profile, ...patch } : null;
  let updatedProfile: PosProfileCombined | null = null;

  if (typeof usePOSStore?.getState === 'function' && typeof usePOSStore?.setState === 'function') {
    const posState = usePOSStore.getState();
    const nextPos = merge(posState?.posProfile);
    if (nextPos) {
      updatedProfile = nextPos;
      usePOSStore.setState({ posProfile: nextPos });
    }
  }

  if (typeof useRootStore?.getState === 'function' && typeof useRootStore?.setState === 'function') {
    const rootState = useRootStore.getState();
    const nextRoot = merge(rootState?.posProfile);
    if (nextRoot) {
      updatedProfile ??= nextRoot;
      useRootStore.setState({ posProfile: nextRoot });
    }
  }

  try {
    const key = typeof ownedSessionKey === 'function' ? ownedSessionKey('posProfile') : null;
    const raw = key && typeof sessionStorage !== 'undefined' ? sessionStorage.getItem(key) : null;
    if (key && raw) {
      const cached = JSON.parse(raw) as PosProfileCombined;
      const nextCached = merge(cached);
      if (nextCached) {
        sessionStorage.setItem(key, JSON.stringify(nextCached));
      }
    }
  } catch {
    // Session storage is optional in restricted browser contexts.
  }

  if (updatedProfile) {
    try {
      syncProfilePairing(updatedProfile);
    } catch {
      // Ignore sync errors in unit tests with mocked stores.
    }
  }
}
