import React, { useEffect, useRef } from 'react';
import { Info, RefreshCw } from 'lucide-react';
import { Button } from '@ury/ui';
import { formatLocalDateTime, type DayCloseRefusal } from '../../lib/dayClose';
import { __ } from '../../i18n';

export interface StaleDateConflictDialogProps {
  expectedBusinessDate: string;
  refusal: DayCloseRefusal;
  onReload: () => void;
}

export const StaleDateConflictDialog: React.FC<StaleDateConflictDialogProps> = ({
  expectedBusinessDate,
  refusal,
  onReload,
}) => {
  const reloadRef = useRef<HTMLButtonElement>(null);

  useEffect(() => {
    reloadRef.current?.focus();
  }, []);

  const currentDate = refusal.expected?.current_business_date || '';
  const lastClosed = refusal.last_closed_day;
  const trigger = lastClosed?.run_trigger || refusal.expected?.closed_trigger || null;
  const closedBy = lastClosed?.closed_by_name || lastClosed?.closed_by || __('Staff');
  const closedWhen = formatLocalDateTime(lastClosed?.closed_at_local || refusal.expected?.closed_at_local);
  const hasWhen = closedWhen !== '—';

  const body =
    hasWhen && currentDate
      ? trigger === 'Scheduled'
        ? __(
            '{0} was closed automatically at {1}. The current open business date is now {2}. No changes were made to {2}.',
            [expectedBusinessDate, closedWhen, currentDate],
          )
        : __(
            '{0} was closed manually by {1} at {2}. The current open business date is now {3}. No changes were made to {3}.',
            [expectedBusinessDate, closedBy, closedWhen, currentDate],
          )
      : currentDate
        ? __(
            'The current open business date is now {0}. No changes were made to {0}.',
            [currentDate],
          )
        : __('The branch business date has changed. Reload to view the latest status.');

  return (
    <div
      className="fixed inset-0 z-50 flex items-end justify-center sm:items-center"
      role="dialog"
      aria-modal="true"
      aria-labelledby="stale-conflict-title"
      data-testid="stale-date-conflict-dialog"
    >
      <div className="absolute inset-0 bg-black/40" aria-hidden="true" />
      <div className="relative w-full max-w-lg rounded-t-2xl border border-border bg-card text-foreground shadow-2xl sm:rounded-2xl">
        <header className="flex items-start gap-2.5 border-b border-amber-200 bg-amber-50 px-5 py-4">
          <Info className="mt-0.5 h-5 w-5 shrink-0 text-amber-800" aria-hidden="true" />
          <h2 id="stale-conflict-title" className="text-lg font-semibold text-amber-950">
            {__('Business date {0} is already closed', [expectedBusinessDate])}
          </h2>
        </header>

        <div className="px-5 py-4 text-sm text-muted-foreground">
          <p className="leading-relaxed">{body}</p>
        </div>

        <footer className="flex flex-wrap justify-end gap-2 border-t border-border px-5 py-3">
          <Button ref={reloadRef} type="button" variant="default" onClick={onReload}>
            <RefreshCw className="h-4 w-4" aria-hidden="true" />
            {currentDate ? __('Reload ({0})', [currentDate]) : __('Reload')}
          </Button>
        </footer>
      </div>
    </div>
  );
};

export default StaleDateConflictDialog;
