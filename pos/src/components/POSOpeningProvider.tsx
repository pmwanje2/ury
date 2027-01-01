import { storageClose, admissionOvertaken, reconcileOnlineOpening, openingRevocationSnapshot, clearConfirmedOpening, POS_SHIFT_CLOSED, isOpeningRevoked, writeConfirmedOpening, REVOCATIONS, readConfirmedOpening, readConfirmedProfileOpening, REVOKED_OPENING_PREFIX } from '../lib/confirmed-opening';
import TillLogout from './TillLogout';
import { useCallback, useLayoutEffect, useRef, useState } from 'react';
import { isLinkDown, getUserSessionStorageKey } from '@ury/core';
import { offlineCaptureEnabled } from '../pwa/runtime-caching';
import { useLocation, useNavigate } from 'react-router-dom';
import {
  checkPOSOpening,
  dailyCloseOpeningId,
  getPOSOpeningContext,
  parseFrappeError,
  validatePOSClose,
  POSOpeningEntryRef,
} from '../lib/pos-opening-api';
import { isFloorPadActive } from '../lib/floor-session';
import { getChecklist } from '../lib/checklist-api';
import { isOpeningExpired, useShiftState } from '../lib/shift-state';
import { usePOSStore } from '../store/pos-store';
import { useRootStore } from '../store/root-store';
import POSOpeningDialog from './POSOpeningDialog';
import POSOpeningScreen from './POSOpeningScreen';
import ChecklistGateDialog from './ChecklistGateDialog';
import POSClosingDialog from './POSClosingDialog';
import { OutletPickerDialog } from './OutletSwitcher';
import { t } from '../i18n';

export const GATED_ROUTES = ['/register', '/tables', '/orders'];

function isSettledRoute(path: string) {
  return /^(?:\/pos)?\/orders\/settled\/?$/.test(path);
}

export function isOpeningGatedRoute(pathname: string): boolean {
  if (isSettledRoute(pathname)) return false;
  return GATED_ROUTES.some(
    (route) =>
      pathname === route ||
      pathname.startsWith(`${route}/`) ||
      pathname === `/pos${route}` ||
      pathname.startsWith(`/pos${route}/`)
  );
}

interface POSOpeningProviderProps {
  children: React.ReactNode;
}

export type OpeningBlockingState =
  | 'permissionDenied'
  | 'dailyClosePending'
  | 'mainCashierNotOpen'
  | 'crossCompanyOpen'
  | 'genericError';


function normalizeOpenEntries(
  message: number | POSOpeningEntryRef[]
): POSOpeningEntryRef[] | null {
  if (message === 1) return null;
  if (!Array.isArray(message)) return null;
  return message.filter(
    (entry): entry is POSOpeningEntryRef =>
      !!entry && typeof entry === 'object' && 'name' in entry
  );
}

function getHttpStatus(error: unknown): number | undefined {
  if (!error || typeof error !== 'object') return undefined;
  const e = error as Record<string, unknown>;
  if (typeof e.httpStatus === 'number') return e.httpStatus;
  if (typeof e.status === 'number') return e.status;
  if (typeof e.statusCode === 'number') return e.statusCode;
  return undefined;
}

/** The closing screen a cashier chose to open, and may leave again to finish an open bill first. */
function VoluntaryClosing({
  canOpenBill,
  onLeave,
  onClosingSubmitted,
}: {
  canOpenBill: boolean;
  onLeave: () => void;
  onClosingSubmitted: () => void;
}) {
  const navigate = useNavigate();
  return (
    <POSClosingDialog
      open
      onOpenChange={(open) => { if (!open) onLeave(); }}
      onClosingSubmitted={onClosingSubmitted}
      onOpenCheck={canOpenBill ? (check) => {
        onLeave();
        navigate('/orders', { state: { openCheck: check } });
      } : undefined}
    />
  );
}

const POSOpeningProvider = ({ children }: POSOpeningProviderProps) => {
  // Include notifications that arrive before a pending server lookup identifies its opening.
  const pendingCloses = useRef<Set<string> | null>(null);
  const closeSequence = useRef(0);
  const overdueOpening = useRef<string>(undefined);
  const pendingOutletContinue = useRef<{ user: string | undefined; entry: POSOpeningEntryRef } | null>(null);
  const checkSeqRef = useRef(0);
  const [isLoading, setIsLoading] = useState(true);
  const [blockingState, setBlockingState] = useState<OpeningBlockingState | null>(null);
  const [blockingMessage, setBlockingMessage] = useState<string>('');
  const [existingEntry, setExistingEntry] = useState<POSOpeningEntryRef | null>(null);
  const [activeCutoff, setActiveCutoff] = useState<{ deadline: number; offline: boolean }>();
  const existingEntryRef = useRef(existingEntry);
  useLayoutEffect(() => { existingEntryRef.current = existingEntry; }, [existingEntry]);
  // Set once checkPOSOpening() confirms the POS is open but today's Opening
  // checklist log isn't status="Complete" yet. Takes priority over the
  // daily-close check below -- the cashier must clear the checklist before
  // we even look at whether a previous session needs closing.
  const [needsOpeningChecklist, setNeedsOpeningChecklist] = useState(false);
  // True once the cashier taps "Close Now" from the dailyClosePending
  // blocking dialog -- renders the real POSClosingDialog instead of just
  // telling them to contact a manager.
  const [showClosingDialog, setShowClosingDialog] = useState(false);

  const {
    posProfile,
    latestShift,
    requiresOutletSelection,
    switchOutlet,
    showVoluntaryClosing,
    setShowVoluntaryClosing,
    fetchPosProfile,
    fetchAvailableOutlets,
  } = usePOSStore();
  const shift = latestShift && latestShift.profile === posProfile ? latestShift.data : posProfile;
  const shiftState = useShiftState(shift);
  const shiftOverdue = shiftState === 'expired' || shiftState === 'closed' || isOpeningExpired(shift, Date.now());
  const { user } = useRootStore();
  const location = useLocation();
  const [pickedOpening, setPickedOpening] = useState<string>();
  const linkedOpening = new URLSearchParams(location.search).get('close_opening');
  const targetOpening = pickedOpening || linkedOpening;
  const settled = isSettledRoute(location.pathname);
  const isGated = isOpeningGatedRoute(location.pathname);

  const userName = user?.name;
  const posProfileRef = useRef(posProfile);
  useLayoutEffect(() => { posProfileRef.current = posProfile; }, [posProfile]);

  const contextGenRef = useRef(0);
  const [generation, setGeneration] = useState(0);
  const currentContext = useCallback(() => generation === contextGenRef.current, [generation]);

  const canAccessDesk = user?.name === 'Administrator';

  const clearBlockingState = useCallback(() => {
    overdueOpening.current = undefined;
    setBlockingState(null);
    setBlockingMessage('');
    setShowClosingDialog(false);
  }, []);

  const handleScreenError = useCallback(
    (state: OpeningBlockingState, message?: string, openingName?: string) => {
      if (!currentContext()) return;
      overdueOpening.current = openingName;
      setBlockingState(state);
      setBlockingMessage(message || '');
    },
    [currentContext]
  );

  // resumeEntry: continue on another operator's joinable open till. It takes
  // the same company/profile, checklist and daily-close path as an own entry.
  const checkPOSStatus = useCallback(async (resumeEntry?: POSOpeningEntryRef, verifyContinue = false) => {
    const posProfile = posProfileRef.current;
    const seq = ++checkSeqRef.current;
    const isCurrent = () => seq === checkSeqRef.current;
    if (!posProfile || !isGated) return;

    const closed = new Set<string>();
    pendingCloses.current = closed;
    const wasClosed = (name: string) => closed.has(name) || isOpeningRevoked(name);
    const key = getUserSessionStorageKey('ury_offline_opening', userName);
    let snapshot: ReturnType<typeof openingRevocationSnapshot> = null;
    const invalidate = () => { if (key) sessionStorage.removeItem(key); };
    setActiveCutoff(undefined);
    setIsLoading(true);
    clearBlockingState();
    setExistingEntry(null);
    setNeedsOpeningChecklist(false);

    const blockDailyClose = (openingId?: string) => {
      const name = openingId?.trim() || undefined;
      if (name ? closed.has(name) : closed.size > 0) {
        void checkPOSStatus();
        return;
      }
      overdueOpening.current = name;
      setBlockingState('dailyClosePending');
      setIsLoading(false);
    };
    let contextOpening: string | undefined;
    let dailyClosePending = false;
    try {
      if (verifyContinue && resumeEntry) {
        snapshot = openingRevocationSnapshot();
        const context = await getPOSOpeningContext(resumeEntry.pos_profile || posProfile.name);
        if (!isCurrent()) return;
        dailyClosePending = context.daily_close_pending === true;
        contextOpening = dailyCloseOpeningId(context);
        if (dailyClosePending) invalidate();
        const occupied = context.occupied_entry;
        if (occupied?.joinable !== true || occupied.name !== resumeEntry.name ||
            context.selected_profile !== resumeEntry.pos_profile || context.company !== resumeEntry.company ||
            context.multi_cashier?.enabled) resumeEntry = undefined;
      }
      let entries: POSOpeningEntryRef[] | null = resumeEntry ? [resumeEntry] : null;
      if (!resumeEntry && !dailyClosePending) {
        snapshot = openingRevocationSnapshot();
        const response = await checkPOSOpening(userName);
        if (!isCurrent()) return;
        entries = normalizeOpenEntries(response.message);
      }
      if (!dailyClosePending && !resumeEntry && !entries?.length && isFloorPadActive()) {
        snapshot = openingRevocationSnapshot();
        const context = await getPOSOpeningContext(posProfile.name).catch(error => {
          if (isLinkDown(error)) throw error;
          return null;
        });
        if (!isCurrent()) return;
        dailyClosePending ||= context?.daily_close_pending === true;
        if (dailyClosePending) invalidate();
        const occupied = context?.occupied_entry;
        contextOpening = dailyCloseOpeningId(context);
        if (
          context && occupied?.joinable === true && occupied.name &&
          context.selected_profile === posProfile.name &&
          context.company === posProfile.company && !context.multi_cashier?.enabled
        ) {
          entries = [{
            name: occupied.name,
            company: context.company,
            pos_profile: context.selected_profile,
            period_start_date: occupied.period_start_date,
          }];
        }
      }

      for (const entry of entries ?? []) {
        const current = () => isCurrent() && !closed.has(entry.name);
        const accepted = await reconcileOnlineOpening(entry.name, snapshot, current);
        if (!isCurrent()) return;
        if (!accepted || closed.has(entry.name)) {
          void checkPOSStatus();
          return;
        }
      }
      if (!entries?.length) {
        invalidate();
        // Gate on the Opening checklist BEFORE the opening screen: the
        // role-based Dependent Checklist validations (grillax port) block
        // POS Opening Entry creation server-side while pending goals have
        // no Quality Review, so the checklist must be collected here first
        // -- otherwise the cashier hits a hard server error with no UI path
        // to clear it.
        if (posProfile.name) {
          try {
            const { logStatus } = await getChecklist(posProfile.name, 'Opening');
            if (!isCurrent()) return;
            if (logStatus !== 'Complete') {
              setNeedsOpeningChecklist(true);
              setIsLoading(false);
              return;
            }
          } catch (error) {
            if (!isCurrent()) return;
            console.error('Failed to check opening checklist status:', error);
            // On error, block on the checklist for safety.
            setNeedsOpeningChecklist(true);
            setIsLoading(false);
            return;
          }
        }
        if (dailyClosePending) {
          blockDailyClose(contextOpening);
          return;
        }
        const closeResponse = await validatePOSClose(posProfile.name);
        if (!isCurrent()) return;
        if (closeResponse.message === 'Failed') {
          blockDailyClose(closeResponse.overdue_opening);
        } else {
          setIsLoading(false);
        }
        return;
      }

      // `branch` is intentionally NOT part of this comparison: the backing
      // API here (ERPNext's standard `check_opening_entry`) never returns a
      // `branch` field at all -- confirmed live, its response only ever
      // carries `name`/`company`/`pos_profile`/`period_start_date`. Requiring
      // it to match meant `entry.branch === posProfile.branch` was
      // `undefined === "<real branch>"`, always false, so this fired a false
      // "Open Session Elsewhere" block for every single cashier immediately
      // after every successful open. `company` + `pos_profile` alone is a
      // correct match in this app's data model (one POS Profile always
      // belongs to exactly one branch).
      const matchingEntry =
        entries.find(
          (entry) =>
            entry.pos_profile === posProfile.name &&
            entry.company === posProfile.company
        ) || entries[0];

      if (readConfirmedOpening(key)?.name !== matchingEntry.name) invalidate();

      const isSameContext =
        matchingEntry.company === posProfile.company &&
        matchingEntry.pos_profile === posProfile.name;

      if (!isSameContext) {
        invalidate();
        const selectedContext = matchingEntry.pos_profile !== posProfile.name
          ? await getPOSOpeningContext(posProfile.name) : null;
        if (!isCurrent()) return;
        if (selectedContext?.daily_close_pending) {
          blockDailyClose(dailyCloseOpeningId(selectedContext));
          return;
        } else if (!wasClosed(matchingEntry.name)) {
          setExistingEntry(matchingEntry);
          setBlockingState('crossCompanyOpen');
        }
        setIsLoading(false);
        return;
      }

      setExistingEntry(matchingEntry);

      // Gate on the Opening checklist before the daily-close check below --
      // the cashier must clear it before we look at whether a previous
      // session needs closing.
      if (posProfile.name) {
        try {
          const { logStatus } = await getChecklist(posProfile.name, 'Opening');
          if (!isCurrent()) return;
          if (logStatus !== 'Complete') {
            invalidate();
            setNeedsOpeningChecklist(true);
            setIsLoading(false);
            return;
          }
        } catch (error) {
          if (!isCurrent()) return;
          if (isLinkDown(error)) throw error;
          invalidate();
          console.error('Failed to check opening checklist status:', error);
          // On error, block on the checklist for safety.
          setNeedsOpeningChecklist(true);
          setIsLoading(false);
          return;
        }
      }

      if (dailyClosePending) {
        blockDailyClose(contextOpening);
        return;
      }
      const closeResponse = await validatePOSClose(posProfile.name);
      if (!isCurrent()) return;
      const businessDayEnd =
        typeof closeResponse.business_day_end_ms === 'number'
          ? closeResponse.business_day_end_ms
          : undefined;
      const nightAuditControlled = closeResponse.night_audit_controlled === true;
      if (closeResponse.message === 'Failed' || (businessDayEnd !== undefined && businessDayEnd <= Date.now())) {
        invalidate();
        blockDailyClose(closeResponse.message === 'Failed' ? closeResponse.overdue_opening : undefined);
        return;
      }

      if (key && offlineCaptureEnabled(posProfile)) {
        const valid = await writeConfirmedOpening(key, {
          ...matchingEntry,
          business_day_end_ms: businessDayEnd,
          daily_pos_close: businessDayEnd !== undefined || nightAuditControlled,
          night_audit_controlled: nightAuditControlled || undefined,
        }, () => isCurrent() && !closed.has(matchingEntry.name), snapshot).catch(() => { if (isCurrent()) invalidate(); });
        if (!isCurrent()) return;
        if (valid === false) {
          invalidate();
          void checkPOSStatus();
          return;
        }
      }
      if (admissionOvertaken(matchingEntry.name, snapshot)) {
        invalidate();
        void checkPOSStatus();
        return;
      }
      if (wasClosed(matchingEntry.name)) {
        invalidate();
        setExistingEntry(null);
        setIsLoading(false);
        return;
      }
      if (businessDayEnd !== undefined) setActiveCutoff({ deadline: businessDayEnd, offline: false });
      setIsLoading(false);
    } catch (error) {
      if (!isCurrent()) return;
      const confirmed = !verifyContinue && isLinkDown(error) && offlineCaptureEnabled(posProfile)
        ? readConfirmedProfileOpening(key, posProfile) : null;
      if (confirmed && !closed.has(confirmed.name)) {
        if (confirmed.daily_pos_close && typeof confirmed.business_day_end_ms === 'number') {
          setActiveCutoff({ deadline: confirmed.business_day_end_ms, offline: true });
        }
        setExistingEntry(confirmed);
        setIsLoading(false);
        return;
      }
      invalidate();
      console.error('Failed to check POS opening status:', error);

      const serverMessage = parseFrappeError(error);
      const status = getHttpStatus(error);
      const fallbackMessage =
        error instanceof Error ? error.message : t('errors.posOpening.load_failed');
      const message = serverMessage || fallbackMessage;

      if (status === 403 || /permission/i.test(message)) {
        setBlockingState('permissionDenied');
      } else if (/main cashier/i.test(message)) {
        setBlockingState('mainCashierNotOpen');
        setBlockingMessage(message);
      } else {
        setBlockingState('genericError');
        setBlockingMessage(message);
      }

      setIsLoading(false);
    } finally {
      if (pendingCloses.current === closed) pendingCloses.current = null;
    }
  }, [userName, isGated, clearBlockingState]);

  const refreshOutletShiftMeta = useCallback(() => {
    void fetchPosProfile?.();
    void fetchAvailableOutlets?.();
  }, [fetchPosProfile, fetchAvailableOutlets]);

  const handleOpeningSuccess = useCallback(() => {
    if (!currentContext()) return;
    clearBlockingState();
    checkPOSStatus();
    refreshOutletShiftMeta();
  }, [currentContext, clearBlockingState, checkPOSStatus, refreshOutletShiftMeta]);

  const handleClosingSuccess = useCallback(() => {
    if (!currentContext()) return;
    setShowVoluntaryClosing(false);
    clearBlockingState();
    checkPOSStatus();
    refreshOutletShiftMeta();
  }, [currentContext, setShowVoluntaryClosing, clearBlockingState, checkPOSStatus, refreshOutletShiftMeta]);

  useLayoutEffect(() => {
    const dailyClosePending = blockingState === 'dailyClosePending';
    const revoke = (name?: string, recheck = blockingState === 'crossCompanyOpen' || dailyClosePending) => {
      ++closeSequence.current;
      if (name) pendingCloses.current?.add(name);
      const cleared = clearConfirmedOpening(userName, name);
      const existingEntry = existingEntryRef.current;
      if (name && dailyClosePending && overdueOpening.current && name !== overdueOpening.current) return;
      if (name && !dailyClosePending && existingEntry?.name !== name && (existingEntry || !cleared)) return;
      ++checkSeqRef.current;
      setExistingEntry(null);
      if (recheck || pendingCloses.current) {
        void checkPOSStatus();
      } else {
        setIsLoading(false);
      }
    };
    const onShiftClosed = (event: Event) => {
      const { user, openingEntryName } = (event as CustomEvent).detail;
      if (openingEntryName || user === userName) revoke(openingEntryName);
    };
    let channel: BroadcastChannel | undefined;
    if (typeof BroadcastChannel === 'function') {
      try {
        channel = new BroadcastChannel(REVOCATIONS);
        channel.addEventListener('message', ({ data }) => {
          if (data?.type === 'revoked' && (data.openingEntryName || data.user === userName)) {
            revoke(data.openingEntryName);
          }
        });
      } catch {
        // Storage events remain available when channels are restricted.
      }
    }
    const onStorage = (event: StorageEvent) => {
      if ((event.key === REVOCATIONS || event.key === null) && event.newValue === null) {
        if (event.storageArea && event.storageArea !== localStorage) return;
        revoke(undefined, true);
        return;
      }
      if (event.key === REVOCATIONS && event.newValue) {
        const closedId = storageClose(event.oldValue, event.newValue);
        if (closedId) revoke(closedId);
        else if (closedId === undefined && (dailyClosePending || pendingCloses.current || existingEntryRef.current)) {
          revoke(undefined, true);
        }
        const active = existingEntryRef.current;
        const key = getUserSessionStorageKey('ury_offline_opening', userName);
        if (active && key && sessionStorage.getItem(key) && !readConfirmedOpening(key)) {
          revoke(active.name);
        }
      }
      if (event.newValue !== null && event.key?.startsWith(REVOKED_OPENING_PREFIX)) {
        revoke(event.key.slice(REVOKED_OPENING_PREFIX.length));
      }
    };
    window.addEventListener(POS_SHIFT_CLOSED, onShiftClosed);
    window.addEventListener('storage', onStorage);
    return () => {
      channel?.close();
      window.removeEventListener(POS_SHIFT_CLOSED, onShiftClosed);
      window.removeEventListener('storage', onStorage);
    };
  }, [userName, checkPOSStatus, blockingState]);

  useLayoutEffect(() => {
    if (!existingEntry || !activeCutoff || !isGated) return;
    const key = getUserSessionStorageKey('ury_offline_opening', userName);
    let timer: number | undefined;
    const revalidate = () => {
      window.clearTimeout(timer);
      if ((activeCutoff.offline && readConfirmedOpening(key)?.name !== existingEntry.name) || Date.now() >= activeCutoff.deadline) {
        clearConfirmedOpening(userName, existingEntry.name);
        setExistingEntry(null);
        if (!activeCutoff.offline) void checkPOSStatus();
        return;
      }
      timer = window.setTimeout(revalidate, Math.min(activeCutoff.deadline - Date.now(), 0x7fffffff));
    };
    revalidate();
    window.addEventListener('focus', revalidate);
    document.addEventListener('visibilitychange', revalidate);
    return () => {
      window.clearTimeout(timer);
      window.removeEventListener('focus', revalidate);
      document.removeEventListener('visibilitychange', revalidate);
    };
  }, [existingEntry, activeCutoff, userName, isGated, checkPOSStatus]);

  const captureEnabled = offlineCaptureEnabled(posProfile);
  useLayoutEffect(() => {
    setGeneration(++contextGenRef.current);
    const pending = pendingOutletContinue.current;
    pendingOutletContinue.current = null;
    const resume = pending && pending.user === userName && pending.entry.pos_profile === posProfile?.name
      ? pending.entry : undefined;
    void checkPOSStatus(resume, !!resume);
    return () => {
      ++contextGenRef.current;
      ++checkSeqRef.current;
    };
  }, [checkPOSStatus, userName, posProfile?.name, posProfile?.company, posProfile?.custom_daily_pos_close, captureEnabled, settled]);

  if (targetOpening && userName) {
    const dismiss = () => {
      if (linkedOpening) window.location.assign('/pos');
      else setPickedOpening(undefined);
    };
    return <POSClosingDialog key={targetOpening} open resolveTarget requiredOpeningId={targetOpening}
      onOpenChange={open => { if (!open) dismiss(); }}
      onClosingSubmitted={() => { dismiss(); handleClosingSuccess(); }} />;
  }

  if (settled) return <>{children}</>;

  if (requiresOutletSelection && !posProfile) {
    return (
      <OutletPickerDialog
        open={true}
        mandatory={true}
        onOpenChange={() => {}}
      />
    );
  }

  if (isGated && isLoading) {
    return (
      <div className="fixed inset-0 bg-white flex items-center justify-center z-50">
        <div className="text-center">
          <div className="animate-spin rounded-full h-12 w-12 border-b-2 border-blue-600 mx-auto mb-4"></div>
          <p className="text-gray-600">{t('common.checking_pos_status')}</p>
          <TillLogout />
        </div>
      </div>
    );
  }

  if (isGated && showClosingDialog && posProfile) {
    return (
      <POSClosingDialog
        open={showClosingDialog}
        mandatory
        requiredOpeningId={overdueOpening.current}
        onRequiredOpeningMissing={handleOpeningSuccess}
        onOpenChange={(open) => {
          if (!open) setShowClosingDialog(false);
        }}
        onClosingSubmitted={handleClosingSuccess}
      />
    );
  }

  const canOpenBill = !shiftOverdue && (!isGated || Boolean(existingEntry));
  const voluntaryClosing = showVoluntaryClosing && (
    <VoluntaryClosing canOpenBill={canOpenBill} onLeave={() => setShowVoluntaryClosing(false)} onClosingSubmitted={handleClosingSuccess} />
  );

  // Opening requirements (blocking state, checklist, or opening entry creation)
  // only block transactional routes (/register, /tables, /orders).
  // Cashiers can freely view non-gated routes like /dashboard.
  if (!isGated) {
    return (
      <>
        {children}
        {voluntaryClosing}
      </>
    );
  }

  if (blockingState) {
    return (
      <POSOpeningDialog
        state={blockingState}
        message={blockingMessage}
        existingEntry={existingEntry}
        canAccessDesk={canAccessDesk}
        onRetry={() => checkPOSStatus()}
        onContinue={() => {
          if (!currentContext() || blockingState !== 'crossCompanyOpen' || !existingEntry) return;
          // Admission runs again when the selected profile changes.
          void switchOutlet(existingEntry.pos_profile).catch(error =>
            handleScreenError('genericError', parseFrappeError(error) || t('outlets.switch_failed'))
          );
        }}
        onCloseNow={
          blockingState === 'dailyClosePending' && overdueOpening.current
            ? () => setShowClosingDialog(true)
            : undefined
        }
      />
    );
  }

  // Block on the Opening checklist until it's submitted as Complete.
  if (needsOpeningChecklist && posProfile?.name) {
    return (
      <ChecklistGateDialog
        posProfile={posProfile.name}
        checklistType="Opening"
        onComplete={() => {
          if (!currentContext()) return;
          setNeedsOpeningChecklist(false);
          checkPOSStatus(existingEntry || undefined, true);
        }}
      />
    );
  }

  if (!existingEntry && !showVoluntaryClosing) {
    return (
      <POSOpeningScreen
        onCloseShift={setPickedOpening}
        closeSequence={closeSequence}
        activeProfile={posProfile?.name}
        onSelectOverdueProfile={(profile) => {
          if (!currentContext()) return;
          void switchOutlet(profile).catch(error =>
            handleScreenError('genericError', parseFrappeError(error) || t('outlets.switch_failed'))
          );
        }}
        onSuccess={handleOpeningSuccess}
        onError={handleScreenError}
        onContinue={(entry) => {
          if (!currentContext()) return;
          if (entry.pos_profile && entry.pos_profile !== posProfile?.name) {
            pendingOutletContinue.current = { user: userName, entry };
            setIsLoading(true);
            void switchOutlet(entry.pos_profile).then(() => {
              // A completed switch normally triggers admission via the profile effect.
              if (currentContext() && usePOSStore.getState().posProfile?.name !== entry.pos_profile) {
                pendingOutletContinue.current = null;
                setIsLoading(false);
              }
            }).catch(error => {
              if (!currentContext()) return;
              pendingOutletContinue.current = null;
              setIsLoading(false);
              handleScreenError('genericError', parseFrappeError(error) || t('outlets.switch_failed'));
            });
            return;
          }
          checkPOSStatus(entry, true);
          refreshOutletShiftMeta();
        }}
      />
    );
  }

  return (
    <>
      {existingEntry && children}
      {/*
        Voluntary close (Header menu "Close Shift"), distinct from the
        dailyClosePending forced path above. Rendered as an overlay
        alongside children -- rather than replacing them, like the forced
        path does -- since the cashier is choosing to close their own
        current, non-stale session and should be able to back out without
        losing their place in the app.
      */}
      {voluntaryClosing}
    </>
  );
};

export default POSOpeningProvider;
