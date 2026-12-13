import React from 'react';
import { Info } from 'lucide-react';
import { extractLocalTime, type LastClosedDay } from '../../lib/dayClose';
import { __ } from '../../i18n';

export interface RecentlyClosedStripProps {
  lastClosed: LastClosedDay;
  currentBusinessDate: string;
}

export const RecentlyClosedStrip: React.FC<RecentlyClosedStripProps> = ({
  lastClosed,
  currentBusinessDate,
}) => {
  const closedTime = extractLocalTime(lastClosed.closed_at_local) || '—';
  const isScheduled = lastClosed.run_trigger === 'Scheduled';
  const actor = lastClosed.closed_by_name || lastClosed.closed_by || __('Staff');

  const copy = isScheduled
    ? __(
        "Business date {0} was closed automatically at {1}. Today's open business date is {2}.",
        [lastClosed.business_date, closedTime, currentBusinessDate],
      )
    : __(
        "Business date {0} was closed manually by {1} at {2}. Today's open business date is {3}.",
        [lastClosed.business_date, actor, closedTime, currentBusinessDate],
      );

  return (
    <div
      role="status"
      data-testid="recently-closed-strip"
      className="flex flex-wrap items-start gap-2.5 rounded-lg border border-sky-200 bg-sky-50 px-3.5 py-2.5 text-sm text-sky-900"
    >
      <Info className="mt-0.5 h-4 w-4 shrink-0" aria-hidden="true" />
      <p className="min-w-0 flex-1 leading-relaxed">{copy}</p>
    </div>
  );
};

export default RecentlyClosedStrip;
