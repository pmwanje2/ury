import { formatInvoiceTime } from '@ury/core';
import {VoidLines} from '../components/VoidLines';
import { Button } from '@ury/ui';
import { label, type Bill, type InquirySummary } from './closed-check-data';
import { formatMoneyAmount } from '../lib/void-return-api';
const returned = (b: Bill) => Number(b.is_return) === 1;
const comp = (b: Bill) => Number(b.custom_is_complimentary) === 1;
const tenders = (b: Bill) => b.payments.filter((p) => Number(p.amount) !== 0);
const total = (b: Bill) => Number(b.rounded_total || b.grand_total || 0);
const paid = (b: Bill) => Number(b.paid_amount ?? tenders(b).reduce((sum, p) => sum + Number(p.amount), 0));
const consolidated = (b: Bill) => Boolean(b.consolidated_invoice || b.status === 'Consolidated');

function status(b: Bill) {
  if (b.docstatus === 2) return 'Cancelled';
  if (returned(b)) return 'Return';
  if (comp(b)) return 'Complimentary';
  if (b.outstanding_amount > 0) return 'On Account / Unpaid';
  if (consolidated(b)) return 'Consolidated';
  return b.status || 'Paid';
}
const colors: Record<string, string> = {
  Cancelled: 'bg-red-100 text-red-900 ring-1 ring-red-300',
  Paid: 'bg-emerald-100 text-emerald-900',
  Consolidated: 'bg-indigo-100 text-indigo-900',
  'On Account / Unpaid': 'bg-amber-100 text-amber-900',
  Return: 'bg-rose-100 text-rose-900',
  Complimentary: 'bg-purple-100 text-purple-900',
};
const pill = 'inline-block rounded-full px-2 py-0.5 text-xs font-medium';
function Status({ bill }: { bill: Bill }) {
  const key = status(bill);
  return <span className={pill + ' ' + (colors[key] || 'bg-slate-100')}>{label(key)}</span>;
}
function Badges({ b, detail = false }: { b: Bill; detail?: boolean }) {
  const badges = [
    returned(b) &&
      (detail && b.return_against ? label('Return of') + ' ' + b.return_against : label('Return')),
    b.custom_reopened_from &&
      (detail ? label('Reopened from') + ' ' + b.custom_reopened_from : label('Reopened')),
    b.room_number && label('Room') + ' ' + b.room_number,
    comp(b) && label('Comp'),
    b.efris_irn && 'EFRIS',
    consolidated(b) && label('Consolidated'),
  ];
  return (
    <div className="flex flex-wrap gap-1">
      {badges.filter(Boolean).map((x) => (
        <span className={pill + ' bg-slate-100 text-slate-700'} key={String(x)}>
          {x}
        </span>
      ))}
    </div>
  );
}

export function Summary({ summary }: { summary: InquirySummary }) {
  const sums = (field: keyof InquirySummary['by_currency'][string]) =>
    Object.entries(summary.by_currency)
      .map(([currency, amounts]) => formatMoneyAmount(amounts[field], currency))
      .join(' / ') || '0';
  const returns = summary.returns_count;
  const voids = Object.entries(summary.void_summary?.by_currency || {});
  const stats = [
    ['Checks', String(summary.total_checks) + (returns ? ' · ' + returns + ' ' + label('Returns') : '')],
    ['Net Sales', sums('net_sales')],
    ['Collected / Paid', sums('paid_total')],
    ['On Account / Due', sums('unpaid_total')],
    ['VAT / Tax', sums('total_tax')],
    ['Voids', voids.map(([code,v])=>formatMoneyAmount(v.item_void_value || 0,code)).join(' / ') || '0'],
  ];
  return (
    <dl className="grid grid-cols-2 gap-2 sm:grid-cols-3 xl:grid-cols-6">
      {stats.map(([title, value]) => (
        <div
          key={title}
          className={
            'rounded-lg border p-3 ' +
            ((title === 'On Account / Due' && summary.unpaid_total > 0 || title === 'Voids' && voids.some(([,v])=>v.item_void_value > 0 || v.cancelled_check_count > 0))
              ? 'border-amber-300 bg-amber-50'
              : 'bg-white')
          }
        >
          <dt className="text-xs text-slate-600">{label(title)}</dt>
          <dd className="font-semibold tabular-nums">{value}</dd>
          {title === 'Voids' && <small>{voids.reduce((n,[,v])=>n+v.item_void_count,0)} {label('items')} · {summary.cancelled_count || 0} {label('cancelled')}</small>}
        </div>
      ))}
    </dl>
  );
}
const headers = (names: string[]) => (
  <thead className="border-b bg-slate-50 text-xs text-slate-600">
    <tr>
      {names.map((n) => (
        <th scope="col" key={n} className={n === 'Total' || n === 'Amount' ? 'text-end' : 'text-start'}>
          {label(n)}
        </th>
      ))}
    </tr>
  </thead>
);
const table = 'w-full text-start text-sm [&_td]:p-1.5 [&_th]:p-1.5 [&_tbody_tr]:border-b';
function tender(b: Bill) {
  const payments = tenders(b);
  if (comp(b) && !total(b)) return label('Comp');
  if (payments.length > 1) return label('Split') + ' (' + payments.length + ')';
  return payments[0]?.mode_of_payment || (b.outstanding_amount > 0 ? label('On Account') : '—');
}
export function CheckList({
  rows,
  selected,
  busy,
  pick,
}: {
  rows: Bill[];
  selected: Bill | null;
  busy: boolean;
  pick: (b: Bill) => void;
}) {
  if (!rows.length) return <p className="p-4">{label('No closed checks found')}</p>;
  return (
    <div className="overflow-x-auto">
      <table className={table}>
        {headers(['Check #', 'Date / Time', 'Table / Customer', 'Tender', 'Status', 'Total'])}
        <tbody>
          {rows.map((b) => (
            <tr
              key={b.name}
              className={selected?.name === b.name ? 'bg-blue-50' : 'hover:bg-slate-50'}
              onClick={() => {
                if (!busy) pick(b);
              }}
            >
              <td>
                <Button
                  variant="link"
                  type="button"
                  disabled={busy}
                  aria-pressed={selected?.name === b.name}
                  className="min-h-11 font-mono font-bold text-blue-800"
                >
                  {b.name}
                </Button>
                <Badges b={b} />
                {!!b.void_count && <small className="rounded bg-amber-100 px-2" title={formatMoneyAmount(b.void_value || 0,b.currency)}>{b.void_count} {label('voided')}</small>}
              </td>
              <td className="tabular-nums">
                {b.posting_date}
                <small className="block">{b.posting_time && formatInvoiceTime(b.posting_time)}</small>
              </td>
              <td>
                {b.restaurant_table && <span className={pill + ' bg-slate-100'}>{b.restaurant_table}</span>}{' '}
                {b.customer}
                <small className="block text-slate-500">
                  {[b.waiter, b.pos_profile].filter(Boolean).join(' · ')}
                </small>
              </td>
              <td>
                <span className={pill + ' bg-slate-100'}>{tender(b)}</span>
              </td>
              <td>
                <Status bill={b} />
              </td>
              <td className={'text-end tabular-nums ' + (returned(b) ? 'text-rose-700' : '')}>
                <span className={b.docstatus===2?'line-through':''}>{formatMoneyAmount(total(b), b.currency)}</span>
                {b.docstatus===2 && <small className="block">{label('Not settled')}</small>}
                {b.outstanding_amount > 0 && (
                  <small className="block text-amber-800">
                    {label('Due')} {formatMoneyAmount(b.outstanding_amount, b.currency)}
                  </small>
                )}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export function Receipt({ bill: b }: { bill: Bill }) {
  const money = (n?: number) => formatMoneyAmount(n || 0, b.currency);
  const meta = [
    ['Date / Time', [b.posting_date, b.posting_time && formatInvoiceTime(b.posting_time)].filter(Boolean).join(' ')],
    ['Business Date', b.custom_business_date !== b.posting_date && b.custom_business_date],
    ['Outlet', b.pos_profile],
    ['Table', b.restaurant_table],
    ['Order Type', b.order_type],
    ['Customer', b.customer],
    ['Waiter', b.waiter],
    ['Cashier', b.cashier],
    ['Consolidated invoice', b.consolidated_invoice],
    ['EFRIS IRN', b.efris_irn],
  ];
  return (
    <>
      <header className="sticky top-0 z-10 space-y-1 border-b bg-white py-2">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h2 className="font-mono text-lg font-bold">{b.name}</h2>
          <Status bill={b} />
        </div>
        <Badges b={b} detail />
      </header>
      {(b.docstatus===2 || b.is_return===1) && <p className="rounded bg-rose-50 p-2">
        {b.docstatus===2 ? label('Cancelled') : label('Return of')+' '+(b.return_against || '—')} · {label('Reason')} {b.cancel_reason || '—'} · {label('Approved by')} {b.custom_return_approver || '—'} · {b.modified || '—'}
      </p>}
      <dl className="grid grid-cols-2 gap-2">
        {meta.map(
          ([key, value]) =>
            value && (
              <div key={String(key)} className="min-w-0">
                <dt className="text-xs text-slate-500">{label(String(key))}</dt>
                <dd className="break-words text-sm">{value}</dd>
              </div>
            ),
        )}
      </dl>
      <table className={table + ' tabular-nums'}>
        {headers(['Item', 'Qty', 'Unit rate', 'Amount'])}
        <tbody>
          {b.items.map((r, i) => (
            <tr key={r.name || i}>
              <td>
                {r.item_name}{' '}
                {Number(r.discount_percentage) > 0 && (
                  <small className="block text-slate-600">
                    {label('Discount')} {r.discount_percentage}%
                  </small>
                )}
                {Number(r.custom_is_complimentary) === 1 && (
                  <span className={pill + ' bg-purple-100'}>{label('Comp')}</span>
                )}
              </td>
              <td>{r.qty}</td>
              <td>{money(r.rate)}</td>
              <td className="text-end">{money(r.amount)}</td>
            </tr>
          ))}
        </tbody>
      </table>
      <VoidLines lines={b.voided_items || []} currency={b.currency} corrections={b.error_correct_count} expanded />
      <dl className="space-y-1 rounded-md bg-slate-50 p-3 text-sm tabular-nums">
        {[
          [label('Net'), money(b.net_total)],
          [label('Discount'), Number(b.discount_amount) > 0 && money(b.discount_amount)],
          [label('Comp'), comp(b) && b.custom_comp_type],
          [label('Reason'), comp(b) && b.custom_comp_reason],
          [label('Approver'), comp(b) && b.custom_comp_approver],
          ...b.taxes.map((r) => [r.description, money(r.tax_amount)]),
          [label('Charged tip'), Number(b.custom_charged_tip) > 0 && money(b.custom_charged_tip)],
          [label('Total'), money(total(b))],
          [label('Voided (not charged)'), !!b.void_value && money(b.void_value)],
          [label('Paid'), money(paid(b))],
          [label('Change'), Number(b.change_amount) > 0 && money(b.change_amount)],
        ].map(
          ([key, v], i) =>
            v && (
              <div
                key={i}
                className={
                  'flex justify-between gap-2 ' + (key === label('Total') ? 'border-t pt-2 font-bold' : '')
                }
              >
                <dt>{key}</dt>
                <dd>{v}</dd>
              </div>
            ),
        )}
      </dl>
      {b.outstanding_amount > 0 && (
        <p className="rounded border border-amber-300 bg-amber-50 p-2 font-medium tabular-nums">
          {label('Balance due')}: {money(b.outstanding_amount)} · {b.customer}
        </p>
      )}
      <div className="overflow-x-auto">
        <table className={table + ' tabular-nums'}>
          <caption className="pb-1 text-start font-semibold">{label('Original tenders')}</caption>
          {headers(['Tender', 'FX / Rate', 'Amount', 'Reference'])}
          <tbody>
            {tenders(b).map((p, i) => (
              <tr key={i}>
                <td>{p.mode_of_payment}</td>
                <td>
                  {p.custom_tender_currency && p.custom_tender_currency !== b.currency
                    ? [
                        formatMoneyAmount(p.custom_tender_amount ?? 0, p.custom_tender_currency),
                        p.custom_exchange_rate,
                      ]
                        .filter(Boolean)
                        .join(' @ ')
                    : '—'}
                </td>
                <td className="text-end">{money(p.amount)}</td>
                <td>
                  {p.reference_no}
                  <small className="block">{p.reference_date}</small>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </>
  );
}
