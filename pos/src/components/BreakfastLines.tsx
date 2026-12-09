import { formatCurrency } from '@ury/core';
import { t } from '../i18n';

export interface BreakfastLine {
  item: string;
  item_name?: string;
  qty: number;
  amount: number;
  covered: number;
  reason: string;
}

function coverageBadge(line: BreakfastLine, currency: string) {
  const neutral = 'bg-gray-100 text-gray-700';
  const warning = 'bg-amber-100 text-amber-800';
  switch (line.reason) {
    case 'ELIGIBLE':
      if (line.covered > 0) {
        const label = line.covered < line.amount
          ? t('payment.bb_line_partial', { amount: formatCurrency(line.covered, currency) })
          : t('payment.bb_line_covered');
        return { label: `✓ ${label}`, color: 'bg-green-100 text-green-800' };
      }
      return { label: t('payment.bb_line_used'), color: neutral };
    case 'NO_BALANCE':
      return { label: t('payment.bb_line_used'), color: neutral };
    case 'GROUP_NOT_ELIGIBLE':
      return { label: t('payment.bb_line_group'), color: neutral };
    case 'ALCOHOL_EXCLUDED':
      return { label: t('payment.bb_line_alcohol'), color: warning };
    case 'OUTLET_NOT_ELIGIBLE':
      return { label: t('payment.bb_line_outlet'), color: warning };
    default:
      return { label: t('payment.bb_line_other'), color: neutral };
  }
}

export function BreakfastLines({ lines, currency, tipExcluded = 0 }: {
  lines: BreakfastLine[]; currency: string; tipExcluded?: number;
}) {
  return <>
    <ul className="divide-y divide-gray-200 text-sm">
      {lines.map((line, index) => {
        const badge = coverageBadge(line, currency);
        return <li key={`${line.item}-${index}`} className="flex flex-wrap items-center gap-x-2 gap-y-1 py-1">
          <bdi className="min-w-0 flex-1 break-words">{line.item_name || line.item}</bdi>
          <bdi className="tabular-nums">{formatCurrency(line.amount, currency)}</bdi>
          <span className={`rounded-full px-2 py-0.5 text-xs font-medium ${badge.color}`}>{badge.label}</span>
        </li>;
      })}
    </ul>
    {tipExcluded > 0 && <p className="text-xs text-gray-600">{t('payment.bb_line_tip')}</p>}
  </>;
}
