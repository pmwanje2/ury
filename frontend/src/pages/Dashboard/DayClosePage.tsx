import { isDayCloseDenied, isProfitabilityDenied, resolveProfitabilityTier } from '../../lib/reportAccess';
import React, { useEffect, useRef, useState } from 'react';
import { call, formatFixedAmount, parseFrappeError } from '@ury/core';
import {
  Page,
  Section,
  Panel,
  Spinner,
  Input,
  Button,
  DatePicker,
  KpiStrip,
  DataTable,
  StatusDot,
  showToast,
  numericCellClass,
  type DataTableColumn,
  type KpiItemProps,
} from '@ury/ui';
import { useReportRoles } from '../../context/ReportRoles';
import { useBranchContext } from '../../context/BranchContext';
import {
  departmentProfitabilityService,
  PlanVsActualResult,
  PlanVsActualRow,
} from '../../services/departmentProfitability';
import { uryDashboardService, DailyPnlSummary, PlanStatus, CloseDayChecklist } from '../../services/dashboard';
import {
  addCivilDays,
  isDateConflictRefusal,
  isLockBusyRefusal,
  parseDayCloseRefusal,
  type CloseDayContext,
  type DayCloseRefusal,
} from '../../lib/dayClose';
import RecentlyClosedStrip from '../../components/day-close/RecentlyClosedStrip';
import CloseWindowGateStrip from '../../components/day-close/CloseWindowGateStrip';
import ConfirmCloseDialog from '../../components/day-close/ConfirmCloseDialog';
import EarlyCloseOverrideDialog, {
  type EarlyCloseOverrideSubmission,
} from '../../components/day-close/EarlyCloseOverrideDialog';
import StaleDateConflictDialog from '../../components/day-close/StaleDateConflictDialog';
import { __ } from '../../i18n';

/**
 * Operational Branch Day-Close page.
 *
 * Driven by server-authoritative `get_close_day_context` (branch timezone clock,
 * business date, last closed day, 6-state close window, CAS & OB52 override
 * guardrails) alongside the daily P&L KPI strip, plan-vs-actual table, open
 * shifts list, and operational close-day checklist.
 */

type LoadState = 'loading' | 'empty' | 'populated' | 'error' | 'denied';

const formatCurrency = (value: number | undefined): string =>
  value === undefined ? '—' : formatFixedAmount(value);

const varianceTone = (variance: number): 'success' | 'warning' | 'danger' | 'neutral' => {
  if (variance === 0) return 'neutral';
  return variance > 0 ? 'warning' : 'danger';
};

const planVsActualColumns: DataTableColumn<PlanVsActualRow>[] = [
  { key: 'department', header: __('Department') },
  { key: 'item_or_component', header: __('Item') },
  {
    key: 'planned_qty',
    header: __('Planned Qty'),
    align: 'right',
    render: (row) => <span className={numericCellClass}>{row.planned_qty}</span>,
  },
  {
    key: 'actual_qty',
    header: __('Actual Qty'),
    align: 'right',
    render: (row) => <span className={numericCellClass}>{row.actual_qty}</span>,
  },
  {
    key: 'qty_variance',
    header: __('Variance'),
    align: 'right',
    render: (row) => (
      <span className="inline-flex items-center justify-end gap-2">
        <StatusDot tone={varianceTone(row.qty_variance)} />
        <span className={numericCellClass}>
          {row.qty_variance > 0 ? '+' : ''}
          {row.qty_variance}
        </span>
      </span>
    ),
  },
];

export const DayClosePage: React.FC = () => {
  const { activeBranch, selectedBranch } = useBranchContext();
  const roles = useReportRoles();

  const [company, setCompany] = useState<string>('');
  const [serviceDate, setServiceDate] = useState<string>('');
  const [manualDateSelected, setManualDateSelected] = useState<boolean>(false);

  const [closeContext, setCloseContext] = useState<CloseDayContext | null>(null);
  const [pnlSummary, setPnlSummary] = useState<DailyPnlSummary | null>(null);
  const [planStatus, setPlanStatus] = useState<PlanStatus | null>(null);
  const [planVsActual, setPlanVsActual] = useState<PlanVsActualResult | null>(null);
  const [checklist, setChecklist] = useState<CloseDayChecklist | null>(null);
  const [checklistError, setChecklistError] = useState<string>('');
  const [state, setState] = useState<LoadState>('loading');
  const [errorMessage, setErrorMessage] = useState<string>('');

  const [showConfirmDialog, setShowConfirmDialog] = useState<boolean>(false);
  const [showOverrideDialog, setShowOverrideDialog] = useState<boolean>(false);
  const [overrideError, setOverrideError] = useState<string | null>(null);
  const [staleConflict, setStaleConflict] = useState<{
    expectedBusinessDate: string;
    refusal: DayCloseRefusal;
  } | null>(null);
  const [lockBusyMessage, setLockBusyMessage] = useState<string | null>(null);
  const [closingBusy, setClosingBusy] = useState<boolean>(false);
  const submitGuardRef = useRef<boolean>(false);

  const isDenied = roles !== null && isDayCloseDenied(roles);
  const tier = resolveProfitabilityTier(roles ?? []);
  const canReadDailyPnl = tier === 'FULL' || tier === 'BRANCH_MANAGER';

  const branch = selectedBranch !== 'all' ? selectedBranch : activeBranch?.id || '';

  // Reset branch-scoped date selection and dialogs when switching branches.
  useEffect(() => {
    setManualDateSelected(false);
    setServiceDate('');
    setCloseContext(null);
    setShowConfirmDialog(false);
    setShowOverrideDialog(false);
    setOverrideError(null);
    setStaleConflict(null);
    setLockBusyMessage(null);
  }, [branch]);

  // Company is derived from the selected branch, never entered by hand.
  useEffect(() => {
    let cancelled = false;
    if (!branch) {
      setCompany('');
      return;
    }
    (async () => {
      try {
        const res = await call<{ message?: { company?: string }; company?: string }>(
          'frappe.client.get_value',
          {
            doctype: 'Branch',
            filters: branch,
            fieldname: 'company',
          },
        );
        const value = res?.message?.company ?? res?.company ?? '';
        if (!cancelled) setCompany(value || '');
      } catch {
        if (!cancelled) setCompany('');
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [branch]);

  const load = async (resetToAuthoritativeDate = false) => {
    if (!branch || !company) {
      setState('empty');
      return;
    }
    setState('loading');
    setErrorMessage('');
    setLockBusyMessage(null);

    let ctx: CloseDayContext | null = null;
    if (typeof uryDashboardService.getCloseDayContext === 'function') {
      try {
        ctx = await uryDashboardService.getCloseDayContext(branch);
        setCloseContext(ctx);
      } catch {
        setCloseContext(null);
      }
    }

    const useAuthoritative = resetToAuthoritativeDate || !manualDateSelected || !serviceDate;
    const effectiveDate = useAuthoritative
      ? ctx?.business_date || new Date().toISOString().slice(0, 10)
      : serviceDate;

    if (resetToAuthoritativeDate) {
      setManualDateSelected(false);
    }
    if (effectiveDate !== serviceDate) {
      setServiceDate(effectiveDate);
    }

    try {
      const [pnlResult, planStatusResult, planVsActualResult] = await Promise.all([
        canReadDailyPnl ? uryDashboardService.getDailyPnlSummary(branch, effectiveDate) : null,
        uryDashboardService.getPlanStatus(branch, effectiveDate),
        isProfitabilityDenied(tier)
          ? null
          : departmentProfitabilityService.getPlanVsActual({
              company,
              branch,
              service_date_or_period: effectiveDate,
            }),
      ]);
      setPnlSummary(pnlResult);
      setPlanStatus(planStatusResult);
      setPlanVsActual(planVsActualResult);
      const hasRows = (planVsActualResult?.rows?.length || 0) > 0;
      setState(hasRows || pnlResult?.exists ? 'populated' : 'empty');
    } catch (err) {
      const message = err instanceof Error ? err.message : __('Failed to load day-close data');
      setErrorMessage(message);
      setState('error');
    }

    try {
      setChecklistError('');
      const checklistResult = await uryDashboardService.getCloseDayChecklist(branch, effectiveDate);
      setChecklist(checklistResult);
      if (!ctx && checklistResult?.close_window && checklistResult.business_date) {
        setCloseContext({
          branch: checklistResult.branch || branch,
          company,
          branch_timezone: checklistResult.branch_timezone || 'UTC',
          branch_date: checklistResult.branch_date || checklistResult.business_date,
          branch_now: checklistResult.branch_now || checklistResult.business_date,
          branch_now_utc: checklistResult.branch_now_utc,
          business_date: checklistResult.business_date,
          managed_by_hotel_audit: checklistResult.managed_by_hotel_audit,
          linked_property: checklistResult.linked_property,
          hotel_audit_notice: checklistResult.hotel_audit_notice,
          last_closed_day: checklistResult.last_closed_day ?? null,
          stuck_date: checklistResult.stuck_date ?? null,
          effective_floor_notice: checklistResult.effective_floor_notice ?? null,
          close_window: checklistResult.close_window,
        });
      }
    } catch (err) {
      setChecklist(null);
      setChecklistError(err instanceof Error ? err.message : __('Failed to load close-day checklist'));
    }
  };

  useEffect(() => {
    if (roles === null) return;
    if (isDenied) {
      setState('denied');
      return;
    }
    load();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [roles, company, branch, manualDateSelected ? serviceDate : '']);

  const handleCloseError = (err: unknown, expectedBusinessDate: string, fromOverrideDialog: boolean) => {
    const refusal = parseDayCloseRefusal(err);
    if (isDateConflictRefusal(refusal) && refusal) {
      setShowConfirmDialog(false);
      setShowOverrideDialog(false);
      setOverrideError(null);
      setStaleConflict({ expectedBusinessDate, refusal });
      return;
    }
    if (isLockBusyRefusal(refusal) && refusal) {
      setShowConfirmDialog(false);
      setShowOverrideDialog(false);
      setOverrideError(null);
      setLockBusyMessage(
        refusal.message ||
          __('Another day-close operation is already in progress for this branch. Wait a moment and reload.'),
      );
      return;
    }
    const msg = refusal?.message || parseFrappeError(err, __('Failed to close branch business date'));
    if (fromOverrideDialog) {
      setOverrideError(msg);
    } else {
      setShowConfirmDialog(false);
      showToast.error(msg);
    }
  };

  const handleConfirmNormalClose = async () => {
    if (!branch || !closeContext || submitGuardRef.current) return;
    submitGuardRef.current = true;
    setClosingBusy(true);
    setLockBusyMessage(null);
    const expectedDate = closeContext.business_date;
    try {
      const result = await uryDashboardService.closeBranchDay({
        branch,
        expected_business_date: expectedDate,
      });
      setShowConfirmDialog(false);
      showToast.success(
        __('Closed {0}. Open business date is now {1}.', [
          result.business_date || expectedDate,
          result.next_business_date || addCivilDays(expectedDate, 1),
        ]),
      );
      await load(true);
    } catch (err) {
      handleCloseError(err, expectedDate, false);
    } finally {
      setClosingBusy(false);
      submitGuardRef.current = false;
    }
  };

  const handleSubmitEarlyOverride = async (payload: EarlyCloseOverrideSubmission) => {
    if (!branch || !closeContext || submitGuardRef.current) return;
    submitGuardRef.current = true;
    setClosingBusy(true);
    setOverrideError(null);
    setLockBusyMessage(null);
    const expectedDate = closeContext.business_date;
    try {
      const result = await uryDashboardService.closeBranchDay({
        branch,
        expected_business_date: expectedDate,
        early_close_override: 1,
        early_close_reason_code: payload.reasonCode,
        early_close_rationale: payload.rationale,
        confirm_business_date: payload.confirmBusinessDate,
      });
      setShowOverrideDialog(false);
      showToast.success(
        __('Early close override recorded for {0}. Open business date is now {1}.', [
          result.business_date || expectedDate,
          result.next_business_date || addCivilDays(expectedDate, 1),
        ]),
      );
      await load(true);
    } catch (err) {
      handleCloseError(err, expectedDate, true);
    } finally {
      setClosingBusy(false);
      submitGuardRef.current = false;
    }
  };

  const handleRecoverStuckDate = async () => {
    if (!branch || !closeContext || submitGuardRef.current) return;
    submitGuardRef.current = true;
    setClosingBusy(true);
    setLockBusyMessage(null);
    const expectedDate = closeContext.business_date;
    try {
      const result = await uryDashboardService.recoverStuckBranchBusinessDate(branch, expectedDate);
      showToast.success(
        __('Business date advanced from {0} to {1}.', [
          result.business_date || expectedDate,
          result.next_business_date || addCivilDays(expectedDate, 1),
        ]),
      );
      await load(true);
    } catch (err) {
      handleCloseError(err, expectedDate, false);
    } finally {
      setClosingBusy(false);
      submitGuardRef.current = false;
    }
  };

  if (roles === null || state === 'loading') {
    return (
      <Page>
        <div className="flex items-center justify-center p-12" data-testid="close-day-loading">
          <Spinner />
        </div>
      </Page>
    );
  }

  if (isDenied || state === 'denied') {
    return (
      <Page>
        <Panel pad data-testid="close-day-denied">
          <p className="text-sm text-muted-foreground">{__('You do not have access to day-close reporting.')}</p>
        </Panel>
      </Page>
    );
  }

  if (!branch) {
    return (
      <Page data-testid="day-close-page">
        <Section>
          <Panel pad data-testid="close-day-select-branch">
            <p className="text-sm text-muted-foreground">{__('Select a specific branch above to view its day-close status.')}</p>
          </Panel>
        </Section>
      </Page>
    );
  }

  const kpiItems: KpiItemProps[] = pnlSummary?.exists
    ? (pnlSummary.summary || []).map((field) => ({
        label: field.label,
        value: formatCurrency(field.amount),
        hint: `${field.percent.toFixed(1)}% of sales`,
      }))
    : canReadDailyPnl
      ? [
          {
            label: __('Daily P&L'),
            value: '—',
            hint: pnlSummary ? __('No P&L posted for this date yet') : undefined,
          },
        ]
      : [];

  kpiItems.push({
    label: __('Sales Plan Status'),
    value: planStatus?.status || 'Not started',
    hint: planStatus?.name || undefined,
  });

  const openTillsCount = checklist?.open_tills?.length ?? 0;
  const blockingItemsCount = (checklist?.items || []).filter((item) => item.blocking).length;
  const nextBusinessDate = closeContext ? addCivilDays(closeContext.business_date, 1) : '';

  return (
    <Page data-testid="day-close-page">
      {closeContext?.close_window.recently_closed && closeContext.last_closed_day && (
        <Section>
          <RecentlyClosedStrip
            lastClosed={closeContext.last_closed_day}
            currentBusinessDate={closeContext.business_date}
          />
        </Section>
      )}

      {closeContext && (
        <Section>
          <CloseWindowGateStrip
            context={closeContext}
            busy={closingBusy}
            lockBusyMessage={lockBusyMessage}
            onRequestClose={() => setShowConfirmDialog(true)}
            onRequestOverride={() => {
              setOverrideError(null);
              setShowOverrideDialog(true);
            }}
            onRecoverStuckDate={handleRecoverStuckDate}
            onRefresh={() => load(true)}
          />
        </Section>
      )}

      <div className="flex flex-wrap gap-3 items-end">
        <div>
          <label className="text-xs text-muted-foreground">{__('Company')}</label>
          <Input value={company} disabled placeholder={__('Derived from branch')} data-testid="close-day-company" />
        </div>
        <div>
          <label className="text-xs text-muted-foreground">{__('Service Date')}</label>
          <DatePicker
            id="close-day-service-date"
            aria-label={__('Service date')}
            value={serviceDate}
            onChange={(_id, next) => {
              setManualDateSelected(true);
              setServiceDate(next);
            }}
            className="w-[180px]"
          />
        </div>
        <Button onClick={() => load(false)} variant="chrome">{__('Refresh')}</Button>
      </div>

      {state === 'error' && (
        <Section>
          <Panel pad data-testid="close-day-error">
            <p className="text-sm text-destructive">{errorMessage}</p>
          </Panel>
        </Section>
      )}

      <Section>
        <KpiStrip items={kpiItems} data-testid="close-day-kpi-strip" />
      </Section>

      {!!checklist?.open_tills?.length && (
        <Section>
          <Panel pad>
            <h3 className="text-sm font-semibold">{__('Open shifts')}</h3>
            <ul className="divide-y">
              {checklist.open_tills.map((till) => (
                <li key={till.name} className="flex flex-wrap items-center gap-3 py-2 text-sm">
                  <strong>{till.pos_profile}</strong>
                  <span>{till.user_full_name || till.user}</span>
                  <time dateTime={till.period_start_date.replace(' ', 'T')}>
                    {new Date(till.period_start_date.replace(' ', 'T')).toLocaleString(undefined, {
                      dateStyle: 'medium',
                      timeStyle: 'short',
                    })}
                  </time>
                  <span>{__('Open checks')}: {till.open_checks_count}</span>
                  <a className="underline" href={till.close_url}>{__('Close shift')}</a>
                </li>
              ))}
            </ul>
          </Panel>
        </Section>
      )}

      {state === 'empty' && !isProfitabilityDenied(tier) && (
        <Section>
          <Panel pad data-testid="close-day-empty">
            <p className="text-sm text-muted-foreground">
              {__('No plan-vs-actual data for this company/branch/service date. Check that an approved Sales Plan exists for this scope.')}
            </p>
          </Panel>
        </Section>
      )}

      {state === 'populated' && planVsActual && (
        <Section data-testid="close-day-plan-vs-actual">
          <h3 className="mb-2 text-sm font-semibold">{__('Plan vs Actual')}</h3>
          {planVsActual.reason && (
            <p className="mb-2 text-xs text-warning" data-testid="close-day-plan-vs-actual-reason">
              {planVsActual.reason}
            </p>
          )}
          <DataTable columns={planVsActualColumns} rows={planVsActual.rows} emptyMessage={__('No plan-vs-actual rows for this scope.')} />
        </Section>
      )}

      <Section>
        <Panel pad data-testid="close-day-checklist">
          <h3 className="text-sm font-semibold mb-2">{__('Close Day Checklist')}</h3>
          {checklistError && (
            <p className="text-sm text-destructive" data-testid="close-day-checklist-error">
              {checklistError}
            </p>
          )}
          {!checklistError && !checklist && (
            <p className="text-sm text-muted-foreground">{__('Loading checklist…')}</p>
          )}
          {!checklistError && checklist && (
            <ul className="flex flex-col gap-2">
              {checklist.items.map((item) => (
                <li key={item.key} className="flex items-center justify-between gap-3 text-sm" data-testid={`close-day-checklist-item-${item.key}`}>
                  <span className="inline-flex items-center gap-2">
                    <StatusDot tone={(item.unavailable || item.blocking || (item.href && item.count > 0)) ? 'warning' : 'success'} />
                    {item.href ? <a href={item.href} className="underline">{item.label}</a> : item.label}
                    {!item.unavailable && item.total_void_value != null && (
                      <small>{formatCurrency(item.total_void_value)} · {item.manager_pin_count} {__('manager PIN approvals')}</small>
                    )}
                    {item.scope_note && (
                      <span className="text-xs text-muted-foreground">({item.scope_note})</span>
                    )}
                  </span>
                  <span className={numericCellClass}>
                    {item.unavailable ? __('Unavailable') : item.blocking ? __('{0} open', [item.count]) : item.href && item.count ? __('{0} to review', [item.count]) : __('Clear')}
                  </span>
                </li>
              ))}
            </ul>
          )}
        </Panel>
      </Section>

      <Section>
        <Panel pad data-testid="close-day-apply-to-plan-stub">
          <div className="flex items-center justify-between gap-3 flex-wrap">
            <div>
              <h3 className="text-sm font-semibold mb-1">{__('Apply to Next Plan')}</h3>
              <p className="text-sm text-muted-foreground">
                {__("Coming soon. Carrying today's variance into tomorrow's sales plan will let you apply today's results directly when planning tomorrow's service.")}
              </p>
            </div>
            <Button disabled title={__('Coming soon')} data-testid="close-day-apply-to-plan-button">
              {__('Apply to Next Plan')}
            </Button>
          </div>
        </Panel>
      </Section>

      {showConfirmDialog && closeContext && (
        <ConfirmCloseDialog
          branchName={branch}
          businessDate={closeContext.business_date}
          nextBusinessDate={nextBusinessDate}
          branchNow={closeContext.branch_now}
          openTillsCount={openTillsCount}
          blockingItemsCount={blockingItemsCount}
          busy={closingBusy}
          onCancel={() => setShowConfirmDialog(false)}
          onConfirm={handleConfirmNormalClose}
        />
      )}

      {showOverrideDialog && closeContext && (
        <EarlyCloseOverrideDialog
          key={closeContext.business_date}
          businessDate={closeContext.business_date}
          nextBusinessDate={nextBusinessDate}
          branchDate={closeContext.branch_date}
          branchNow={closeContext.branch_now}
          closeWindow={closeContext.close_window}
          busy={closingBusy}
          error={overrideError}
          onCancel={() => {
            setShowOverrideDialog(false);
            setOverrideError(null);
          }}
          onSubmit={handleSubmitEarlyOverride}
        />
      )}

      {staleConflict && (
        <StaleDateConflictDialog
          expectedBusinessDate={staleConflict.expectedBusinessDate}
          refusal={staleConflict.refusal}
          onReload={() => {
            setStaleConflict(null);
            load(true);
          }}
        />
      )}
    </Page>
  );
};

export default DayClosePage;
