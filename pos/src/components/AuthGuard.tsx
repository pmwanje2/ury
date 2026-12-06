import React, { Suspense, useEffect, useLayoutEffect, useState } from 'react';
import { bindFloorRequestUser, disposeFloorRequests } from '@ury/core/floor-request';
import { useRootStore } from '../store/root-store';
import { Button } from '@ury/ui';
import { Spinner } from '@ury/ui';
import { RefreshCw } from 'lucide-react';
import { t } from '../i18n'
import FloorPinPad, { LoginPolicyRetry } from './FloorPinPad';
import OutboxPanel from './OutboxPanel';
import { assertOutboxEmpty, onOutboxMembershipChange, queuedProfilesFor, type OfflineProfile, type OfflineUser } from '../offline/outbox';
import { FLOOR_TAB_LOCKED, boundTabGeneration, confirmedTabUser, clearTabConfirmation, observeTabGeneration, revokeTabConfirmation } from '../lib/floor-tab';
import { getPosProfileFull } from '../lib/pos-profile-api';
import {
  recoverGuestBoot,
  retryFloorSignOut,
  finishFloorSso,
  needsFloorReconciliation,
  hasFloorLogoutFailureMarker,
  readFloorLogoutFailureMarker,
  revokeStaleLogoutRetry,
  currentFloorGeneration,
  openFloorLogoutChannel,
  hasFloorSessionMarker,
  hasRecoveryConfirmation,
  isFloorPadActive,
  getFloorPad,
  isStaySignedIn,
  useFloorIdle,
} from '../lib/floor-session';

const LazyOutletPickerDialog = React.lazy(() =>
  import('./OutletSwitcher').then((mod) => ({ default: mod.OutletPickerDialog })),
);

const SESSION_CHECK_INTERVAL_MS = 5000;

interface Props {
  children: React.ReactNode;
}

// Install the identity before mounting children: even their first request must be bound.
function CashierWorkspace({ user, children }: Props & { user: string }) {
  const [bound, setBound] = useState<string>();
  useLayoutEffect(() => {
    const release = bindFloorRequestUser(user, () => {
      revokeTabConfirmation();
      window.dispatchEvent(new Event(FLOOR_TAB_LOCKED));
    });
    setBound(user);
    return release;
  }, [user]);
  return bound === user ? <>{children}</> : null;
}

function RecoveryOutbox({ profile, user }: { profile: OfflineProfile | null; user: OfflineUser }) {
  const [otherProfiles, setOtherProfiles] = useState<OfflineProfile[]>([]);
  const [loadFailed, setLoadFailed] = useState(false);
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    let active = true;
    const load = async () => {
      const names = await queuedProfilesFor(user.name);
      const others = await Promise.allSettled(names.filter((name) => name !== profile?.name).map(getPosProfileFull));
      if (active) {
        setOtherProfiles(others.flatMap((result) => result.status === 'fulfilled' ? [result.value] : []));
        setLoadFailed(others.some((result) => result.status === 'rejected'));
      }
    };
    void load().catch(() => { if (active) setLoadFailed(true); });
    return () => { active = false; };
  }, [profile?.name, user.name, attempt]);

  return (
    <div className="flex min-h-screen flex-col items-center justify-center gap-4 px-6">
      <p role="status">{t('floor_pin.pending_signout')}</p>
      {profile && <OutboxPanel posProfile={profile} user={user} />}
      {otherProfiles.map((outlet) => <OutboxPanel key={outlet.name} posProfile={outlet} user={user} />)}
      {loadFailed && <Button variant="outline" onClick={() => setAttempt(attempt + 1)}>{t('floor_pin.retry_outbox')}</Button>}
    </div>
  );
}

function OwnerSignIn({ user, passwordOnly }: { user: OfflineUser; passwordOnly: boolean }) {
  return (
    <>
      {!getFloorPad().central_login && <p role="status" className="px-6 py-3 text-center">{t('floor_pin.owner_required')}</p>}
      <FloorPinPad recoveryOwner={user.name} usernameOnly={passwordOnly} />
    </>
  );
}

function UnconfirmedWorkspace({ user, children }: Props & { user: OfflineUser }) {
  const [empty, setEmpty] = useState<boolean | null>(null);
  useEffect(() => {
    let revision = 0;
    const check = async () => {
      const current = ++revision;
      try {
        await assertOutboxEmpty();
        if (current === revision) setEmpty(true);
      } catch {
        if (current === revision) setEmpty(false);
      }
    };
    const stop = onOutboxMembershipChange(() => {
      setEmpty((previous) => previous === true ? null : previous);
      void check();
    });
    const timer = window.setInterval(check, SESSION_CHECK_INTERVAL_MS);
    window.addEventListener('focus', check);
    void check();
    return () => {
      revision++;
      window.clearInterval(timer);
      stop();
      window.removeEventListener('focus', check);
    };
  }, []);

  if (empty === null) return <Spinner message={t('common.loading')} />;
  if (!empty) return <OwnerSignIn user={user} passwordOnly={!isFloorPadActive()} />;
  return <CashierWorkspace user={user.name}>{children}</CashierWorkspace>;
}

function ColdBootSignOut({ profile, user, passwordOnly, failedLogout }: { failedLogout: boolean; profile: OfflineProfile | null; user: OfflineUser; passwordOnly: boolean }) {
  const [state, setState] = useState<'checking' | 'blocked' | 'signed_out' | 'logout_failed'>('checking');

  useEffect(() => retryFloorSignOut((result) => {
    if (result !== 'cancelled') setState(result);
  }, failedLogout, user.name), [failedLogout, user.name]);

  if (state === 'signed_out' || state === 'logout_failed') return <FloorPinPad guestSignIn={state === 'signed_out'} usernameOnly={passwordOnly || state === 'logout_failed'} />;
  if (state === 'checking') return <Spinner message={t('common.loading')} />;
  if (failedLogout || !hasRecoveryConfirmation(user.name) || hasFloorLogoutFailureMarker()) {
    return <OwnerSignIn user={user} passwordOnly={passwordOnly} />;
  }
  return <CashierWorkspace user={user.name}><RecoveryOutbox profile={profile} user={user} /></CashierWorkspace>;
}

const AuthGuard: React.FC<Props> = ({ children }) => {
  const { 
    checkAuth, 
    user, 
    isLoading: authLoading, 
    error: authError,
    fetchPosProfile,
    posProfile,
    requiresOutletSelection = false,
    availableOutlets = [],
    isLoading: configLoading,
    error: configError,
    hasAccess,
  } = useRootStore();

  // State to track if we're rechecking permissions
  const [isRechecking, setIsRechecking] = useState(false);
  useLayoutEffect(() => disposeFloorRequests, []);
  const currentUser = React.useRef(user);
  currentUser.current = user;
  const floorPadActive = isFloorPadActive();
  const [gate, setGate] = useState<'checking' | 'ready' | 'failed' | 'revoked'>('checking');
  useEffect(() => {
    let active = true;
    let locked = false;
    let admitted = false;
    const closeWorkspace = () => {
      locked = true;
      setGate('revoked');
    };
    const lockTab = () => {
      closeWorkspace();
      revokeTabConfirmation();
    };
    let initialCheck = true;
    let recovering = false;
    const check = async () => {
      if (locked || recovering) return;
      try {
        const previousBinding = boundTabGeneration();
        const [failed, generation] = await Promise.all([readFloorLogoutFailureMarker(), currentFloorGeneration()]);
        if (!active || locked || recovering) return;
        const bound = boundTabGeneration();
        if (bound !== previousBinding) return;
        const stale = failed || (bound !== undefined && bound !== generation) || needsFloorReconciliation() || !!confirmedTabUser();
        if (initialCheck && !currentUser.current && stale) {
          initialCheck = false;
          recovering = true;
          const recovered = await recoverGuestBoot(generation, () => active && !locked && !admitted && !currentUser.current);
          recovering = false;
          if (recovered) {
            admitted = true;
            setGate('ready');
            return;
          }
          // Recovery consulted the server. Re-read the shared state before admission.
          if (active && !locked) await check();
          return;
        }
        initialCheck = false;
        if (revokeStaleLogoutRetry(generation)) {
          locked = true;
          setGate('revoked');
        } else if (bound === undefined ? admitted : bound !== generation) {
          // Another tab can already own the server cookie. Only lock this workspace.
          lockTab();
        } else if (failed) {
          locked = true;
          setGate('failed');
          clearTabConfirmation();
          observeTabGeneration(generation);
        } else {
          // Bind before mounting any workspace control, including an unconfirmed stay-role layout.
          if (bound === undefined) observeTabGeneration(generation);
          admitted = true;
          setGate('ready');
        }
      } catch {
        if (active) lockTab();
      }
    };
    const channel = openFloorLogoutChannel();
    if (channel) channel.onmessage = ({ data }) => {
      if (!active || locked) return;
      try {
        const bound = boundTabGeneration();
        const generationChanged = (data?.type === 'login' || data?.type === 'invalidate') && bound !== data.generation;
        if (bound !== undefined && (data?.type === 'logout' || generationChanged)) {
          lockTab();
          return;
        }
      } catch { lockTab(); return; }
      void check();
    };
    const onGenerationChange = (event: StorageEvent) => {
      if (event.key === 'ury_floor_generation') void check();
    };
    const timer = window.setInterval(check, SESSION_CHECK_INTERVAL_MS);
    window.addEventListener('storage', onGenerationChange);
    window.addEventListener(FLOOR_TAB_LOCKED, closeWorkspace);
    window.addEventListener('focus', check);
    document.addEventListener('visibilitychange', check);
    void check();
    return () => {
      active = false;
      channel?.close();
      window.removeEventListener('storage', onGenerationChange);
      window.removeEventListener(FLOOR_TAB_LOCKED, closeWorkspace);
      window.clearInterval(timer);
      window.removeEventListener('focus', check);
      document.removeEventListener('visibilitychange', check);
    };
  }, []);
  const logoutFailed = gate === 'failed' || hasFloorLogoutFailureMarker();
  const recovery = needsFloorReconciliation();

  // A surviving cookie on a paired tablet must not admit the previous waiter.
  const pad = getFloorPad();
  const socialUnverified = pad.paired && pad.auth_method === 'social_unverified';
  const floorCredential = pad.auth_method === 'pin' || pad.auth_method === 'floor_sso';
  const coldBoot = Boolean(user && !user.provisional && !logoutFailed && (
    socialUnverified || (!hasFloorSessionMarker(user.name) && (
      (pad.paired && floorCredential) || (floorPadActive && posProfile && !isStaySignedIn(user, posProfile))
    ))
  ));

  const showFloorPad = floorPadActive && (!user || user.provisional || coldBoot || logoutFailed);
  useFloorIdle(gate === 'revoked' || showFloorPad || logoutFailed || recovery ? null : user, posProfile);

  useEffect(() => {
    const onLogoutMarker = (event: StorageEvent) => {
      if (event.key === 'ury_floor_logout_failed') window.location.reload();
    };
    window.addEventListener('storage', onLogoutMarker);
    // Start auth check
    checkAuth();
    return () => window.removeEventListener('storage', onLogoutMarker);
  }, [checkAuth]);

  // Once we have a user, fetch POS profile
  useEffect(() => {
    if (user) {
      fetchPosProfile();
    }
  }, [user, fetchPosProfile]);

  // Keep root-store profile synced when an already-loaded session switches outlets in Header
  useEffect(() => {
    if (!user || !posProfile) return;
    const handleOutletSwitched = () => {
      void fetchPosProfile(true);
    };
    window.addEventListener('pos:outlet-switched', handleOutletSwitched);
    return () => window.removeEventListener('pos:outlet-switched', handleOutletSwitched);
  }, [user, posProfile, fetchPosProfile]);

  // Show loading state while either auth or config is loading
  if (gate === 'checking' || authLoading || (user && configLoading) || isRechecking) {
    return (
      <div className="min-h-screen">
        <Spinner  message={t('common.loading')} />
      </div>
    );
  }

  if (gate === 'revoked') return <FloorPinPad usernameOnly offline={user?.provisional} />;

  if ((coldBoot || logoutFailed || recovery) && user && !user.provisional) {
    return <ColdBootSignOut key={JSON.stringify([posProfile?.name, user.name])} profile={posProfile} user={user} failedLogout={!!logoutFailed} passwordOnly={!!logoutFailed || !floorPadActive} />;
  }

  if (logoutFailed || recovery) return <FloorPinPad usernameOnly offline={user?.provisional} />;

  if (pad.central_login && (!user || user.provisional)) return <FloorPinPad guestSignIn={!user} />;

  if (authError || configError) {
    return (
      <div className="flex items-center justify-center min-h-screen">
        <div className="text-center">
          <div className="text-red-600 text-xl mb-4">⚠️</div>
          <h2 className="text-xl font-semibold text-gray-800 mb-2">{t('auth.access_denied')}</h2>
          <p className="text-gray-600">{authError || configError}</p>
        </div>
      </div>
    );
  }

  if (showFloorPad) {
    return <FloorPinPad guestSignIn={!user} offline={user?.provisional} />;
  }

  if (!user) {
    return <FloorPinPad guestSignIn usernameOnly />;
  }

  if (requiresOutletSelection && !posProfile) {
    return (
      <CashierWorkspace user={user.name}><Suspense
        fallback={
          <div className="min-h-screen">
            <Spinner message={t('common.loading')} />
          </div>
        }
      >
        <LazyOutletPickerDialog
          open={true}
          mandatory={true}
          outlets={availableOutlets}
          onOpenChange={() => {}}
          onSwitched={async () => {
            await fetchPosProfile(true);
          }}
        />
      </Suspense></CashierWorkspace>
    );
  }

  if (!posProfile) {
    return (
      <div className="flex items-center justify-center min-h-screen">
        <div className="text-center">
          <div className="text-amber-600 text-xl mb-4">⚠️</div>
          <h2 className="text-xl font-semibold text-gray-800 mb-2">{t('auth.configuration_error')}</h2>
          <p className="text-gray-600">{t('auth.profile_not_found')}</p>
        </div>
      </div>
    );
  }

  if (!hasAccess) {
    return (
      <div className="flex items-center justify-center min-h-screen">
        <div className="text-center">
          <div className="text-amber-600 text-xl mb-4">🔒</div>
          <h2 className="text-xl font-semibold text-gray-800 mb-2">{t('auth.permission_required')}</h2>
          <p className="text-gray-600">{t('auth.no_permission')}</p>
          <Button 
            variant="outline"
            className="mt-4"
            onClick={async () => {
              setIsRechecking(true);
              try {
                await fetchPosProfile(true); // Force refresh the POS profile
              } finally {
                setIsRechecking(false);
              }
            }}
          >
            <RefreshCw className="w-4 h-4 me-2" />
            {t('auth.recheck')}
          </Button>
        </div>
      </div>
    );
  }

  if (!hasFloorSessionMarker(user.name)) {
    return <UnconfirmedWorkspace key={user.name} user={user}>{children}</UnconfirmedWorkspace>;
  }
  return <CashierWorkspace user={user.name}>{children}</CashierWorkspace>;
};

// Complete the handoff before mounting the ordinary generation and cold-boot guards.
function SsoReturn() {
  const { user, checkAuth } = useRootStore();
  const [checked, setChecked] = useState(false);
  const completion = React.useRef<Promise<void> | null>(null);
  useEffect(() => {
    let active = true;
    Promise.resolve(checkAuth()).then(() => { if (active) setChecked(true); });
    return () => { active = false; };
  }, [checkAuth]);
  useEffect(() => {
    if (!checked) return;
    if (!completion.current) {
      // The callback may have booted without the Strict tablet cookie. Both
      // success and refusal must re-enter the guard on a same-site navigation.
      const target = new URL(window.location.href);
      target.searchParams.delete('sso_login');
      completion.current = finishFloorSso(user?.provisional ? undefined : user?.name)
        .catch(() => undefined)
        .then(() => window.location.replace('/pos' + target.search));
    }
  }, [checked, user]);
  return <Spinner message={t('common.loading')} />;
}

export default function PosAuthGuard({ children }: Props) {
  const [returning] = useState(() => new URLSearchParams(window.location.search).get('sso_login') === '1');
  if (getFloorPad().policy_error) return <LoginPolicyRetry />;
  return returning ? <SsoReturn /> : <AuthGuard>{children}</AuthGuard>;
}
