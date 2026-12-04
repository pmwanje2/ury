import { useEffect, useState } from 'react';
import { call } from '@ury/core';
import { label, type VoidLine } from '../pages/closed-check-data';
import { formatMoneyAmount } from '../lib/void-return-api';

const kinds: Record<string, string> = {
  'Item Void': 'VOID',
  'Cancelled Check': 'CANCELLED',
  'Post-Close Reversal': 'RETURN',
};
const colors: Record<string, string> = {
  VOID: 'bg-red-100',
  WASTE: 'bg-amber-100',
  CANCELLED: 'border border-red-400',
  RETURN: 'bg-rose-100',
  RECONSTRUCTED: 'border border-dashed border-slate-400',
};
const badge = (key: string) => (
  <span key={key} className={'rounded px-1 text-xs ' + colors[key]}>
    {label(key)}
  </span>
);
export function VoidLines({
  lines,
  currency,
  expanded = false,
  corrections = 0,
  invoiceLabel,
}: {
  lines: VoidLine[];
  currency?: string;
  expanded?: boolean;
  corrections?: number;
  invoiceLabel?: string;
}) {
  if (!lines.length && !corrections) return null;
  const amount = lines.reduce((acc, r) => acc + Number(r.voided_amount || 0), 0);
  const known = lines.every((r) => r.voided_amount != null);
  return (
    <details open={expanded} className="rounded border border-slate-200 p-2 text-sm">
      <summary className="cursor-pointer font-medium">
        {invoiceLabel && <>{invoiceLabel} · </>}{label('Voided items')} ({lines.length})
        {expanded && <> · {known ? '−' + formatMoneyAmount(amount, currency || '') : '—'}</>}
        {corrections > 0 && (
          <small className="ms-2">
            {corrections} {label('error corrects')}
          </small>
        )}
      </summary>
      <div className="overflow-auto">
        <table className="w-full text-start [&_td]:p-1">
          <thead>
            <tr>
              {['Item', 'Qty', 'Amount', 'Reason', 'Approval', 'Time', 'References'].map((h) => (
                <th key={h}>{label(h)}</th>
              ))}
            </tr>
          </thead>
          <tbody>
            {lines.map((r, i) => (
              <tr key={r.name || i}>
                <td>
                  <del className={r.parent_line_key ? 'ms-4 text-slate-500' : 'text-slate-600'}>
                    {r.item_name || r.item_code || '—'}
                  </del>
                  <div className="flex flex-wrap gap-1">
                    {badge(kinds[r.void_type] || 'VOID')}
                    {!!r.is_waste && badge('WASTE')}
                    {r.source === 'Legacy Reconstructed' && badge('RECONSTRUCTED')}
                    {!!r.after_served && label('Served')}
                  </div>
                </td>
                <td>
                  {r.qty_before ?? '—'} → {r.qty_after ?? '—'} (−{r.qty_voided ?? '—'})
                </td>
                <td>
                  <del>
                    {r.voided_amount == null
                      ? '—'
                      : formatMoneyAmount(r.voided_amount, r.currency || currency || '')}
                  </del>
                </td>
                <td>{[r.reason_code, r.reason_text, r.reason_note].filter(Boolean).join(' · ') || '—'}</td>
                <td>
                  {label('Requested by')} {r.requested_by || '—'} · {label('Approved by')}{' '}
                  {r.approved_by || '—'}
                  {r.approval_mode && r.approval_mode !== 'None' && <> ({label(r.approval_mode)})</>}
                </td>
                <td>{r.event_time || '—'}</td>
                <td>
                  {(
                    [
                      ['KOT', 'ury-kot', r.kot],
                      ['Auth Log', 'pos-authorisation-log', r.authorisation_log],
                      ['Waste SE', 'stock-entry', r.waste_stock_entry],
                    ] as const
                  ).map(
                    ([title, path, id]) =>
                      id && (
                        <a
                          key={path}
                          className="me-1 rounded bg-slate-100 px-1 underline"
                          href={'/app/' + path + '/' + encodeURIComponent(id)}
                        >
                          {label(title)} {id}
                        </a>
                      ),
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </details>
  );
}

export function OpenVoidLines({
  invoice,
  revision,
  currency,
  showInvoice,
}: {
  invoice: string;
  revision?: unknown;
  showInvoice?: boolean;
  currency?: string;
}) {
  const [lines, setLines] = useState<VoidLine[]>([]);
  useEffect(() => {
    let active = true;
    const load = async () =>
      call.get<{ message: VoidLine[] }>('ury.ury_pos.void_events.get_check_void_lines', { invoice });
    load()
      .then((reply) => {
        if (active) setLines(Array.isArray(reply.message) ? reply.message : []);
      })
      .catch(() => {
        if (active) setLines([]);
      });
    return () => {
      active = false;
    };
  }, [invoice, revision]);
  return (
    <VoidLines
      invoiceLabel={showInvoice ? invoice : undefined}
      currency={currency}
      lines={lines.filter((row) => row.invoice === invoice && row.void_type === 'Item Void')}
    />
  );
}
