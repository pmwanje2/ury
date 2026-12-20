import { tabletAccess } from '../lib/tablet-access';
import { refreshPosProfileReadiness } from '../lib/tablet-signin-api';
import UnpairDeviceButton from './UnpairDeviceButton';
import { useBusinessDateRefresh } from '../lib/business-date-refresh';
import { ShiftRecovery, tillCloseBlocked } from './ShiftRecovery';
import { floorSignOut, isFloorPadActive, isStaySignedIn } from '../lib/floor-session';
import { useTillLogout } from './TillLogout';
import { useState, useEffect, useRef } from 'react';
import { t, tUser } from '../i18n';
import { Link, useLocation } from 'react-router-dom';
import {
  Command,
  User,
  ChevronDown,
  Monitor,
  LogOut,
  RefreshCw,
  Lock,
  Wallet,
  KeyRound,
  Clock,
  Receipt,
  Calendar,
  FileText,
} from 'lucide-react';
import { Button, Input } from '@ury/ui';
import { useRootStore } from '../store/root-store';
import { usePOSStore } from '../store/pos-store';
import type { RootState } from '../store/root-store';
import { resolveBrand, isPrintStatusDisabled } from '@ury/core';
import { clearCashierStorage } from '../offline/cashier';
import { useOutbox } from '../offline/use-outbox';
import { showToast } from '@ury/ui';
import { PrinterStatusButton } from './PrinterWatch';
import PairTabletDialog from './PairTabletDialog';
import StaffPinsDialog from './StaffPinsDialog';
import TillCashDialog from './TillCashDialog';
import { useApprovalPin } from './ApprovalPinProvider';
import { isOpeningExpired, useShiftState } from '../lib/shift-state';
import FloorAlertsBell from './FloorAlertsBell';
import OutletSwitcher from './OutletSwitcher';
import TimeclockButton from './TimeclockButton';
import ShiftReportDialog from './ShiftReportDialog';

const Header = () => {
  const brand = resolveBrand({ name: 'Maximus POS', logo: '/assets/ury/Images/maximus-mark.svg' });
  const [showUserMenu, setShowUserMenu] = useState(false);
  const [showStatusPopover, setShowStatusPopover] = useState(false);
  const userMenuRef = useRef<HTMLDivElement>(null);
  const statusPopoverRef = useRef<HTMLDivElement>(null);
  const user = useRootStore((state: RootState) => state.user);
  const searchInputRef = useRef<HTMLInputElement>(null);
  const location = useLocation();
  const {
    searchQuery,
    setSearchQuery,
    setShowVoluntaryClosing,
    applyShiftSnapshot,
    posProfile,
    activeServingPeriod,
    activeTaxSummary,
  } = usePOSStore();
  const taxBadgeText =
    activeTaxSummary?.label ||
    activeTaxSummary?.taxes_and_charges ||
    activeTaxSummary?.tax_category ||
    null;
  const outbox = useOutbox(posProfile, user);
  const closeBlocked = tillCloseBlocked(outbox);
  const printStatusDisabled = isPrintStatusDisabled(posProfile);
  const { orderSearchQuery, setOrderSearchQuery } = useRootStore();
  const [orderSearchInput, setOrderSearchInput] = useState(orderSearchQuery);
  const [showStaffPins, setShowStaffPins] = useState(false);
  const [showPairTablet, setShowPairTablet] = useState(false);
  const [showTillCash, setShowTillCash] = useState(false);
  const { openDialog, canManagePins } = useApprovalPin();
  const [showShiftReport, setShowShiftReport] = useState(false);
  const { pad: floorPad, writer, isPinSession, canAdminister, disabledHint, readiness } =
    tabletAccess(posProfile, canManagePins);
  const floorPinEnabled = posProfile?.floor_pin_login === true;
  const pairingAvailable = canAdminister && floorPinEnabled;
  const staffPinsAvailable = pairingAvailable;
  const posProfileName = posProfile?.name;
  const cashMovementsEnabled = Number(posProfile?.enable_cash_movements) === 1;
  const {data} = useBusinessDateRefresh(posProfileName, posProfile?.branch, true, applyShiftSnapshot);
  const shift = data ?? posProfile;
  const opening = data?.business_date_state === 'unknown' ? posProfile : shift;
  const [, tickMinute] = useState(0);
  useEffect(() => {
    if (!opening?.shift_started_at) return;
    const timer = setInterval(() => tickMinute(n => n + 1), 60_000);
    return () => clearInterval(timer);
  }, [opening?.shift_started_at]);
  const shiftState = useShiftState(shift);
  const activeBusinessDate = data?.business_date_state === 'unknown'
    ? posProfile?.active_business_date : shift?.active_business_date;
  const shiftReportAvailable = Boolean(posProfile?.shift_report_available);

  // Determine placeholder and handlers based on route
  let searchPlaceholder = t('header.search_placeholder_default');
  let searchValue: string | undefined = undefined;
  let searchOnChange: ((e: React.ChangeEvent<HTMLInputElement>) => void) | undefined = undefined;
  if (location.pathname === '/orders') {
    searchPlaceholder = t('header.search_placeholder_orders');
    searchValue = orderSearchInput;
    searchOnChange = (e) => setOrderSearchInput(e.target.value);
  } else if (location.pathname === '/reservations') {
    searchPlaceholder = t('header.search_placeholder_reservations');
    searchValue = searchQuery;
    searchOnChange = (e) => setSearchQuery(e.target.value);
  } else if (location.pathname === '/register') {
    searchPlaceholder = t('header.search_placeholder_menu');
    searchValue = searchQuery;
    searchOnChange = (e) => setSearchQuery(e.target.value);
  }

  // Debounce order search
  useEffect(() => {
    if (location.pathname !== '/orders') return;
    const handler = setTimeout(() => {
      setOrderSearchQuery(orderSearchInput);
    }, 300);
    return () => clearTimeout(handler);
  }, [orderSearchInput, setOrderSearchQuery, location.pathname]);

  // Keep input in sync with store (if cleared elsewhere)
  useEffect(() => {
    if (location.pathname === '/orders') {
      setOrderSearchInput(orderSearchQuery);
    }
  }, [location.pathname, orderSearchQuery]);

  // Handle clicks outside of menus
  useEffect(() => {
    const handleClickOutside = (event: MouseEvent) => {
      if (userMenuRef.current && !userMenuRef.current.contains(event.target as Node)) {
        setShowUserMenu(false);
      }
      if (statusPopoverRef.current && !statusPopoverRef.current.contains(event.target as Node)) {
        setShowStatusPopover(false);
      }
    };

    document.addEventListener('mousedown', handleClickOutside);
    return () => {
      document.removeEventListener('mousedown', handleClickOutside);
    };
  }, []);

  useEffect(() => {
    const handleKeyDown = (e: KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'k') {
        e.preventDefault();
        searchInputRef.current?.focus();
      }
    };
    document.addEventListener('keydown', handleKeyDown);
    return () => document.removeEventListener('keydown', handleKeyDown);
  }, []);

  const handleUserMenuToggle = () => {
    setShowUserMenu(!showUserMenu);
  };

  const [switchingWaiter, setSwitchingWaiter] = useState(false);
  const { loggingOut, handleLogout } = useTillLogout();

  const handleClearCache = async () => {
    try {
      await clearCashierStorage();
      window.location.reload();
    } catch (error) {
      showToast.error(error instanceof Error ? error.message : t('errors.failed_logout'));
    }
  };

  const handleCloseShift = () => {
    setShowUserMenu(false);
    setShowVoluntaryClosing(true);
  };

  return (
    <>
    <header className="sticky top-0 z-40 bg-header text-header-foreground border-b border-header-border">
      {isOpeningExpired(opening, Date.now()) && (
        <Link to="/sessions" onClick={() => { if (!closeBlocked) setShowVoluntaryClosing(true); }}
          className="block bg-amber-300 px-4 py-2 text-center font-bold text-amber-950 underline">
          {t('header.shift_expired_close')}
        </Link>
      )}
      <div className="flex items-center justify-between gap-2 h-12 px-2 sm:px-4 md:px-6">
        {/* Logo */}
        <div className="flex shrink-0 items-center">
          <div className="flex items-center gap-3">
            <img
              src={brand.logo}
              alt={brand.name}
              className="h-8 w-auto"
            />
          </div>
        </div>

        {/* Search Bar */}
        {location.pathname !== '/dashboard' ? (
          <div className="min-w-0 px-2 sm:px-3 py-1 h-7 flex-1 flex items-center max-w-2xl mx-1 sm:mx-4 md:mx-8 bg-gray-50 hover:bg-gray-100 border border-input rounded-md text-sm">
            <Input
              ref={searchInputRef}
              placeholder={searchPlaceholder}
              className="h-fit min-w-0 p-0 w-full bg-transparent border-0 focus:outline-none focus-visible:ring-0 focus-visible:ring-offset-0"
              value={searchValue}
              onChange={searchOnChange}
            />
            <div className="hidden sm:flex items-center gap-2 shrink-0 text-gray-400">
              <Command className="w-4 h-4" />
              <span>K</span>
            </div>
          </div>
        ) : (
          <div className="flex-1" />
        )}

        {/* Right side actions */}
        <div className="flex min-w-0 shrink items-center gap-1 sm:gap-2.5">
          {/* G43: Session-scoped multi-outlet switcher (hidden when <=1 outlet) */}
          <OutletSwitcher disabled={outbox.offline || outbox.replaying} />

          {/* Compact inline daypart & tax indicators (1024px+ inline, <1024px 1-tap status control) */}
          {activeServingPeriod?.period_name && (
            <span
              data-testid="status-serving-period"
              className="hidden lg:inline-flex items-center gap-1 h-7 rounded-md bg-amber-100/90 px-2 text-xs font-medium text-amber-900 shrink-0"
            >
              <Clock className="h-3 w-3 shrink-0" aria-hidden />
              <span className="max-w-[10rem] xl:max-w-[14rem] truncate">
                {activeServingPeriod.period_name}
                {activeServingPeriod.start_time && activeServingPeriod.end_time
                  ? ` (${activeServingPeriod.start_time}–${activeServingPeriod.end_time})`
                  : ''}
              </span>
            </span>
          )}
          {taxBadgeText && (
            <span
              data-testid="status-tax-badge"
              title={taxBadgeText}
              className="hidden lg:inline-flex items-center gap-1 h-7 rounded-md bg-emerald-100/90 px-2 text-xs font-medium text-emerald-900 shrink-0"
            >
              <Receipt className="h-3 w-3 shrink-0" aria-hidden />
              <span className="max-w-[8rem] xl:max-w-[12rem] truncate">{taxBadgeText}</span>
            </span>
          )}
          {(activeServingPeriod?.period_name || taxBadgeText) && (
            <div className="relative lg:hidden" ref={statusPopoverRef}>
              <button
                type="button"
                data-testid="header-status-toggle"
                aria-expanded={showStatusPopover}
                aria-label={taxBadgeText || activeServingPeriod?.period_name || t('cart.tax')}
                onClick={() => setShowStatusPopover((prev) => !prev)}
                className="inline-flex h-7 items-center gap-1 rounded-md border border-emerald-200 bg-emerald-50 px-2 text-xs font-medium text-emerald-900 shrink-0"
              >
                <Receipt className="h-3.5 w-3.5 shrink-0" aria-hidden />
              </button>
              {showStatusPopover && (
                <div
                  data-testid="header-status-popover"
                  className="fixed inset-x-2 top-14 max-w-[calc(100vw-1rem)] sm:absolute sm:inset-x-auto sm:end-0 sm:top-auto sm:mt-1.5 sm:w-60 rounded-md border border-border bg-white p-2.5 text-xs shadow-lg z-50 space-y-1.5"
                >
                  {activeServingPeriod?.period_name && (
                    <div className="flex min-w-0 items-start gap-1.5 font-medium text-amber-900">
                      <Clock className="mt-0.5 h-3.5 w-3.5 shrink-0" aria-hidden />
                      <span className="min-w-0 [overflow-wrap:anywhere]">
                        {activeServingPeriod.period_name}
                        {activeServingPeriod.start_time && activeServingPeriod.end_time
                          ? ` (${activeServingPeriod.start_time}–${activeServingPeriod.end_time})`
                          : ''}
                      </span>
                    </div>
                  )}
                  {taxBadgeText && (
                    <div className="flex min-w-0 items-start gap-1.5 font-medium text-emerald-900">
                      <Receipt className="mt-0.5 h-3.5 w-3.5 shrink-0" aria-hidden />
                      <span className="min-w-0 [overflow-wrap:anywhere]">{taxBadgeText}</span>
                    </div>
                  )}
                </div>
              )}
            </div>
          )}

          {/* G44: Operational Business Date badge (hidden when siteops#8609 absent) */}
          {(shiftState === 'closed' || shiftState === 'expired') && <ShiftRecovery closeBlocked={closeBlocked} data={shift} expired={shiftState === 'expired'} close={() => setShowVoluntaryClosing(true)} />}
          {shiftState === 'unknown' && <span className="rounded bg-gray-100 px-2 text-gray-700">{t('floor.date_unknown')}</span>}
          {shiftState === 'audit_overdue' && <span className="rounded bg-amber-100 px-2 text-amber-900">{t('floor.audit_pending', {date: activeBusinessDate ?? shift?.expected_business_date ?? ''})}</span>}
          {shiftState === 'expiring' && <span className="rounded bg-amber-100 px-2 py-1 text-amber-900">{t('floor.expires', { time: shift?.shift_post_until?.slice(11, 16) ?? '' })}</span>}
          {shiftState === 'lagging' && <span className="rounded bg-amber-100 px-2 py-1 text-amber-900">{t('floor.day_close')}</span>}
          {(shiftState === 'current' || shiftState === 'unknown') && activeBusinessDate && (
            shiftReportAvailable ? (
              <button
                type="button"
                data-testid="business-date-badge"
                onClick={() => setShowShiftReport(true)}
                disabled={outbox.offline || outbox.replaying}
                title={t('header.business_date_badge', { date: activeBusinessDate })}
                aria-label={t('header.business_date_badge', { date: activeBusinessDate })}
                className="inline-flex items-center gap-1 h-7 px-2 rounded-md border border-blue-200 bg-blue-50 text-blue-800 hover:bg-blue-100 text-xs font-medium shrink-0"
              >
                <Calendar className="w-3.5 h-3.5 shrink-0" />
                <span className="hidden md:inline">{t('header.business_date_badge', { date: activeBusinessDate })}</span>
                <span className="md:hidden">{activeBusinessDate}</span>
              </button>
            ) : (
              <span
                data-testid="business-date-badge"
                title={t('header.business_date_badge', { date: activeBusinessDate })}
                className="inline-flex items-center gap-1 h-7 px-2 rounded-md border border-border bg-gray-50 text-gray-700 text-xs font-medium shrink-0"
              >
                <Calendar className="w-3.5 h-3.5 shrink-0" />
                <span className="hidden md:inline">{t('header.business_date_badge', { date: activeBusinessDate })}</span>
                <span className="md:hidden">{activeBusinessDate}</span>
              </span>
            )
          )}

          {/* G36: POS employee clock-in/out pill (hidden when HR attendance absent) */}
          {user && posProfile && isFloorPadActive() && !isStaySignedIn(user, posProfile) && (
            <Button type="button" variant="outline" disabled={outbox.offline || outbox.replaying || loggingOut || switchingWaiter}
              onClick={async () => {
                setSwitchingWaiter(true);
                try { await floorSignOut(); }
                finally { setSwitchingWaiter(false); }
              }}>
              {t('header.switch_waiter')}
            </Button>
          )}
          <TimeclockButton
            posProfile={posProfileName}
            disabled={outbox.offline || outbox.replaying}
          />
          {cashMovementsEnabled && (
            <Button
              type="button"
              variant="outline"
              size="sm"
              className="flex shrink-0 items-center gap-1 sm:gap-1.5 h-7 px-1.5 sm:px-3"
              disabled={outbox.offline || outbox.replaying}
              onClick={() => setShowTillCash(true)}
            >
              <Wallet className="w-4 h-4 shrink-0" />
              <span className="sr-only sm:not-sr-only text-xs sm:text-sm whitespace-nowrap">{t('header.till_cash')}</span>
            </Button>
          )}
          {user?.name && !outbox.offline && <FloorAlertsBell key={user.name} />}
          {/* Printer status (fail-closed when the watch app is absent) */}
          {!printStatusDisabled && <PrinterStatusButton />}
          {/* User menu */}
          <div className="relative min-w-0 shrink" ref={userMenuRef}>
            <Button
              onClick={handleUserMenuToggle}
              variant="ghost"
              className="flex min-w-0 max-w-full items-center gap-1 sm:gap-2 h-7 px-1 sm:px-3 text-header-user hover:text-header-title"
            >
              <div className="w-6 h-6 shrink-0 bg-primary-500 rounded-full flex items-center justify-center">
                <User className="w-3.5 h-3.5 text-white" />
              </div>
              <span className="sr-only sm:not-sr-only sm:max-w-[10rem] md:max-w-none truncate text-sm font-medium">{tUser(user?.full_name) || t('header.user_fallback')}</span>
              <ChevronDown className="w-4 h-4 shrink-0" />
            </Button>

            {/* User dropdown */}
            {showUserMenu && (
              <div className="absolute end-0 mt-2 w-56 bg-white rounded-lg shadow-lg border border-border z-50">
                <div className="p-4 border-b border-border">
                  <p className="text-sm font-medium text-gray-900">{tUser(user?.full_name) || t('header.user_fallback')}</p>
                  <p className="text-sm text-gray-500">{user?.name || ''}</p>
                </div>
                <div className="py-2">
                  {shiftReportAvailable && (
                    <Button
                      variant="ghost"
                      className="flex justify-start items-center w-full px-4 py-2 text-sm text-gray-700 hover:bg-gray-100 transition-colors"
                      disabled={outbox.offline || outbox.replaying}
                      onClick={() => { setShowUserMenu(false); setShowShiftReport(true); }}
                    >
                      <FileText className="w-4 h-4 me-3" />
                      {t('header.shift_report')}
                    </Button>
                  )}
                  <Button
                    variant="ghost"
                    className="flex justify-start items-center w-full px-4 py-2 text-sm text-gray-700 hover:bg-gray-100 transition-colors"
                    disabled={closeBlocked}
                    onClick={handleCloseShift}
                  >
                    <Lock className="w-4 h-4 me-3" />
                    {t('header.close_shift')}
                  </Button>
                  <Button
                    variant="ghost"
                    className="flex justify-start items-center w-full px-4 py-2 text-sm text-gray-700 hover:bg-gray-100 transition-colors"
                    onClick={() => window.location.href = '/ury/dashboard'}
                  >
                    <Monitor className="w-4 h-4 me-3" />
                    {t('header.switch_to_dashboard')}
                  </Button>
                  {user?.name && user.name !== 'Guest' && user.name !== 'Administrator' && (
                    <Button
                      variant="ghost"
                      className="flex justify-start items-center w-full px-4 py-2 text-sm text-gray-700 hover:bg-gray-100 transition-colors"
                      onClick={() => { setShowUserMenu(false); openDialog(); }}
                    >
                      <KeyRound className="w-4 h-4 me-3" />
                      {t('header.my_approval_pin')}
                    </Button>
                  )}
                  <Button
                    variant="ghost"
                    className="flex justify-start items-center w-full px-4 py-2 text-sm text-gray-700 hover:bg-gray-100 transition-colors"
                    onClick={handleClearCache}
                  >
                    <RefreshCw className="w-4 h-4 me-3" />
                    {t('header.clear_cache')}
                  </Button>
                  {canAdminister && floorPad.has_paired_cookie && user && <UnpairDeviceButton user={user.name} />}
                  {pairingAvailable && (
                    <Button
                      variant="ghost"
                      className="flex justify-start items-center w-full px-4 py-2 text-sm text-gray-700 hover:bg-gray-100 transition-colors"
                      onClick={() => { setShowUserMenu(false); setShowPairTablet(true); }}
                    >
                      <Monitor className="w-4 h-4 me-3" />
                      {t('header.pair_tablet')}
                    </Button>
                  )}
                  {writer && isPinSession && (
                    <p role="status" className="px-4 py-2 text-sm">{t('tablet_signin.full_account')}</p>
                  )}
                  {canAdminister && (
                    <div>
                      <Button
                        variant="ghost"
                        className="flex justify-start items-center w-full px-4 py-2 text-sm text-gray-700 hover:bg-gray-100 transition-colors"
                        disabled={!floorPinEnabled}
                        title={!floorPinEnabled ? t(disabledHint) : undefined}
                        onClick={() => {
                          if (!floorPinEnabled) return;
                          setShowUserMenu(false);
                          setShowStaffPins(true);
                        }}
                      >
                        <User className="w-4 h-4 me-3" />
                        {t('header.staff_pins')}
                      </Button>
                      {!floorPinEnabled && (
                        <p className="px-4 pb-1 text-xs text-muted-foreground">
                          {t(disabledHint)}
                        </p>
                      )}
                    </div>
                  )}
                  <Button
                    variant="ghost"
                    className="flex justify-start items-center w-full px-4 py-2 text-sm text-red-600 hover:bg-red-50 hover:text-red-700 transition-colors"
                    disabled={loggingOut}
                    onClick={handleLogout}
                  >
                    <LogOut className="w-4 h-4 me-3" />
                    {t('header.logout')}
                  </Button>
                </div>
              </div>
            )}
          </div>
        </div>
      </div>
    </header>
    {cashMovementsEnabled && posProfileName && (
      <TillCashDialog open={showTillCash} onOpenChange={setShowTillCash} />
    )}
    {shiftReportAvailable && posProfileName && (
      <ShiftReportDialog
        open={showShiftReport}
        onOpenChange={setShowShiftReport}
        posProfile={posProfileName}
        posOpeningEntry={posProfile?.active_opening_entry}
      />
    )}
    {canAdminister && posProfileName && (
      <>
        {showStaffPins && staffPinsAvailable && <StaffPinsDialog key={posProfileName} posProfile={posProfileName} open
          managerRoleEligible={readiness?.manager_role_eligible}
          onPinsChanged={() => void refreshPosProfileReadiness(posProfileName)}
          onOpenChange={setShowStaffPins} />}
        <PairTabletDialog key={`pair-${posProfileName}`} readiness={readiness}
          onEnrollOwnPin={() => { setShowPairTablet(false); setShowStaffPins(true); }}
          pairingAvailable={pairingAvailable} open={showPairTablet} onOpenChange={setShowPairTablet} posProfile={posProfileName} />
      </>
    )}
    </>
  );
};

export default Header; 