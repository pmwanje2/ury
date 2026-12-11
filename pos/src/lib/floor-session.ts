import { admittedFloorRequestUser } from '@ury/core/floor-request';
import { centralLoginPolicy } from '../../../packages/core/src/login-policy';
import { v4 as uuid } from 'uuid';
import { readGeneration, writeGeneration, readLogoutMarker, readLogoutOwner, writeLogoutMarker } from './logout-store';
import { hasWebLocks, queuedOrderOwner, withEmptyOutbox, withOutboxLogin } from '../offline/outbox';
import { showToast } from '@ury/ui';
import { FLOOR_TAB_LOCKED, boundTabGeneration, confirmedByPin, type FloorAuthMethod, confirmedTabUser, clearTabConfirmation, resetGuestTab, observeTabGeneration, revokeTabConfirmation, setFloorSessionMarker } from './floor-tab';
export { hasFloorSessionMarker, hasRecoveryConfirmation, needsFloorReconciliation, setFloorSessionMarker } from './floor-tab';
import { useEffect } from 'react';
import { call, disconnectQzPrinter, getSessionUser, logout, watchIdle } from '@ury/core';

const LEGACY_FLOOR_SESSION_MARKER = 'userAuth';
// Origin-wide because all tabs share the server session cookie.
const FLOOR_LOGOUT_FAILED_MARKER = 'ury_floor_logout_failed';
const FLOOR_HOME = '/pos';
// Cleared on sign-out: the previous user's cached profile and lookups.
const SESSION_KEYS = ['posProfile', 'payment_modes', 'menuCategories', 'customerGroups', 'territories'];

export interface FloorPadContext {
  floor_pin_login?: boolean;
  has_paired_cookie?: boolean;
  central_login?: boolean;
  policy_error?: boolean;
  idp_logout_url: string | null;
  social_logins?: Array<{ name: string; provider_name: string }>;
  social_provider?: string | null;
  auth_method?: 'pin' | 'floor_sso' | 'social_unverified';
  sso_state?: string;
  sso_user?: string;
  paired: boolean;
  till_open: boolean;
  min_length?: number;
  max_length?: number;
}

interface FloorUser {
  name?: string;
  roles: string[];
}

interface StayRoleProfile {
  custom_floor_stay_signed_in_roles?: Array<{ role?: string }>;
  floor_idle_signout_seconds?: number;
}

declare global {
  interface Window {
    csrf_token?: string;
    floor_pad?: FloorPadContext;
  }
}

export function getFloorPad(): FloorPadContext {
  const pad = typeof window === 'undefined' ? undefined : window.floor_pad;
  const boot = typeof window === 'undefined' ? undefined :
    (window as Window & { frappe?: { boot?: { central_login?: boolean; disable_user_pass_login?: number | boolean } } }).frappe?.boot;
  const policy = centralLoginPolicy(boot, pad?.central_login);
  return {
    paired: false, till_open: false, ...pad, central_login: policy === true,
    has_paired_cookie: pad?.has_paired_cookie ?? pad?.paired ?? false,
    policy_error: !!pad?.policy_error || policy === null ||
      typeof pad?.paired !== 'boolean' || typeof pad?.till_open !== 'boolean',
    idp_logout_url: pad?.idp_logout_url ?? null,
  };
}

const IDP_LOGOUT_STATE = 'ury_floor_idp_logout_state';
const IDP_LOGOUT_ATTEMPTED = 'ury_floor_idp_logout_attempted';
export const IDP_LOGOUT_FAILED = 'URY_FLOOR_IDP_LOGOUT_FAILED';

const IDP_LOGOUT_MAX_AGE = 28_800;

function clearPendingIdpLogout() {
  if (cookieValue(IDP_LOGOUT_STATE)) writePosCookie(IDP_LOGOUT_STATE, '; Max-Age=0');
  try { localStorage.removeItem(IDP_LOGOUT_STATE); } catch { /* Cookie-only marker. */ }
}

function readAttemptedIdpLogout(): string | null {
  try { return sessionStorage.getItem(IDP_LOGOUT_ATTEMPTED); } catch { return null; }
}

function markIdpLogoutAttempted(state: string): void {
  try { sessionStorage.setItem(IDP_LOGOUT_ATTEMPTED, state); } catch { /* Best-effort notice. */ }
}

function clearIdpLogoutAttempted(): void {
  try { sessionStorage.removeItem(IDP_LOGOUT_ATTEMPTED); } catch { /* Best-effort cleanup. */ }
}

export function pendingIdpLogout(): { state: string; expiresAt: number } | null {
  const cookie = cookieValue(IDP_LOGOUT_STATE);
  try {
    const raw = cookie ? decodeURIComponent(cookie) : localStorage.getItem(IDP_LOGOUT_STATE);
    if (raw === null) return null;
    const marker = JSON.parse(raw);
    const age = Date.now() - marker.createdAt;
    if (getFloorPad().idp_logout_url && typeof marker.state === 'string' && marker.state &&
        Number.isFinite(marker.createdAt) && age >= 0 && age < IDP_LOGOUT_MAX_AGE * 1000) {
      return { state: marker.state, expiresAt: marker.createdAt + IDP_LOGOUT_MAX_AGE * 1000 };
    }
  } catch { /* Ignore legacy, unreadable or malformed markers. */ }
  clearPendingIdpLogout();
  return null;
}

export function finishIdpLogoutReturn(): 'none' | 'completed' | 'failed' {
  const pending = pendingIdpLogout();
  const attempted = readAttemptedIdpLogout();
  if (!pending && !attempted) return 'none';
  let url: URL;
  try {
    url = new URL(window.location.href);
  } catch {
    clearIdpLogoutAttempted();
    return attempted ? 'failed' : 'none';
  }
  const returnedState = url.pathname === FLOOR_HOME ? url.searchParams.get('state') : null;
  if (pending && returnedState === pending.state) {
    clearPendingIdpLogout();
    clearIdpLogoutAttempted();
    url.searchParams.delete('state');
    window.history.replaceState(window.history.state, '', url.pathname + url.search + url.hash);
    return 'completed';
  }
  if (attempted) {
    clearIdpLogoutAttempted();
    if (returnedState === attempted) {
      clearPendingIdpLogout();
      url.searchParams.delete('state');
      window.history.replaceState(window.history.state, '', url.pathname + url.search + url.hash);
      return 'completed';
    }
    return 'failed';
  }
  return 'none';
}

// Fetch port blocking: https://fetch.spec.whatwg.org/#port-blocking
const FETCH_BAD_PORTS = new Set([
  0, 1, 7, 9, 11, 13, 15, 17, 19, 20, 21, 22, 23, 25, 37, 42, 43, 53, 69, 77, 79, 87, 95,
  101, 102, 103, 104, 109, 110, 111, 113, 115, 117, 119, 123, 135, 137, 139, 143, 161, 179,
  389, 427, 465, 512, 513, 514, 515, 526, 530, 531, 532, 540, 548, 554, 556, 563, 587, 601,
  636, 989, 990, 993, 995, 1719, 1720, 1723, 2049, 3659, 4045, 4190, 5060, 5061, 6000, 6566,
  6665, 6666, 6667, 6668, 6669, 6679, 6697, 10080,
]);

function idpLogoutTarget(endpoint: string, state: string): string | null {
  try {
    const url = new URL(endpoint);
    if (url.protocol !== 'https:' || (url.port !== '' && FETCH_BAD_PORTS.has(Number(url.port))) ||
        url.username || url.password || /[\\#\s]/.test(endpoint)) return null;
    url.searchParams.set('state', state);
    return url.href;
  } catch {
    return null;
  }
}

const SSO_PENDING = 'ury_floor_sso_pending';

function bootSession() {
  return (window as Window & { frappe?: { boot?: { receipt_copy_session?: string } } }).frappe?.boot?.receipt_copy_session;
}

export function hasIdpLogoutEndpoint(): boolean {
  const endpoint = getFloorPad().idp_logout_url;
  return Boolean(endpoint && idpLogoutTarget(endpoint, 'probe'));
}

export function startDeviceIdpLogout(): boolean {
  const endpoint = getFloorPad().idp_logout_url;
  clearPendingIdpLogout();
  if (!endpoint) return false;
  const state = uuid();
  const target = idpLogoutTarget(endpoint, state);
  if (!target) return false;
  markIdpLogoutAttempted(state);
  try {
    window.location.replace(target);
  } catch {
    clearIdpLogoutAttempted();
    return false;
  }
  return true;
}

export async function startFloorSso(provider: string, recoveryOwner?: string) {
  const expectedOwner = recoveryOwner ?? await queuedOrderOwner();
  await withOutboxLogin(expectedOwner, async owner => {
    if (provider === 'maximus') {
      const pending = pendingIdpLogout();
      const endpoint = getFloorPad().idp_logout_url;
      if (pending && endpoint) {
        // One-shot semantics: clear before navigating so a failed IdP redirect never loops.
        clearPendingIdpLogout();
        const target = idpLogoutTarget(endpoint, pending.state);
        if (target) {
          markIdpLogoutAttempted(pending.state);
          try {
            window.location.replace(target);
          } catch {
            clearIdpLogoutAttempted();
            throw new Error(IDP_LOGOUT_FAILED);
          }
          return;
        }
      }
    }
    const { result, generation } = await requestFloorLogin(() => call.post<{
      message: { auth_url: string; previous_session: string };
    }>('ury.www.pos.start_floor_sso', { provider }));
    const { auth_url, previous_session: previousSession } = result.message;
    const state = new URL(auth_url).searchParams.get('state');
    if (!previousSession || !state) throw new Error();
    // Observe the attempt without confirming a user. An unsuccessful return on
    // this generation still needs the ordinary cold-boot or recovery check.
    clearTabConfirmation();
    observeTabGeneration(generation);
    if (recoveryOwner || owner) sessionStorage.setItem('ury_floor_reconcile', 'pending');
    sessionStorage.setItem(SSO_PENDING, JSON.stringify({
      state, startedAt: Date.now(), generation, recoveryOwner: recoveryOwner ?? owner, previousSession,
    }));
    window.location.assign(auth_url);
  });
}

export async function finishFloorSso(user?: string) {
  const raw = sessionStorage.getItem(SSO_PENDING);
  sessionStorage.removeItem(SSO_PENDING);
  const url = new URL(window.location.href);
  url.searchParams.delete('sso_login');
  window.history.replaceState(window.history.state, '', url.pathname + url.search + url.hash);
  if (!raw || !user || user === 'Guest') return;
  const pending = JSON.parse(raw);
  const age = Date.now() - pending.startedAt;
  const pad = getFloorPad();
  // A cancelled IdP visit must never confirm the surviving server cookie.
  if (!Number.isFinite(pending.startedAt) || age < 0 || age > 300_000 ||
      !pending.state || pending.state !== pad.sso_state || user !== pad.sso_user ||
      typeof pending.generation !== 'string' || !pending.generation ||
      !pending.previousSession || !bootSession() || bootSession() === pending.previousSession ||
      (pending.recoveryOwner !== null && pending.recoveryOwner !== user)) return;
  await withOutboxLogin(pending.recoveryOwner, async () => {
    await confirmVerifiedLogin(user, !!pending.recoveryOwner, pending.generation);
  });
}

export function isFloorPadActive(): boolean {
  const pad = getFloorPad();
  return pad.paired === true && pad.till_open === true;
}

export function openFloorLogoutChannel(): BroadcastChannel | undefined {
  try { return new BroadcastChannel('ury-floor-logout'); } catch { return undefined; }
}

const GENERATION_KEY = 'ury_floor_generation';

function cookieValue(key: string): string {
  return document.cookie.split('; ').find(pair => pair.startsWith(key + '='))?.slice(key.length + 1) ?? '';
}

function writePosCookie(key: string, value: string): void {
  const secure = location.protocol === 'https:' ? '; Secure' : '';
  document.cookie = key + '=' + value + '; Path=/pos; SameSite=Strict' + secure;
}

function writeLogoutCookie(failed: boolean): void {
  writePosCookie(FLOOR_LOGOUT_FAILED_MARKER, failed ? '1; Max-Age=34560000' : '; Max-Age=0');
}

// A read-only store can retain an older token. The logical timestamp orders the
// replicas, and the UUID distinguishes simultaneous writers without Web Locks.
function newestGeneration(durable: string | undefined): string {
  let local = '';
  try { local = localStorage.getItem(GENERATION_KEY) || ''; } catch { /* Other replicas remain readable. */ }
  let cookie = '';
  try { cookie = cookieValue(GENERATION_KEY); } catch { /* A cookie policy can disable the mirror. */ }
  return [durable || '', local, cookie].sort().pop()!;
}

export async function currentFloorGeneration(): Promise<string> {
  return newestGeneration(typeof indexedDB === 'undefined' ? undefined : await readGeneration());
}

async function rotateGeneration(current: string): Promise<string> {
  const time = Math.max(Date.now(), Number(current.split(':')[0]) + 1);
  const generation = String(time).padStart(16, '0') + ':' + uuid();
  let saved = false;
  try { await writeGeneration(generation); saved = true; } catch { /* A full database can remain readable. */ }
  try { localStorage.setItem(GENERATION_KEY, generation); saved = true; } catch { /* Quota or storage policy. */ }
  try {
    writePosCookie(GENERATION_KEY, generation + '; Max-Age=34560000');
    saved ||= cookieValue(GENERATION_KEY) === generation;
  } catch { /* Cookie storage may be disabled. */ }
  if (!saved) throw new Error('Unable to persist POS session generation');
  return generation;
}

function announceSessionChange(type: 'logout' | 'login' | 'invalidate', generation?: string): void {
  const channel = openFloorLogoutChannel();
  try { channel?.postMessage({ type, generation }); } catch { /* Mounted guards also poll. */ }
  finally { channel?.close(); }
}

function hasLogoutCookie(): boolean {
  return document.cookie.split('; ').includes(FLOOR_LOGOUT_FAILED_MARKER + '=1');
}

export function hasFloorLogoutFailureMarker(): boolean {
  try {
    return !!(hasLogoutCookie() || localStorage.getItem(FLOOR_LOGOUT_FAILED_MARKER)
      || sessionStorage.getItem(FLOOR_LOGOUT_FAILED_MARKER));
  } catch {
    return true;
  }
}

// A private retry survives another tab clearing the shared failure markers.
export function revokeStaleLogoutRetry(generation: string, retry = sessionStorage.getItem(FLOOR_LOGOUT_FAILED_MARKER)): boolean {
  if (retry === null || (generation !== '' && retry === generation)) return false;
  revokeTabConfirmation();
  sessionStorage.removeItem(FLOOR_LOGOUT_FAILED_MARKER);
  return true;
}

export async function readFloorLogoutFailureMarker(): Promise<boolean> {
  try { return await readLogoutMarker() || hasFloorLogoutFailureMarker(); } catch { return true; }
}

function clearLogoutMirrors(): void {
  try {
    if (hasLogoutCookie()) writeLogoutCookie(false);
  } finally {
    try { localStorage.removeItem(FLOOR_LOGOUT_FAILED_MARKER); }
    finally { sessionStorage.removeItem(FLOOR_LOGOUT_FAILED_MARKER); }
  }
}

export async function clearFloorLogoutFailureMarker(): Promise<void> {
  // A verified login can clear a cookie-only failure even when IndexedDB is read-only.
  if (await readLogoutMarker()) await writeLogoutMarker(null);
  clearLogoutMirrors();
}

// A fresh page may inherit a locked tab even after the server ended its session.
export async function recoverGuestBoot(generation: string, stillBooting: () => boolean): Promise<boolean> {
  try {
    return await withEmptyOutbox(async () => {
      const guest = await call.get<{ message: boolean }>('ury.ury_pos.floor_pin.is_guest_session');
      if (guest.message !== true || generation !== await currentFloorGeneration() || !stillBooting()) return false;
      await clearFloorLogoutFailureMarker();
      if (generation !== await currentFloorGeneration() || !stillBooting()) return false;
      resetGuestTab();
      sessionStorage.removeItem(SSO_PENDING);
      observeTabGeneration(generation);
      return true;
    });
  } catch { return false; }
}

export async function unpairFloorDevice(expectedUser: string, pin?: string): Promise<void> {
  await withEmptyOutbox(async () => {
    const generation = await currentFloorGeneration();
    const bound = boundTabGeneration();
    if (expectedUser !== 'Guest' && (bound === null || (bound ?? '') !== generation)) {
      revokeTabConfirmation();
      window.dispatchEvent(new Event(FLOOR_TAB_LOCKED));
      throw new Error('URY_FLOOR_SESSION_MISMATCH');
    }
    try {
      await call.post('ury.ury_pos.floor_pin.unpair_device', { expected_user: expectedUser, ...(pin ? { pin } : {}) });
    } catch (error) {
      // A refused unpair leaves this session intact. Fence a concurrent cookie change.
      await checkSessionGeneration(generation);
      throw error;
    }
    let next: string | undefined;
    try {
      next = await rotateGeneration(await currentFloorGeneration());
    } finally {
      announceSessionChange('logout', next);
      try { revokeTabConfirmation(); }
      finally { window.location.assign(FLOOR_HOME); }
    }
  });
}

// A login POST may replace the shared cookie even when its response never arrives.
export async function beginFloorLogin(): Promise<string> {
  return rotateGeneration(await currentFloorGeneration());
}

// Check at the HTTP boundary, including OTP challenges and rejected responses.
// The browser can apply Set-Cookie before JavaScript gets to inspect the result.
export async function requestFloorLogin<T>(request: () => Promise<T>): Promise<{ result: T; generation: string }> {
  const generation = await beginFloorLogin();
  observeTabGeneration(generation);
  try {
    return { result: await request(), generation };
  } finally {
    await checkSessionGeneration(generation);
  }
}

async function checkSessionGeneration(generation: string): Promise<void> {
  const current = await currentFloorGeneration().catch(() => undefined);
  if (current !== generation) {
    let fence: string | undefined;
    try {
      fence = await rotateGeneration(current ?? newestGeneration(generation));
    } finally {
      announceSessionChange('invalidate', fence);
    }
    throw new Error('Sign-in was superseded');
  }
}

export async function confirmVerifiedLogin(user: string, recovery: boolean, generation: string, method: FloorAuthMethod = 'full'): Promise<void> {
  const requireCurrentAttempt = async () => {
    if (generation !== await currentFloorGeneration()) throw new Error('Sign-in was superseded');
  };
  await requireCurrentAttempt();
  await clearFloorLogoutFailureMarker();
  await requireCurrentAttempt();
  setFloorSessionMarker(user, recovery, generation, method);
  announceSessionChange('login', generation);
}

export function isStaySignedIn(user: FloorUser, profile: unknown): boolean {
  const pad = getFloorPad();
  if (confirmedByPin(user.name) || pad.auth_method === 'pin' || pad.auth_method === 'floor_sso' ||
      (pad.paired && (pad.central_login || pad.auth_method === 'social_unverified'))) return false;
  const stayRoles = profile && typeof profile === 'object'
    ? ((profile as StayRoleProfile).custom_floor_stay_signed_in_roles ?? [])
    : [];
  return user.roles.some((role) => stayRoles.some((row) => row.role === role));
}

export function useFloorIdle(user: FloorUser | null, profile: StayRoleProfile | null): void {
  useEffect(() => {
    const pad = getFloorPad();
    const pairedPhase2 = pad.paired === true && (pad.central_login === true || pad.auth_method === 'floor_sso');
    if (!user || !profile || (!pairedPhase2 && !isFloorPadActive()) || isStaySignedIn(user, profile)) return;

    const seconds = profile.floor_idle_signout_seconds ?? 0;
    if (seconds <= 0) return;

    let cancelSignOut: (() => void) | undefined;
    return watchIdle(
      () => { cancelSignOut = retryFloorSignOut(); },
      seconds * 1000,
      () => cancelSignOut?.(),
    );
  }, [profile, user]);
}

type SignOutResult = 'signed_out' | 'logout_failed' | 'blocked' | 'cancelled';

// Recheck under the outbox lock, including when replay ran in a different tab.
export function retryFloorSignOut(onResult?: (result: SignOutResult) => void, retryingFailedLogout = false, admittedUser?: string): () => void {
  let cancelled = false;
  let timer: ReturnType<typeof setTimeout>;
  const attempt = async () => {
    const result = await floorSignOut(() => !cancelled, retryingFailedLogout, admittedUser);
    if (cancelled) return;
    onResult?.(result);
    if (result === 'blocked') timer = setTimeout(attempt, 5000);
  };
  void attempt();
  return () => {
    cancelled = true;
    clearTimeout(timer);
  };
}

/**
 * End a shared-tablet session even when the server cannot answer, so the next
 * waiter never inherits the previous user's tab state.
 */
export async function floorSignOut(stillRequested?: () => boolean, retryingFailedLogout = false, admittedUser?: string): Promise<SignOutResult> {
  let outcome: SignOutResult = 'cancelled';
  try {
    await withEmptyOutbox(async () => {
      if (stillRequested) {
        if (retryingFailedLogout && !await readFloorLogoutFailureMarker()) {
          outcome = 'signed_out';
          return;
        }
        if (!stillRequested()) return;
      }
      outcome = await endFloorSession(retryingFailedLogout, stillRequested, admittedUser);
    });
    return outcome;
  } catch (error) {
    if (!stillRequested) showToast.error(error instanceof Error ? error.message : String(error));
    return 'blocked';
  }
}

function lockLogoutTab(): false {
  try {
    revokeTabConfirmation();
  } finally {
    window.dispatchEvent(new Event(FLOOR_TAB_LOCKED));
    window.location.replace(FLOOR_HOME);
  }
  return false;
}

export async function logoutWithFloorMarker(stillRequested?: () => boolean, admittedUser?: string, retry = false): Promise<boolean | undefined> {
  // Check the caller after acquiring the same lock used by verified login.
  if (!hasWebLocks()) return lockLogoutTab();
  const bound = boundTabGeneration();
  if (bound === null) return lockLogoutTab();
  const privateRetry = sessionStorage.getItem(FLOOR_LOGOUT_FAILED_MARKER);

  // Without a snapshot, only a pristine origin (or a matching private retry) can log out.
  const expected = bound ?? privateRetry ?? '';
  const current = await currentFloorGeneration().catch(() =>
    expected === '' && typeof indexedDB === 'undefined' ? newestGeneration(undefined) : undefined,
  );
  if (privateRetry !== null) {
    if (current === undefined) return lockLogoutTab();
    if (revokeStaleLogoutRetry(current, privateRetry)) return false;
  }
  if (expected !== current) return lockLogoutTab();

  // Desk logins can replace the cookie without advancing the POS generation.
  const owner = confirmedTabUser() ?? admittedFloorRequestUser() ?? admittedUser;
  if (!owner || owner === 'Guest' || (admittedUser && admittedUser !== owner) || getSessionUser() !== owner) {
    if (privateRetry !== null) {
      try { sessionStorage.removeItem(FLOOR_LOGOUT_FAILED_MARKER); } catch { /* Best-effort cleanup. */ }
    }
    return lockLogoutTab();
  }
  if (retry || privateRetry !== null) {
    let failedOwner: string | null | undefined;
    try { failedOwner = localStorage.getItem(FLOOR_LOGOUT_FAILED_MARKER); } catch { /* Try IndexedDB. */ }
    if (!failedOwner) failedOwner = await readLogoutOwner().catch(() => undefined);
    if (failedOwner !== owner) {
      if (privateRetry !== null) {
        try { sessionStorage.removeItem(FLOOR_LOGOUT_FAILED_MARKER); } catch { /* Best-effort cleanup. */ }
      }
      return lockLogoutTab();
    }
  }

  // Activity may cancel an idle logout while its generation is being read.
  if (stillRequested && !stillRequested()) return undefined;

  // Persist before the network request: the tab may close while logout is in flight.
  try { clearTabConfirmation(); } catch { /* Still attempt server logout. */ }
  let localSaved = false;
  try {
    localStorage.setItem(FLOOR_LOGOUT_FAILED_MARKER, owner);
    localSaved = true;
  } catch { /* Use the generation-bound private marker when local storage is full. */ }
  try {
    await writeLogoutMarker(owner);
  } catch {
    // Both quota pools can be exhausted. Leave a POS-scoped flag and still attempt server logout.
    if (!localSaved) {
      try { writeLogoutCookie(true); }
      catch { /* Still attempt server logout if the browser also refuses cookies. */ }
    }
  }
  let generation: string | undefined;
  try { generation = await rotateGeneration(current); } catch { /* Still attempt server logout. */ }
  try {
    if (!localSaved || privateRetry !== null) {
      // An unpersisted generation cannot authorize a future server retry.
      sessionStorage.setItem(FLOOR_LOGOUT_FAILED_MARKER, generation ?? 'unbound');
    }
  } catch { /* The origin-wide failure markers still protect accessible storage. */ }
  announceSessionChange('logout', generation);
  let signedOut;
  try {
    signedOut = await logout(owner);
  } catch (error) {
    if (error instanceof Error && error.message === 'URY_FLOOR_SESSION_MISMATCH') {
      // The server session no longer belongs to owner; clear optimistically written
      // failure markers for this attempt unless a newer generation superseded them.
      try { sessionStorage.removeItem(FLOOR_LOGOUT_FAILED_MARKER); } catch { /* Best-effort cleanup. */ }
      const currentAfter = await currentFloorGeneration().catch(() => undefined);
      if (!generation || currentAfter === generation) {
        try { await writeLogoutMarker(null); } catch { /* Keep locking locally. */ }
        try { clearLogoutMirrors(); } catch { /* Keep locking locally. */ }
      }
      return lockLogoutTab();
    }
    signedOut = false;
  }
  if (signedOut === false) {
    // A retry from this control belongs to the generation its own logout attempt created.
    try {
      if (generation) observeTabGeneration(generation);
    } catch { /* Without a snapshot a retry will lock locally if the origin has advanced. */ }
    return false;
  }
  // The server session has ended. Attempt each cleanup even if the durable store is unavailable.
  try { await writeLogoutMarker(null); } catch { /* A surviving marker keeps the next boot locked. */ }
  try { clearLogoutMirrors(); } catch { /* The server session has ended. */ }
  return true;
}

async function endFloorSession(retryingFailedLogout: boolean, stillRequested?: () => boolean, admittedUser?: string): Promise<SignOutResult> {
  const retrying = retryingFailedLogout || hasFloorLogoutFailureMarker();
  const signedOut = await logoutWithFloorMarker(stillRequested, admittedUser, retrying);
  if (signedOut === undefined) return 'cancelled';
  if (!signedOut && boundTabGeneration() === null) return 'logout_failed';
  for (const key of SESSION_KEYS) {
    try { sessionStorage.removeItem(key); } catch { /* Keep clearing accessible keys. */ }
  }
  try { localStorage.removeItem(LEGACY_FLOOR_SESSION_MARKER); } catch { /* Storage may be disabled. */ }
  disconnectQzPrinter();
  if (signedOut && startIdpLogout()) return 'signed_out';
  if (!retrying || signedOut) window.location.replace(FLOOR_HOME);
  return signedOut ? 'signed_out' : 'logout_failed';
}

export function startIdpLogout(): boolean {
  const { auth_method, social_provider, idp_logout_url } = getFloorPad();
  if (social_provider !== 'maximus' || !idp_logout_url || (auth_method !== 'floor_sso' && auth_method !== 'social_unverified')) return false;
  const state = uuid();
  const target = idpLogoutTarget(idp_logout_url, state);
  if (!target) return false;
  const marker = JSON.stringify({ state, createdAt: Date.now() });
  try {
    localStorage.setItem(IDP_LOGOUT_STATE, marker);
  } catch {
    writePosCookie(IDP_LOGOUT_STATE, encodeURIComponent(marker) + '; Max-Age=' + IDP_LOGOUT_MAX_AGE);
  }
  window.location.replace(target);
  return true;
}
