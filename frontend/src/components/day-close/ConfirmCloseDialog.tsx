import React, { useEffect, useRef } from 'react';
import { CalendarCheck, TriangleAlert, X } from 'lucide-react';
import { Button } from '@ury/ui';
import { formatLocalDateTime } from '../../lib/dayClose';
import { __ } from '../../i18n';

export interface ConfirmCloseDialogProps {
  branchName: string;
  businessDate: string;
  nextBusinessDate: string;
  branchNow: string;
  openTillsCount: number;
  blockingItemsCount: number;
  busy?: boolean;
  onCancel: () => void;
  onConfirm: () => void;
}

export const ConfirmCloseDialog: React.FC<ConfirmCloseDialogProps> = ({
  branchName,
  businessDate,
  nextBusinessDate,
  branchNow,
  openTillsCount,
  blockingItemsCount,
  busy = false,
  onCancel,
  onConfirm,
}) => {
  const cancelRef = useRef<HTMLButtonElement>(null);
  const submittingRef = useRef(false);

  useEffect(() => {
    cancelRef.current?.focus();
  }, []);

  useEffect(() => {
    if (!busy) {
      submittingRef.current = false;
    }
  }, [busy]);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape' && !busy) onCancel();
    };
    document.addEventListener('keydown', onKey);
    return () => document.removeEventListener('keydown', onKey);
  }, [busy, onCancel]);

  const handleConfirm = () => {
    if (busy || submittingRef.current) return;
    submittingRef.current = true;
    onConfirm();
  };

  return (
    <div
      className="fixed inset-0 z-50 flex items-end justify-center sm:items-center"
      role="dialog"
      aria-modal="true"
      aria-labelledby="confirm-branch-close-title"
      data-testid="confirm-close-dialog"
    >
      <div
        className="absolute inset-0 bg-black/40"
        onClick={() => !busy && onCancel()}
        aria-hidden="true"
      />
      <div className="relative w-full max-w-lg rounded-t-2xl bg-card text-foreground shadow-2xl sm:rounded-2xl border border-border">
        <header className="flex items-start justify-between gap-3 border-b border-border px-5 py-4">
          <h2 id="confirm-branch-close-title" className="text-lg font-semibold">
            {__('Confirm Branch Day Close — {0}', [businessDate])}
          </h2>
          <Button
            type="button"
            variant="ghost"
            size="xs"
            disabled={busy}
            onClick={onCancel}
            aria-label={__('Close')}
          >
            <X className="h-4 w-4" aria-hidden="true" />
          </Button>
        </header>

        <div className="space-y-4 px-5 py-4 text-sm">
          <dl className="grid grid-cols-2 gap-x-4 gap-y-3 rounded-lg border border-border bg-muted/40 p-3.5">
            <div>
              <dt className="text-xs text-muted-foreground">{__('Branch')}</dt>
              <dd className="mt-0.5 font-medium">{branchName}</dd>
            </div>
            <div>
              <dt className="text-xs text-muted-foreground">{__('Branch local time')}</dt>
              <dd className="mt-0.5 font-medium tabular-nums">{formatLocalDateTime(branchNow)}</dd>
            </div>
            <div>
              <dt className="text-xs text-muted-foreground">{__('Closing business date')}</dt>
              <dd className="mt-0.5 font-semibold tabular-nums">{businessDate}</dd>
            </div>
            <div>
              <dt className="text-xs text-muted-foreground">{__('Next business date')}</dt>
              <dd className="mt-0.5 font-semibold tabular-nums">{nextBusinessDate}</dd>
            </div>
            <div>
              <dt className="text-xs text-muted-foreground">{__('Open shifts')}</dt>
              <dd className="mt-0.5 font-medium tabular-nums">{openTillsCount}</dd>
            </div>
            <div>
              <dt className="text-xs text-muted-foreground">{__('Open checklist items')}</dt>
              <dd className="mt-0.5 font-medium tabular-nums">{blockingItemsCount}</dd>
            </div>
          </dl>

          <div className="flex items-start gap-2.5 rounded-lg border border-amber-200 bg-amber-50 px-3.5 py-2.5 text-amber-900">
            <TriangleAlert className="mt-0.5 h-4 w-4 shrink-0" aria-hidden="true" />
            <p className="min-w-0 flex-1 leading-relaxed">
              {__(
                'Closing records the branch day close for {0} and advances the business date to {1}. This action cannot be undone.',
                [businessDate, nextBusinessDate],
              )}
            </p>
          </div>
        </div>

        <footer className="flex flex-wrap justify-end gap-2 border-t border-border px-5 py-3">
          <Button ref={cancelRef} type="button" variant="outline" disabled={busy} onClick={onCancel}>
            {__('Cancel')}
          </Button>
          <Button type="button" variant="default" disabled={busy} onClick={handleConfirm}>
            <CalendarCheck className="h-4 w-4" aria-hidden="true" />
            {__('Confirm & Close {0}', [businessDate])}
          </Button>
        </footer>
      </div>
    </div>
  );
};

export default ConfirmCloseDialog;
