import React, { useEffect, useRef, useState } from 'react';
import { TriangleAlert, X } from 'lucide-react';
import { Badge, Button, Input, Select, SelectItem, Textarea } from '@ury/ui';
import {
  DEFAULT_EARLY_CLOSE_REASONS,
  extractLocalDate,
  extractLocalTime,
  formatLocalDateTime,
  type CloseWindow,
} from '../../lib/dayClose';
import { __ } from '../../i18n';

const MIN_RATIONALE_LEN = 15;
const MAX_RATIONALE_LEN = 500;
const MIN_DISTINCT_ALNUM = 3;

function countDistinctAlnum(text: string): number {
  const chars = new Set<string>();
  for (const ch of text.toLowerCase()) {
    if (/[\p{L}\p{N}]/u.test(ch)) chars.add(ch);
  }
  return chars.size;
}

export interface EarlyCloseOverrideSubmission {
  reasonCode: string;
  rationale: string;
  confirmBusinessDate: string;
}

export interface EarlyCloseOverrideDialogProps {
  businessDate: string;
  nextBusinessDate: string;
  branchDate?: string;
  branchNow: string;
  closeWindow: CloseWindow;
  busy?: boolean;
  error?: string | null;
  onCancel: () => void;
  onSubmit: (payload: EarlyCloseOverrideSubmission) => void;
}

export const EarlyCloseOverrideDialog: React.FC<EarlyCloseOverrideDialogProps> = ({
  businessDate,
  nextBusinessDate,
  branchDate,
  branchNow,
  closeWindow,
  busy = false,
  error,
  onCancel,
  onSubmit,
}) => {
  const cancelRef = useRef<HTMLButtonElement>(null);
  const submittingRef = useRef(false);
  const [reasonCode, setReasonCode] = useState('');
  const [rationale, setRationale] = useState('');
  const [confirmDate, setConfirmDate] = useState('');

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

  const reasons =
    closeWindow.early_close_reason_codes && closeWindow.early_close_reason_codes.length > 0
      ? closeWindow.early_close_reason_codes
      : DEFAULT_EARLY_CLOSE_REASONS;

  const totalEarlyMinutes = Math.max(1, Math.round((closeWindow.seconds_until_eligible || 0) / 60));
  const earlyHours = Math.floor(totalEarlyMinutes / 60);
  const earlyMinutes = totalEarlyMinutes % 60;
  const earlyDeltaText =
    earlyHours > 0
      ? __('{0}h {1}m before normal window', [earlyHours, earlyMinutes])
      : __('{0}m before normal window', [totalEarlyMinutes]);

  const refBranchDate = branchDate || extractLocalDate(branchNow);
  const rollsIntoFuture = Boolean(refBranchDate && nextBusinessDate > refBranchDate);

  const rationaleTrimmed = rationale.trim();
  const distinctAlnum = countDistinctAlnum(rationaleTrimmed);
  const rationaleValid =
    rationaleTrimmed.length >= MIN_RATIONALE_LEN &&
    rationaleTrimmed.length <= MAX_RATIONALE_LEN &&
    distinctAlnum >= MIN_DISTINCT_ALNUM;
  const confirmValid = confirmDate.trim() === businessDate;
  const canSubmit = Boolean(reasonCode) && rationaleValid && confirmValid && !busy;

  const eligibleTime = extractLocalTime(closeWindow.eligible_at_local) || closeWindow.earliest_manual_close_time;

  const handleSubmit = () => {
    if (!canSubmit || submittingRef.current) return;
    submittingRef.current = true;
    onSubmit({
      reasonCode,
      rationale: rationaleTrimmed,
      confirmBusinessDate: confirmDate.trim(),
    });
  };

  return (
    <div
      className="fixed inset-0 z-50 flex items-end justify-center sm:items-center"
      role="dialog"
      aria-modal="true"
      aria-labelledby="early-override-title"
      data-testid="early-close-override-dialog"
    >
      <div
        className="absolute inset-0 bg-black/40"
        onClick={() => !busy && onCancel()}
        aria-hidden="true"
      />
      <div className="relative max-h-[92vh] w-full max-w-2xl overflow-y-auto rounded-t-2xl border border-border bg-card text-foreground shadow-2xl sm:rounded-2xl">
        <header className="flex items-start justify-between gap-3 border-b border-rose-200 bg-rose-50 px-5 py-4">
          <div className="flex min-w-0 items-start gap-2.5">
            <TriangleAlert className="mt-0.5 h-5 w-5 shrink-0 text-rose-700" aria-hidden="true" />
            <h2 id="early-override-title" className="text-lg font-semibold text-rose-900">
              {__('Early Day Close Override — {0}', [businessDate])}
            </h2>
          </div>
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
          <div className="grid gap-3 rounded-lg border border-border bg-muted/40 p-3.5 sm:grid-cols-3">
            <div>
              <div className="text-xs text-muted-foreground">{__('Closing business date')}</div>
              <div className="mt-0.5 font-semibold tabular-nums">{businessDate}</div>
            </div>
            <div>
              <div className="text-xs text-muted-foreground">{__('Branch local clock')}</div>
              <div className="mt-0.5 font-medium tabular-nums">{formatLocalDateTime(branchNow)}</div>
              <div className="text-xs text-amber-800">{earlyDeltaText}</div>
            </div>
            <div>
              <div className="text-xs text-muted-foreground">{__('Next business date after close')}</div>
              <div className="mt-0.5 font-semibold tabular-nums">{nextBusinessDate}</div>
              {rollsIntoFuture && (
                <Badge variant="danger" className="mt-1">
                  {__('Future calendar date!')}
                </Badge>
              )}
            </div>
          </div>

          <div
            role="alert"
            className="flex items-start gap-2.5 rounded-lg border border-rose-200 bg-rose-50 px-3.5 py-2.5 text-rose-900"
          >
            <TriangleAlert className="mt-0.5 h-4 w-4 shrink-0" aria-hidden="true" />
            <p className="min-w-0 flex-1 leading-relaxed">
              {__(
                'Closing {0} early will finalize the business day before the normal window, roll the branch into {1}, and alert Finance and Admin leadership. This action cannot be undone.',
                [businessDate, nextBusinessDate],
              )}
            </p>
          </div>

          <div className="space-y-3">
            <div>
              <label htmlFor="early-close-reason-code" className="mb-1 block font-medium text-foreground">
                {__('Reason code')}
              </label>
              <Select
                id="early-close-reason-code"
                name="early_close_reason_code"
                value={reasonCode}
                disabled={busy}
                onValueChange={setReasonCode}
                required
              >
                <SelectItem value="">{__('Select a reason code…')}</SelectItem>
                {reasons.map((opt) => (
                  <SelectItem key={opt.code} value={opt.code}>
                    {__(opt.label)}
                  </SelectItem>
                ))}
              </Select>
            </div>

            <div>
              <div className="mb-1 flex items-center justify-between gap-2">
                <label htmlFor="early-close-rationale" className="font-medium text-foreground">
                  {__('Written rationale')}
                </label>
                <span className="text-xs tabular-nums text-muted-foreground">
                  {__('{0} / 15 min characters', [rationaleTrimmed.length])}
                </span>
              </div>
              <Textarea
                id="early-close-rationale"
                name="early_close_rationale"
                rows={3}
                maxLength={MAX_RATIONALE_LEN}
                value={rationale}
                disabled={busy}
                onChange={(e) => setRationale(e.target.value)}
                placeholder={__('Explain why this business date must close before {0}…', [eligibleTime])}
                required
              />
              {rationaleTrimmed.length >= MIN_RATIONALE_LEN && distinctAlnum < MIN_DISTINCT_ALNUM && (
                <p className="mt-1 text-xs text-destructive">
                  {__('Rationale must include at least 3 distinct letters or numbers.')}
                </p>
              )}
            </div>

            <div>
              <label htmlFor="early-close-confirm-date" className="mb-1 block font-medium text-foreground">
                {__('Confirm target business date')}
              </label>
              <span className="mb-1 block text-xs text-muted-foreground">
                {__('Type {0} (YYYY-MM-DD) to confirm', [businessDate])}
              </span>
              <Input
                id="early-close-confirm-date"
                type="text"
                name="confirm_business_date"
                autoComplete="off"
                value={confirmDate}
                disabled={busy}
                onChange={(e) => setConfirmDate(e.target.value)}
                placeholder={businessDate}
                className="tabular-nums"
                required
              />
            </div>
          </div>

          {error && (
            <p role="alert" className="rounded-lg border border-rose-200 bg-rose-50 px-3 py-2 text-rose-900">
              {error}
            </p>
          )}
        </div>

        <footer className="flex flex-wrap justify-end gap-2 border-t border-border px-5 py-3">
          <Button ref={cancelRef} type="button" variant="outline" disabled={busy} onClick={onCancel}>
            {__('Cancel')}
          </Button>
          <Button
            type="button"
            variant="destructive"
            disabled={!canSubmit}
            onClick={handleSubmit}
            className="bg-rose-600 text-white hover:bg-rose-700"
          >
            <TriangleAlert className="h-4 w-4" aria-hidden="true" />
            {__('Override & Close {0} Early', [businessDate])}
          </Button>
        </footer>
      </div>
    </div>
  );
};

export default EarlyCloseOverrideDialog;
