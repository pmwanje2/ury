import { clearConfirmedOpening, POS_SHIFT_CLOSED, readConfirmedOpening, REVOKED_OPENING_PREFIX } from '../lib/confirmed-opening';
import TillLogout from './TillLogout';
import { useCallback, useLayoutEffect, useRef, useState } from 'react';
import { isLinkDown, getUserSessionStorageKey } from '@ury/core';
import { offlineCaptureEnabled } from '../pwa/runtime-caching';
import { useLocation } from 'react-router-dom';
import {
  checkPOSOpening,
  getPOSOpeningContext,
  parseFrappeError,
  validatePOSClose,
  POSOpeningEntryRef,
} from '../lib/pos-opening-api';
import { isFloorPadActive } from '../lib/floor-session';
import { getChecklist } from '../lib/checklist-api';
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

const POSOpeningProvider = ({ children }: POSOpeningProviderProps) => {
  const checkSeqRef = useRef(0);
  const [isLoading, setIsLoading] = useState(true);
  const [blockingState, setBlockingState] = useState<OpeningBlockingState | null>(null);
  const [blockingMessage, setBlockingMessage] = useState<string>('');
  const [existingEntry, setExistingEntry] = useState<POSOpeningEntryRef | null>(null);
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
    requiresOutletSelection,
    showVoluntaryClosing,
    setShowVoluntaryClosing,
    fetchPosProfile,
    fetchAvailableOutlets,
  } = usePOSStore();
  const { user } = useRootStore();
  const location = useLocation();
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
    setBlockingState(null);
    setBlockingMessage('');
    setShowClosingDialog(false);
  }, []);

  const handleScreenError = useCallback(
    (state: OpeningBlockingState, message?: string) => {
      if (!currentContext()) return;
      setBlockingState(state);
      setBlockingMessage(message || '');
    },
    [currentContext]
  );

  // resumeEntry: continue on another operator's joinable open till. It takes
  // the same company/profile, checklist and daily-close path as an own entry.
  const checkPOSStatus = useCallback(async (resumeEntry?: POSOpeningEntryRef) => {
    const posProfile = posProfileRef.current;
    const seq = ++checkSeqRef.current;
    const isCurrent = () => seq === checkSeqRef.current;
    if (!posProfile || !isGated) return;

    const key = getUserSessionStorageKey('ury_offline_opening', userName);
    const invalidate = () => { if (key) sessionStorage.removeItem(key); };
    setIsLoading(true);
    clearBlockingState();
    setExistingEntry(null);
    setNeedsOpeningChecklist(false);

    try {
      const response = resumeEntry
        ? { message: [resumeEntry] }
        : await checkPOSOpening(userName);
      if (!isCurrent()) return;
      let entries = normalizeOpenEntries(response.message);
      if (!resumeEntry && !entries?.length && isFloorPadActive()) {
        const context = await getPOSOpeningContext(posProfile.name).catch(error => {
          if (isLinkDown(error)) throw error;
          return null;
        });
        if (!isCurrent()) return;
        const occupied = context?.occupied_entry;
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
        if (posProfile.custom_daily_pos_close === 1) {
          const closeResponse = await validatePOSClose(posProfile.name);
          if (!isCurrent()) return;
          if (closeResponse.message === 'Failed') {
            setBlockingState('dailyClosePending');
            setIsLoading(false);
            return;
          }
        }
        setIsLoading(false);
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
      setExistingEntry(matchingEntry);

      const isSameContext =
        matchingEntry.company === posProfile.company &&
        matchingEntry.pos_profile === posProfile.name;

      if (!isSameContext) {
        invalidate();
        setBlockingState('crossCompanyOpen');
        setIsLoading(false);
        return;
      }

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

      if (posProfile.custom_daily_pos_close === 1) {
        const closeResponse = await validatePOSClose(posProfile.name);
        if (!isCurrent()) return;
        if (closeResponse.message === 'Failed') {
          invalidate();
          setBlockingState('dailyClosePending');
          setIsLoading(false);
          return;
        }
      }

      if (key && offlineCaptureEnabled(posProfile)) sessionStorage.setItem(key, JSON.stringify({
        ...matchingEntry, daily_pos_close: posProfile.custom_daily_pos_close === 1,
      }));
      setIsLoading(false);
    } catch (error) {
      if (!isCurrent()) return;
      const confirmed = isLinkDown(error) && offlineCaptureEnabled(posProfile) ? readConfirmedOpening(key) : null;
      if (confirmed && confirmed.pos_profile === posProfile.name && confirmed.company === posProfile.company &&
          (posProfile.custom_daily_pos_close !== 1 || confirmed.daily_pos_close === true)) {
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
    const revoke = (name?: string) => {
      const cleared = clearConfirmedOpening(userName, name);
      if (name && existingEntry?.name !== name && (existingEntry || !cleared)) return;
      ++checkSeqRef.current;
      setExistingEntry(null);
      setIsLoading(false);
    };
    const onShiftClosed = (event: Event) => {
      const { user, openingEntryName } = (event as CustomEvent).detail;
      if (openingEntryName || user === userName) revoke(openingEntryName);
    };
    const onStorage = (event: StorageEvent) => {
      if (event.newValue !== null && event.key?.startsWith(REVOKED_OPENING_PREFIX)) {
        revoke(event.key.slice(REVOKED_OPENING_PREFIX.length));
      }
    };
    window.addEventListener(POS_SHIFT_CLOSED, onShiftClosed);
    window.addEventListener('storage', onStorage);
    return () => {
      window.removeEventListener(POS_SHIFT_CLOSED, onShiftClosed);
      window.removeEventListener('storage', onStorage);
    };
  }, [userName, existingEntry]);

  useLayoutEffect(() => {
    setGeneration(++contextGenRef.current);
    void checkPOSStatus();
    return () => {
      ++contextGenRef.current;
      ++checkSeqRef.current;
    };
  }, [checkPOSStatus, posProfile?.name, posProfile?.company, posProfile?.custom_daily_pos_close, settled]);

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
        onOpenChange={(open) => {
          if (!open) setShowClosingDialog(false);
        }}
        onClosingSubmitted={handleClosingSuccess}
      />
    );
  }

  // Opening requirements (blocking state, checklist, or opening entry creation)
  // only block transactional routes (/register, /tables, /orders).
  // Cashiers can freely view non-gated routes like /dashboard.
  if (!isGated) {
    return (
      <>
        {children}
        {showVoluntaryClosing && (
          <POSClosingDialog
            open={showVoluntaryClosing}
            onOpenChange={(open) => {
              if (!open) setShowVoluntaryClosing(false);
            }}
            onClosingSubmitted={handleClosingSuccess}
          />
        )}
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
        onContinue={() => setBlockingState(null)}
        onCloseNow={
          blockingState === 'dailyClosePending'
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
          checkPOSStatus(existingEntry || undefined);
        }}
      />
    );
  }

  if (!existingEntry && !showVoluntaryClosing) {
    return (
      <POSOpeningScreen
        onSuccess={handleOpeningSuccess}
        onError={handleScreenError}
        onContinue={(entry) => {
          if (!currentContext()) return;
          checkPOSStatus(entry);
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
      {showVoluntaryClosing && (
        <POSClosingDialog
          open={showVoluntaryClosing}
          onOpenChange={(open) => {
            if (!open) setShowVoluntaryClosing(false);
          }}
          onClosingSubmitted={handleClosingSuccess}
        />
      )}
    </>
  );
};

export default POSOpeningProvider;
