import { useEffect, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import { call, parseFrappeError } from '@ury/core';
import { Button } from '@ury/ui';
import { t, tData } from '../i18n';
import { isAuthRequiredError, overrideActionErrorMessage } from '../lib/override-api';
import { extractAuthChallenge, isReasonRequiredError } from '../lib/privileged-actions-api';
import ManagerApproval, { type ManagerApprovalResult } from '../components/ManagerApproval';
import TipAdjustDialog from '../components/TipAdjustDialog';
import { usePOSStore } from '../store/pos-store';
import { usePendingBillCopies } from '../lib/pending-bill-copy';
import { deliverReservedCopy, printOrder, type PrintBillCopyResult } from '../lib/print';
import { resolvePrintFormat } from '../lib/invoice-api';
import { formatMoneyAmount } from '../lib/void-return-api';
import ReturnCheckDialog from '../components/ReturnCheckDialog';
import ReopenAdjustCheckDialog from '../components/ReopenAdjustCheckDialog';

import { type Bill, CheckList, Receipt, Summary, label, matches, quickFilters } from './ClosedCheck';
const filters = {
  bill_no: 'Bill number',
  date_from: 'From date',
  date_to: 'To date',
  table: 'Table',
  pos_profile: 'Outlet',
  branch: 'Branch',
};
const PAGE = 20;
const method = 'ury.ury_pos.api.';

function localDate(days = 0) {
  const d = new Date();
  d.setDate(d.getDate() + days);
  return [d.getFullYear(), String(d.getMonth() + 1).padStart(2, '0'), String(d.getDate()).padStart(2, '0')].join('-');
}

export default function SettledBills() {
  const [rows, setRows] = useState<Bill[] | null>(null);
  const [bill, select] = useState<Bill | null>(null);
  const [filtersUsed, setFilters] = useState<Record<string, string>>({});
  const profile = usePOSStore(state => state.posProfile);
  const [businessDate] = useState(() => profile?.active_business_date || localDate());
  const [draft, setDraft] = useState<Record<string, string>>({date_from: businessDate, date_to: businessDate});
  const [quick, setQuick] = useState('All');
  const request = useRef(0);
  useEffect(() => {
    void search({date_from: businessDate, date_to: businessDate}, 0);
    return () => { request.current++; };
  }, [businessDate]);

  const [start, setStart] = useState(0);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState('');
  const copies = usePendingBillCopies();
  const displayedRetry = bill ? copies.pending(bill.name) : null;
  const [outcome, setOutcome] = useState('');
  const [showReturnDialog, setShowReturnDialog] = useState(false);
  const [showReopenDialog, setShowReopenDialog] = useState(false);
  const [pendingCopyApproval, setPendingCopyApproval] = useState<{
    bill: Bill;
    idempotencyKey: string;
    claim: Record<string, unknown>;
  } | null>(null);
  const [showTipDialog, setShowTipDialog] = useState(false);

  async function search(params: Record<string, string>, offset: number) {
    const id = ++request.current;
    setFilters(params);
    setStart(offset);
    setBusy(true);
    select(null);
    setRows(null);
    setMessage('');
    try {
      const response = await call.get<{ message: Bill[] }>(method + 'search_settled_bills', {
        ...params,
        start: offset,
        page_length: PAGE,
      });
      if (id === request.current) setRows(response.message);
    } catch (error) {
      if (id === request.current) setMessage(parseFrappeError(error));
    } finally {
      if (id === request.current) setBusy(false);
    }
  }

  async function print(approval?: ManagerApprovalResult, overrideKey?: string) {
    const targetBill = pendingCopyApproval?.bill ?? bill;
    if (!targetBill || busy) return;
    let key: string | undefined;
    setBusy(true);
    setMessage('');
    try {
      if (typeof navigator !== 'undefined' && navigator.onLine === false) {
        throw new Error(t('offline.refused', { action: 'closed receipt copy' }));
      }
      if (copies.verifySession) await copies.verifySession();
      key = copies.start(targetBill.name, displayedRetry, overrideKey);
      const { message: reservation } = await call.post<{ message: PrintBillCopyResult }>(method + 'print_bill_copy', {
        invoice: targetBill.name,
        idempotency_key: key,
        ...(approval?.token ? { approval_token: approval.token } : {}),
        ...(approval?.reason ? { reason: approval.reason } : {}),
        ...(approval?.note ? { reason_note: approval.note } : {}),
      });
      const result = await deliverReservedCopy(targetBill.name, key, usePOSStore.getState().posProfile || {}, reservation);
      if (result.status === 'COMPLETED' || result.status === 'CANCELED') copies.discard(targetBill.name, key);
      setOutcome(result.status);
      setMessage(
        [tData('Copy'), result.copy_number ? `#${result.copy_number}` : '', result.status, result.failure_reason]
          .filter(Boolean)
          .join(' · '),
      );
    } catch (error) {
      if (key && !approval?.token && (isAuthRequiredError(error) || isReasonRequiredError(error))) {
        const challenge = extractAuthChallenge(error);
        setPendingCopyApproval({
          bill: targetBill,
          idempotencyKey: key,
          claim: challenge?.claim ?? {
            action: 'print_bill_copy',
            invoice: targetBill.name,
            copy_number: 1,
          },
        });
        return;
      }
      setOutcome(key ? 'ERROR' : '');
      setMessage(overrideActionErrorMessage(error));
    } finally {
      setBusy(false);
    }
  }

  const canModifyClosed = Boolean(
    bill &&
      !bill.consolidated_invoice &&
      bill.status !== 'Consolidated' &&
      Number(bill.is_return || 0) !== 1,
  );

  return (
    <main className="flex-1 overflow-auto p-4 space-y-4">
      <Link className="text-blue-700 underline" to="/orders">
        {t('footer.orders')}
      </Link>
      <h1 className="text-xl font-semibold">{t('orders.settled_closed')}</h1>
      <form className="grid gap-3 rounded-lg border bg-white p-4 shadow-sm" onSubmit={e => {
        e.preventDefault();
        void search(Object.fromEntries(Object.entries(draft).map(([k,v]) => [k,v.trim()]).filter(([,v]) => v)), 0);
      }}>
        <div className="flex flex-wrap gap-2">
          {['Business Date', 'Today', 'Yesterday', 'Last 7 Days'].filter(p => p !== 'Business Date' || businessDate !== localDate()).map(p => {
            const from = p === 'Business Date' ? businessDate : localDate(p === 'Yesterday' ? -1 : p === 'Last 7 Days' ? -6 : 0);
            const to = p === 'Last 7 Days' ? localDate() : from;
            return <button type="button" className="min-h-11 rounded-full border px-3 text-sm aria-pressed:bg-slate-900 aria-pressed:text-white" key={p}
              disabled={busy} aria-pressed={draft.date_from === from && draft.date_to === to}
              onClick={() => { const params = {...draft, date_from: from, date_to: to}; setDraft(params); void search(params, 0); }}>{label(p)}</button>;
          })}
        </div>
        <div className="grid gap-3 sm:grid-cols-3 xl:grid-cols-6">
          {Object.entries(filters).map(([name, title]) => <label key={name} className="grid gap-1 text-sm font-medium">{label(title)}
            <input className="min-h-11 min-w-0 rounded-md border border-slate-300 px-3" name={name}
              type={name.startsWith('date_') ? 'date' : 'text'} value={draft[name] ?? ''}
              onChange={e => setDraft({...draft, [name]: e.target.value})}/></label>)}
        </div>
        <div className="flex gap-2"><Button className="min-h-11" type="submit" disabled={busy}>{label('Search')}</Button>
          <Button className="min-h-11" type="button" variant="outline" disabled={busy} onClick={() => {
            const params = {date_from: businessDate, date_to: businessDate};
            setDraft(params); setQuick('All'); void search(params, 0);
          }}>{label('Reset')}</Button></div>
      </form>
      {busy && <p role="status"><span className="me-2 inline-block h-4 w-4 animate-spin rounded-full border-2 border-t-transparent"/>{label('Working')}</p>}
      {message && <p role="status">{message}</p>}
      {rows && <>
        <Summary rows={rows}/>
        <div className="flex flex-wrap gap-2">{quickFilters.map(f => <button key={f} type="button"
          className="min-h-11 rounded-full border bg-white px-3 text-sm aria-pressed:bg-slate-900 aria-pressed:text-white"
          disabled={busy} aria-pressed={f === quick} onClick={() => {setQuick(f); if (bill && !matches(bill,f)) select(null);}}>{label(f)}</button>)}</div>
        <div className="grid items-start gap-4 lg:grid-cols-[minmax(0,3fr)_minmax(0,2fr)]">
        <section className="min-w-0 rounded-lg border bg-white" aria-label={label('Search results')}>
          <CheckList rows={rows.filter(row => matches(row, quick))} selected={bill} busy={busy} pick={row => {
            select(row); setMessage(''); setOutcome(copies.pending(row.name) ? 'SUBMITTED' : '');
          }}/>
          <footer className="flex flex-wrap items-center justify-between gap-2 border-t p-2 text-sm tabular-nums">
            <Button className="min-h-11" variant="outline" disabled={busy || start === 0} onClick={() => search(filtersUsed,start-PAGE)}>{label('Previous')}</Button>
            {rows.length ? `${start+1}–${start+rows.length}` : '0'}
            <Button className="min-h-11" variant="outline" disabled={busy || rows.length < PAGE} onClick={() => search(filtersUsed,start+PAGE)}>{label('Next')}</Button>
          </footer>
        </section>
      {bill ? (
        <article className="min-w-0 space-y-3 rounded-lg border bg-white p-3 lg:max-h-[80vh] lg:overflow-auto">
          <Receipt bill={bill}/>
          <div className="flex flex-wrap items-center gap-2 pt-2">
            <Button disabled={busy} className="min-h-11" onClick={() => void print()}>
              {t(!displayedRetry ? 'order.print_receipt'
                : ['FAILED', 'ERROR'].includes(outcome) ? 'order.retry_copy' : 'order.check_copy')}
            </Button>
            <Button
              type="button"
              variant="outline"
              disabled={busy || !canModifyClosed}
              className="min-h-11"
              onClick={() => setShowTipDialog(true)}
            >
              {t('privileged_actions.tip_adjust')}
            </Button>
            <Button
              type="button"
              variant="outline"
              disabled={busy || !canModifyClosed}
              className="min-h-11"
              onClick={() => setShowReturnDialog(true)}
            >
              {t('void_return.return_refund_action')}
            </Button>
            <Button
              type="button"
              variant="outline"
              disabled={busy || !canModifyClosed}
              className="min-h-11"
              onClick={() => setShowReopenDialog(true)}
            >
              {t('void_return.reopen_adjust_action')}
            </Button>
          </div>
          {!canModifyClosed && (
            <p className="text-xs text-gray-600">{bill.is_return ? label('Return locked') : t('void_return.consolidated_locked_hint')}</p>
          )}
        </article>
      ) : <p className="rounded-lg border bg-white p-4 text-slate-600">{label('Select a check')}</p>}
      </div></>}

      {bill && showReturnDialog && (
        <ReturnCheckDialog
          open={showReturnDialog}
          invoiceId={bill.name}
          onCompleted={async (res) => {
            setShowReturnDialog(false);
            setMessage(
              t('void_return.return_success', {
                return_invoice: res.return_invoice,
                amount: formatMoneyAmount(res.refund_total, res.currency),
              }),
            );
            const profile = usePOSStore.getState().posProfile;
            if (profile && res.return_invoice) {
              try {
                await printOrder({
                  orderId: res.return_invoice,
                  posProfile: profile,
                  printFormat: resolvePrintFormat({}, profile.print_format),
                  skipStatusUpdate: true,
                });
              } catch {
                // Best-effort print; return is already posted and displayed above.
              }
            }
            void search(filtersUsed, start);
          }}
          onClose={() => setShowReturnDialog(false)}
        />
      )}

      {bill && showReopenDialog && (
        <ReopenAdjustCheckDialog
          open={showReopenDialog}
          bill={bill}
          onCompleted={(res) => {
            setShowReopenDialog(false);
            const target =
              res.action === 'adjust_closed_check'
                ? res.replacement_invoice
                : res.reopened_invoice;
            setMessage(
              t('void_return.reopen_success', {
                replacement: target,
                reversal: res.reversal_return,
              }),
            );
            void search(filtersUsed, start);
          }}
          onClose={() => setShowReopenDialog(false)}
        />
      )}

      {pendingCopyApproval && (
        <ManagerApproval
          open
          posProfile={pendingCopyApproval.bill.pos_profile}
          privilege="reprint_bill"
          title={t('privileged_actions.reprint_bill')}
          summaryLines={[
            `${t('privileged_actions.check_ref')}: ${pendingCopyApproval.bill.name}`,
            formatMoneyAmount(pendingCopyApproval.bill.grand_total, pendingCopyApproval.bill.currency),
          ]}
          reference={{ doctype: 'POS Invoice', name: pendingCopyApproval.bill.name }}
          claim={pendingCopyApproval.claim}
          requireReason
          onApproved={(res) => {
            const pending = pendingCopyApproval;
            setPendingCopyApproval(null);
            void print(res, pending.idempotencyKey);
          }}
          onCancel={() => {
            copies.discard(pendingCopyApproval.bill.name, pendingCopyApproval.idempotencyKey);
            setPendingCopyApproval(null);
          }}
        />
      )}

      {bill && (
        <TipAdjustDialog
          open={showTipDialog}
          onOpenChange={setShowTipDialog}
          posProfile={bill.pos_profile}
          invoiceName={bill.name}
          currentTip={bill.custom_charged_tip ?? 0}
          tipServer={bill.waiter}
          modeOfPayment={bill.payments.find((p) => p.amount > 0)?.mode_of_payment}
          currency={bill.currency}
          onSuccess={() => search(filtersUsed, start)}
        />
      )}
    </main>
  );
}
