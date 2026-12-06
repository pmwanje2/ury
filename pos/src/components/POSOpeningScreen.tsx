import { readOpeningFloat, clearOpeningFloat } from '../lib/next-opening-defaults';
import { useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { Store, RefreshCw, AlertTriangle, Lock, LogOut } from 'lucide-react';
import { Button, Badge, Select, SelectItem, Spinner, showToast } from '@ury/ui';
import { useTillLogout } from './TillLogout';
import { formatCurrency } from '@ury/core';
import { useRootStore } from '../store/root-store';
import {
  dailyCloseOpeningId,
  createPOSOpening,
  getPOSOpeningContext,
  getPOSOpeningKitchenRouting,
  type OpeningKitchenRouting,
  parseFrappeError,
  POSOpeningContext,
  POSOpeningEntryRef,
  POSOpeningPayment,
} from '../lib/pos-opening-api';
import { getActiveLanguage, t } from '../i18n';
import POSOpeningPaymentTable from './POSOpeningPaymentTable';
import TimeclockButton from './TimeclockButton';

type OpeningBlockingState =
  | 'permissionDenied'
  | 'dailyClosePending'
  | 'mainCashierNotOpen'
  | 'crossCompanyOpen'
  | 'genericError';

interface POSOpeningScreenProps {
  onCloseShift?: (opening: string) => void;
  activeProfile?: string;
  closeSequence?: React.RefObject<number>;
  onSelectOverdueProfile?: (profile: string) => void;
  onSuccess?: () => void;
  onError?: (state: OpeningBlockingState, message?: string, overdueOpening?: string) => void;
  /** Continue on another operator's joinable open till (no new opening is created). */
  onContinue?: (entry: POSOpeningEntryRef) => void;
}

const BLOCKING_ERROR_NONE = 'none';

type BlockingErrorKey =
  | typeof BLOCKING_ERROR_NONE
  | 'no_profiles'
  | 'no_payment_modes'
  | 'no_permission'
  | 'occupied_till'
  | 'daily_close_pending'
  | 'main_cashier_not_open'
  | 'main_cashier_not_configured';

/** Frappe datetimes are site-local; parse as local ISO, render in the active language. */
function formatOpeningTime(value: string): string {
  return new Date(value.replace(' ', 'T')).toLocaleString(getActiveLanguage());
}

const POSOpeningScreen = ({ onCloseShift, activeProfile, closeSequence, onSelectOverdueProfile, onSuccess, onError, onContinue }: POSOpeningScreenProps) => {
  const { user } = useRootStore();

  const [context, setContext] = useState<POSOpeningContext | null>(null);
  const [routing, setRouting] = useState<OpeningKitchenRouting | null>(null);
  const [isLoading, setIsLoading] = useState(true);
  const [isSubmitting, setIsSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [balances, setBalances] = useState<POSOpeningPayment[]>([]);
  const [zeroBalanceConfirmed, setZeroBalanceConfirmed] = useState(false);
  const { loggingOut, handleLogout } = useTillLogout();
  const occupied = context?.occupied_entry ?? null;

  const sessionStart = useMemo(() => {
    if (occupied?.period_start_date) {
      return new Date(occupied.period_start_date.replace(' ', 'T')).toLocaleString();
    }
    const timestamp = context?.session_start || new Date().toISOString();
    return new Date(timestamp).toLocaleString();
  }, [occupied?.period_start_date, context?.session_start]);

  const requestRef = useRef(0);
  useLayoutEffect(() => () => { ++requestRef.current; }, []);

  const loadContext = async (posProfile?: string) => {
    const request = ++requestRef.current;
    setIsSubmitting(false);
    setIsLoading(true);
    setRouting(null);
    setError(null);
    try {
      const sequence = closeSequence?.current;
      const data = await getPOSOpeningContext(posProfile);
      if (request !== requestRef.current) return;
      if (sequence !== closeSequence?.current && (data.daily_close_pending || data.occupied_entry)) {
        return void loadContext(posProfile);
      }
      const defaults = readOpeningFloat(data.selected_profile ?? '');
      setBalances(data.payment_modes.map(mode => ({
        mode_of_payment: mode.mode_of_payment,
        opening_amount: defaults.find(row => row.mode_of_payment === mode.mode_of_payment)?.opening_amount ?? mode.opening_amount ?? 0,
      })));
      setZeroBalanceConfirmed(false);
      setContext(data);
      if (data.selected_profile) {
        void getPOSOpeningKitchenRouting(data.selected_profile).then(summary => {
          if (request === requestRef.current) setRouting(summary);
        }).catch(() => {
          // Keep the advisory hidden if the independent request fails.
        });
      }
      if (data.daily_close_pending && data.selected_profile === activeProfile) {
        onError?.('dailyClosePending', undefined, dailyCloseOpeningId(data));
      }
    } catch (err) {
      if (request !== requestRef.current) return;
      const message = parseFrappeError(err);
      setError(message || t('pos_opening.error_loading'));

      const status = (err as { httpStatus?: number })?.httpStatus;
      if (status === 403 || /permission/i.test(message || '')) {
        onError?.('permissionDenied', message || undefined);
      }
    } finally {
      if (request === requestRef.current) setIsLoading(false);
    }
  };

  useEffect(() => {
    loadContext(activeProfile);
  }, []);

  const handleProfileChange = async (value: string) => {
    if (value === context?.selected_profile) return;
    await loadContext(value);
  };

  const totalOpeningBalance = useMemo(
    () => balances.reduce((sum, payment) => sum + (payment.opening_amount || 0), 0),
    [balances]
  );

  const blockingError: BlockingErrorKey = useMemo(() => {
    if (!context || isLoading) return BLOCKING_ERROR_NONE;

    if (context.daily_close_pending) {
      return 'daily_close_pending';
    }

    if (context.occupied_entry) {
      return 'occupied_till';
    }

    if (!context.permissions.create || !context.permissions.submit) {
      return 'no_permission';
    }

    if (context.allowed_profiles.length === 0) {
      return 'no_profiles';
    }

    if (context.payment_modes.length === 0) {
      return 'no_payment_modes';
    }

    if (context.multi_cashier.enabled) {
      if (!context.multi_cashier.main_cashier_configured) {
        return 'main_cashier_not_configured';
      }
      if (!context.multi_cashier.main_cashier_open) {
        return 'main_cashier_not_open';
      }
    }

    return BLOCKING_ERROR_NONE;
  }, [context, isLoading]);

  const canSubmit = !context?.business_date_closed &&
    !isLoading &&
    !isSubmitting &&
    blockingError === BLOCKING_ERROR_NONE &&
    context?.selected_profile != null;

  const canContinue =
    !isLoading &&
    !loggingOut &&
    blockingError === 'occupied_till' &&
    occupied?.joinable === true &&
    !!occupied.name &&
    !!context?.selected_profile &&
    !!onContinue;

  const handleContinue = () => {
    if (!canContinue || !occupied?.name || !context?.selected_profile) return;
    onContinue?.({
      name: occupied.name,
      company: context.company,
      pos_profile: context.selected_profile,
      period_start_date: occupied.period_start_date,
    });
  };

  const mapCreateError = (message: string): string => {
    const lower = message.toLowerCase();
    if (lower.includes('pos opening entry exists')) {
      return t('pos_opening.session_already_open');
    }
    if (lower.includes('cannot assign cashier') || lower.includes('already assigned')) {
      return t('pos_opening.user_already_assigned');
    }
    if (lower.includes('main cashier pos must be open')) {
      return t('pos_opening.main_cashier_not_open');
    }
    if (lower.includes('no payment modes') || lower.includes('no mode of payment')) {
      return t('pos_opening.no_payment_modes');
    }
    if (lower.includes('default account')) {
      return t('pos_opening.payment_mode_misconfigured');
    }
    return message;
  };

  const handleSubmit = async () => {
    if (!canSubmit || !context?.selected_profile) return;

    if (totalOpeningBalance <= 0 && !zeroBalanceConfirmed) {
      setZeroBalanceConfirmed(true);
      return;
    }

    const request = ++requestRef.current;
    setIsSubmitting(true);
    setError(null);

    try {
      await createPOSOpening({
        pos_profile: context.selected_profile,
        company: context.company,
        balance_details: balances,
      });

      if (request !== requestRef.current) return;
      clearOpeningFloat(context.selected_profile);
      showToast.success(t('pos_opening.session_opened_success'));
      onSuccess?.();
    } catch (err) {
      if (request !== requestRef.current) return;
      const serverMessage = parseFrappeError(err);
      const displayMessage = serverMessage ? mapCreateError(serverMessage) : t('pos_opening.error_opening');
      setError(displayMessage);

      const status = (err as { httpStatus?: number })?.httpStatus;
      if (status === 403 || /permission/i.test(serverMessage || '')) {
        onError?.('permissionDenied', serverMessage || undefined);
      } else if (/main cashier/i.test(serverMessage || '')) {
        onError?.('mainCashierNotOpen', serverMessage || undefined);
      }
    } finally {
      if (request === requestRef.current) setIsSubmitting(false);
    }
  };

  const renderBlockingMessage = () => {
    switch (blockingError) {
      case 'no_permission':
        return (
          <div className="flex items-start gap-3 p-4 bg-red-50 border border-red-200 rounded-lg">
            <Lock className="w-5 h-5 text-red-600 mt-0.5 shrink-0" />
            <p className="text-red-700 text-sm">{t('pos_opening.no_permission')}</p>
          </div>
        );
      case 'no_profiles':
        return (
          <div className="flex items-start gap-3 p-4 bg-red-50 border border-red-200 rounded-lg">
            <AlertTriangle className="w-5 h-5 text-red-600 mt-0.5 shrink-0" />
            <p className="text-red-700 text-sm">{t('pos_opening.no_profiles')}</p>
          </div>
        );
      case 'occupied_till':
        return (
          <div className="flex items-start gap-3 p-4 bg-orange-50 border border-orange-200 rounded-lg">
            <AlertTriangle className="w-5 h-5 text-orange-600 mt-0.5 shrink-0" />
            <p className="text-orange-700 text-sm">
              {t(occupied?.joinable ? 'pos_opening.joinable_till'
                : occupied?.name && onCloseShift ? 'pos_opening.occupied_till' : 'pos_opening.occupied_till_back_office', {
                profile: context?.selected_profile || '',
                holder: occupied?.user_full_name && !occupied.user_full_name.includes('@')
                  ? occupied.user_full_name
                  : t('pos_opening.another_cashier'),
                since: occupied?.period_start_date ? formatOpeningTime(occupied.period_start_date) : '',
              })}
            </p>
          </div>
        );
      case 'no_payment_modes':
        return (
          <div className="flex items-start gap-3 p-4 bg-red-50 border border-red-200 rounded-lg">
            <AlertTriangle className="w-5 h-5 text-red-600 mt-0.5 shrink-0" />
            <p className="text-red-700 text-sm">{t('pos_opening.no_payment_modes')}</p>
          </div>
        );
      case 'daily_close_pending':
        return (
          <div className="flex items-start gap-3 p-4 bg-orange-50 border border-orange-200 rounded-lg">
            <AlertTriangle className="w-5 h-5 text-orange-600 mt-0.5 shrink-0" />
            <p className="text-orange-700 text-sm">{t('pos_opening.previous_day_not_closed')}</p>
          </div>
        );
      case 'main_cashier_not_configured':
        return (
          <div className="flex items-start gap-3 p-4 bg-orange-50 border border-orange-200 rounded-lg">
            <AlertTriangle className="w-5 h-5 text-orange-600 mt-0.5 shrink-0" />
            <p className="text-orange-700 text-sm">{t('pos_opening.main_cashier_not_configured')}</p>
          </div>
        );
      case 'main_cashier_not_open':
        return (
          <div className="flex items-start gap-3 p-4 bg-orange-50 border border-orange-200 rounded-lg">
            <AlertTriangle className="w-5 h-5 text-orange-600 mt-0.5 shrink-0" />
            <p className="text-orange-700 text-sm">{t('pos_opening.main_cashier_not_open')}</p>
          </div>
        );
      default:
        return null;
    }
  };

  if (isLoading && !context) {
    return (
      <div className="fixed inset-0 bg-white flex items-center justify-center z-50">
        <Spinner message={t('pos_opening.loading')} />
      </div>
    );
  }

  const showProfileSelect = (context?.allowed_profiles.length ?? 0) > 1;

  return (
    <div className="fixed inset-0 bg-black/50 flex items-center justify-center z-50 p-4 overflow-y-auto">
      <div className="bg-white rounded-xl shadow-xl w-full max-w-2xl my-auto">
        {/* Header */}
        <div className="px-8 pt-8 pb-6 border-b border-gray-100">
          <div className="flex flex-wrap items-center justify-between gap-3 mb-3">
            <div className="flex items-center gap-3">
              <div className="p-2 bg-blue-50 rounded-lg">
                <Store className="w-6 h-6 text-blue-600" />
              </div>
              <div>
                <h1 className="text-2xl font-bold text-gray-900">
                  {t(occupied && !context?.daily_close_pending ? 'pos_opening.occupied_title' : 'pos_opening.title')}
                </h1>
                {user?.roles?.some(r => r === "URY Cashier" || r === "URY Manager") &&
                  <a href="/pos/orders/settled" className="text-blue-700 underline">{t('orders.settled_closed')}</a>}
                {!occupied && (
                  <p className="text-sm text-gray-500">
                    {t('pos_opening.subtitle')}
                  </p>
                )}
              </div>
            </div>
            {/* G36: Allow clocked-out operators to clock in right on the opening screen */}
            <TimeclockButton
              posProfile={context?.selected_profile}
              disabled={isSubmitting}
              onStatusChange={(nextStatus) => {
                if (nextStatus.is_clocked_in) {
                  setError(null);
                }
              }}
            />
          </div>
        </div>

        <div className="px-8 py-6 space-y-8">
          {(context?.business_date_preview || context?.expected_business_date) && <p>{t('floor.date_label')} <strong>{context.business_date_preview || context.expected_business_date}</strong></p>}
          {context?.business_date_closed ? <div role="alert" className="rounded bg-red-100 p-3 text-red-900">HSP-OUT-009 · {t('floor.closed')}</div> :
            context?.audit_overdue && <div role="status" className="rounded bg-amber-100 p-3 text-amber-900">{t('floor.audit_pending', {date: context.business_date_preview || context.expected_business_date || ''})}</div>}
          {context && routing?.status === 'ok' && routing.unrouted_count > 0 && (
            <div role="status" className="rounded bg-amber-100 p-3 text-amber-900">
              <strong>{routing.unrouted_count} {t('pos_opening.unrouted_items')}</strong>
              <ul className="list-inside list-disc">
                {routing.items.slice(0, 5).map((item, index) => (
                  <li key={index}>{item.item_name}{item.item_group && ` (${item.item_group})`}</li>
                ))}
              </ul>
              {routing.report ? (
                <a className="underline" href={`/app/query-report/Unrouted%20Menu%20Items?branch=${encodeURIComponent(context.branch)}`}>
                  {routing.report}
                </a>
              ) : <p>{t('pos_opening.routing_guidance')}</p>}
              <button type="button" className="mt-2 underline" onClick={() => setRouting(null)}>
                {t('common.dismiss')}
              </button>
            </div>
          )}
          {/* Session Details */}
          <section className="space-y-4">
            <h2 className="text-sm font-semibold text-gray-500 uppercase tracking-wider">
              {t('pos_opening.session_details')}
            </h2>

            <div className="flex flex-wrap gap-2">
              {context?.company && (
                <Badge variant="secondary" size="sm">
                  {t('pos_opening.company')}: {context.company}
                </Badge>
              )}
              {context?.branch && (
                <Badge variant="secondary" size="sm">
                  {t('pos_opening.branch')}: {context.branch}
                </Badge>
              )}
              {context?.restaurant && (
                <Badge variant="secondary" size="sm">
                  {t('pos_opening.restaurant')}: {context.restaurant}
                </Badge>
              )}
              {(context?.user || user?.full_name || user?.name) && (
                <Badge variant="secondary" size="sm">
                  {t('pos_opening.cashier')}: {context?.user_full_name || user?.full_name || user?.name}
                </Badge>
              )}
              <Badge variant="secondary" size="sm">
                {t('pos_opening.session_start')}: {sessionStart}
              </Badge>
            </div>

            {showProfileSelect ? (
              <div className="space-y-1.5">
                <label className="text-sm font-medium text-gray-700">
                  {t('pos_opening.pos_profile')}
                </label>
                <Select
                  value={context?.selected_profile || ''}
                  onValueChange={handleProfileChange}
                  disabled={isLoading || isSubmitting}
                  placeholder={t('pos_opening.select_profile')}
                >
                  {context?.allowed_profiles.map((profile) => (
                    <SelectItem key={profile.name} value={profile.name}>
                      {profile.label || profile.name}
                    </SelectItem>
                  ))}
                </Select>
              </div>
            ) : (
              context?.selected_profile && (
                <div className="flex items-center gap-2 text-sm">
                  <span className="text-gray-500">{t('pos_opening.pos_profile')}:</span>
                  <Badge variant="info" size="sm">
                    {context.selected_profile}
                  </Badge>
                </div>
              )
            )}
          </section>

          {/* Opening Balance */}
          {context && !occupied && context.payment_modes.length > 0 && (
            <section className="space-y-4">
              <div className="flex items-center justify-between">
                <h2 className="text-sm font-semibold text-gray-500 uppercase tracking-wider">
                  {t('pos_opening.opening_balance')}
                </h2>
                <span className="text-sm font-semibold text-gray-900">
                  {formatCurrency(totalOpeningBalance, context?.company_currency)}
                </span>
              </div>

              <POSOpeningPaymentTable
                payments={balances}
                currency={context?.company_currency}
                onChange={(next) => {
                  setBalances(next);
                  setZeroBalanceConfirmed(false);
                }}
                disabled={isSubmitting || blockingError !== BLOCKING_ERROR_NONE}
              />
            </section>
          )}

          {/* Status / Alerts */}
          {error && (
            <div className="p-4 bg-red-50 border border-red-200 rounded-lg">
              <p className="text-red-700 text-sm">{error}</p>
            </div>
          )}

          {zeroBalanceConfirmed && totalOpeningBalance <= 0 && (
            <div className="flex items-start gap-3 p-4 bg-orange-50 border border-orange-200 rounded-lg">
              <AlertTriangle className="w-5 h-5 text-orange-600 mt-0.5 shrink-0" />
              <p className="text-orange-700 text-sm">{t('pos_opening.zero_balance_warning', { amount: formatCurrency(0, context?.company_currency) })}</p>
            </div>
          )}

          {renderBlockingMessage()}
        </div>

        {/* Actions */}
        <div className="px-8 py-6 border-t border-gray-100 bg-gray-50 rounded-b-xl">
          <div className="flex flex-col sm:flex-row gap-3">
            {blockingError === 'occupied_till' && occupied?.name && onCloseShift && (
              <Button onClick={() => onCloseShift(occupied.name!)}>{t('pos_opening.close_shift')}</Button>
            )}
            {blockingError === 'daily_close_pending' && context?.selected_profile && onSelectOverdueProfile ? (
              <Button onClick={() => onSelectOverdueProfile(context.selected_profile!)}>
                {t('pos.opening.close_now')}
              </Button>
            ) : occupied ? (
              canContinue && (
                <Button onClick={handleContinue} className="w-full sm:w-auto sm:flex-1">
                  {t('pos_opening.continue')}
                </Button>
              )
            ) : (
            <Button
              onClick={handleSubmit}
              disabled={!canSubmit}
              className="w-full sm:w-auto sm:flex-1"
            >
              {isSubmitting ? (
                <span className="flex items-center justify-center gap-2">
                  <RefreshCw className="w-4 h-4 animate-spin" />
                  {t('pos_opening.opening')}
                </span>
              ) : zeroBalanceConfirmed && totalOpeningBalance <= 0 ? (
                t('pos_opening.confirm_zero_balance')
              ) : (
                t('pos_opening.open_session')
              )}
            </Button>
            )}

            <Button
              onClick={() => loadContext(context?.selected_profile || undefined)}
              disabled={isLoading || isSubmitting}
              variant="outline"
              className="w-full sm:w-auto"
            >
              <RefreshCw className="w-4 h-4 me-2" />
              {t('pos_opening.retry')}
            </Button>

            <Button
              onClick={() => {
                const isUryManager = Boolean(user?.roles?.includes('URY Manager'));
                if (isUryManager) {
                  window.location.href = '/ury/dashboard';
                } else {
                  window.location.href = '/pos/dashboard';
                }
              }}
              variant="outline"
              className="w-full sm:w-auto"
            >
              {t('pos_opening.back_to_dashboard')}
            </Button>

            <Button
              onClick={handleLogout}
              disabled={loggingOut || isSubmitting}
              variant="outline"
              className="w-full sm:w-auto"
            >
              <LogOut className="w-4 h-4 me-2" />
              {t('header.logout')}
            </Button>
          </div>
        </div>
      </div>
    </div>
  );
};

export default POSOpeningScreen;
