import React, { useRef } from 'react';
import { CalendarCheck, Clock, Info, RefreshCw, ShieldAlert, TriangleAlert } from 'lucide-react';
import { Badge, Button, Panel } from '@ury/ui';
import {
  extractLocalTime,
  formatLocalDateTime,
  type CloseDayContext,
  type CloseWindowState,
} from '../../lib/dayClose';
import { __ } from '../../i18n';

export interface CloseWindowGateStripProps {
  context: CloseDayContext;
  busy?: boolean;
  lockBusyMessage?: string | null;
  onRequestClose: () => void;
  onRequestOverride: () => void;
  onRecoverStuckDate: () => void;
  onRefresh: () => void;
}

function stateBadge(state: CloseWindowState, eligibleTime: string): {
  label: string;
  variant: 'success' | 'warning' | 'danger' | 'info';
} {
  switch (state) {
    case 'eligible':
      return { label: __('Ready'), variant: 'success' };
    case 'catching_up':
      return { label: __('Catching up'), variant: 'info' };
    case 'early_blocked':
    case 'early_override_eligible':
      return { label: __('Opens {0}', [eligibleTime || '22:00']), variant: 'warning' };
    case 'future_blocked':
      return { label: __('Future date'), variant: 'danger' };
    case 'stuck_date':
      return { label: __('Date stuck'), variant: 'danger' };
  }
}

export const CloseWindowGateStrip: React.FC<CloseWindowGateStripProps> = ({
  context,
  busy = false,
  lockBusyMessage,
  onRequestClose,
  onRequestOverride,
  onRecoverStuckDate,
  onRefresh,
}) => {
  const clickGuardRef = useRef(false);
  const cw = context.close_window;
  const state = cw.state;
  const bd = context.business_date;
  const eligibleTime = extractLocalTime(cw.eligible_at_local) || cw.earliest_manual_close_time;
  const cooldownTime = extractLocalTime(cw.cooldown_until_local);
  const badge = stateBadge(state, eligibleTime);
  const hotelManaged = Boolean(context.managed_by_hotel_audit);

  const primaryEnabled =
    !busy && !hotelManaged && (state === 'eligible' || state === 'catching_up');
  const showOverrideButton =
    !hotelManaged && state === 'early_override_eligible' && cw.early_close_override_allowed;
  const showRecoverButton = !hotelManaged && state === 'stuck_date';

  const guardInvoke = (fn: () => void) => {
    if (busy || clickGuardRef.current) return;
    clickGuardRef.current = true;
    try {
      fn();
    } finally {
      queueMicrotask(() => {
        clickGuardRef.current = false;
      });
    }
  };

  let stripTone: 'info' | 'warning' | 'danger' | null = null;
  let stripMessage: string | null = null;

  if (hotelManaged) {
    stripTone = 'info';
    stripMessage =
      context.hotel_audit_notice ||
      __('This branch shares its business date with the linked hotel property. Run the hotel End of Day audit to advance the business date.');
  } else if (state === 'catching_up') {
    stripTone = 'info';
    stripMessage = __(
      'Business date {0} is behind today ({1}). Close when operational checks are clear.',
      [bd, context.branch_date],
    );
  } else if (state === 'early_blocked') {
    stripTone = 'warning';
    stripMessage = cooldownTime
      ? __(
          'Too early to close {0} — normal close window opens at {1} (post-close cooldown active until {2}).',
          [bd, formatLocalDateTime(cw.eligible_at_local), cooldownTime],
        )
      : __(
          'Too early to close {0} — normal close window opens at {1}.',
          [bd, formatLocalDateTime(cw.eligible_at_local)],
        );
  } else if (state === 'early_override_eligible') {
    stripTone = 'warning';
    stripMessage = __(
      'Too early to close {0} — normal close window opens at {1}. Authorized Finance or Admin override is available for emergencies.',
      [bd, formatLocalDateTime(cw.eligible_at_local)],
    );
  } else if (state === 'future_blocked') {
    stripTone = 'danger';
    stripMessage = __(
      'Business date {0} is ahead of branch date {1}. It cannot be closed until that day begins.',
      [bd, context.branch_date],
    );
  } else if (state === 'stuck_date') {
    stripTone = 'danger';
    stripMessage = __(
      'Business date {0} already has a completed day close, but the branch date did not advance. Advance the business date to continue.',
      [bd],
    );
  }

  const stripClasses =
    stripTone === 'danger'
      ? 'border-rose-200 bg-rose-50 text-rose-900'
      : stripTone === 'warning'
        ? 'border-amber-200 bg-amber-50 text-amber-900'
        : 'border-sky-200 bg-sky-50 text-sky-900';

  return (
    <Panel pad data-testid="close-window-gate" className="space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="min-w-0 space-y-1">
          <div className="flex flex-wrap items-center gap-2">
            <h2 className="text-base font-semibold text-foreground">
              {__('Business Date {0}', [bd])}
            </h2>
            <Badge variant={badge.variant} data-testid="close-window-state-badge">
              {badge.label}
            </Badge>
          </div>
          <p className="text-xs text-muted-foreground">
            {__('Branch clock: {0} ({1})', [formatLocalDateTime(context.branch_now), context.branch_timezone])}
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          {showRecoverButton && (
            <Button
              type="button"
              variant="accent"
              disabled={busy}
              data-testid="recover-stuck-date-button"
              onClick={() => guardInvoke(onRecoverStuckDate)}
            >
              <RefreshCw className="h-4 w-4" aria-hidden="true" />
              {__('Advance Business Date')}
            </Button>
          )}
          {showOverrideButton && (
            <Button
              type="button"
              variant="outline"
              disabled={busy}
              data-testid="early-close-override-button"
              onClick={() => guardInvoke(onRequestOverride)}
            >
              <ShieldAlert className="h-4 w-4" aria-hidden="true" />
              {__('Early Close (Admin Override)…')}
            </Button>
          )}
          <Button
            type="button"
            variant="default"
            disabled={!primaryEnabled}
            aria-describedby={!primaryEnabled && stripMessage ? 'close-window-gate-message' : undefined}
            data-testid="close-branch-day-button"
            onClick={() => guardInvoke(onRequestClose)}
          >
            <CalendarCheck className="h-4 w-4" aria-hidden="true" />
            {__('Close {0}', [bd])}
          </Button>
        </div>
      </div>

      {stripMessage && (
        <div
          id="close-window-gate-message"
          role={stripTone === 'danger' ? 'alert' : 'status'}
          data-testid={hotelManaged ? 'hotel-managed-day-close-notice' : 'close-window-gate-strip'}
          className={`flex items-start gap-2.5 rounded-lg border px-3.5 py-2.5 text-sm ${stripClasses}`}
        >
          {stripTone === 'danger' ? (
            <TriangleAlert className="mt-0.5 h-4 w-4 shrink-0" aria-hidden="true" />
          ) : stripTone === 'warning' ? (
            <Clock className="mt-0.5 h-4 w-4 shrink-0" aria-hidden="true" />
          ) : (
            <Info className="mt-0.5 h-4 w-4 shrink-0" aria-hidden="true" />
          )}
          <p className="min-w-0 flex-1 leading-relaxed">{stripMessage}</p>
        </div>
      )}

      {lockBusyMessage && (
        <div
          role="alert"
          data-testid="close-day-lock-busy-banner"
          className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-amber-200 bg-amber-50 px-3.5 py-2.5 text-sm text-amber-900"
        >
          <div className="flex min-w-0 flex-1 items-start gap-2">
            <Clock className="mt-0.5 h-4 w-4 shrink-0" aria-hidden="true" />
            <p className="min-w-0 flex-1">{lockBusyMessage}</p>
          </div>
          <Button type="button" variant="outline" size="compact" onClick={onRefresh}>
            <RefreshCw className="h-3.5 w-3.5" aria-hidden="true" />
            {__('Reload')}
          </Button>
        </div>
      )}
    </Panel>
  );
};

export default CloseWindowGateStrip;
