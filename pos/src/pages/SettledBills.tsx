import { useCallback, useEffect, useRef, useState } from 'react';
import { Link, useLocation, useNavigate } from 'react-router-dom';
import { call, parseFrappeError } from '@ury/core';
import { Button, Input, showToast } from '@ury/ui';
import { t, tData } from '../i18n';
import { isAuthRequiredError, overrideActionErrorMessage } from '../lib/override-api';
import { extractAuthChallenge, isReasonRequiredError } from '../lib/privileged-actions-api';
import ManagerApproval, { type ManagerApprovalResult } from '../components/ManagerApproval';
import TipAdjustDialog from '../components/TipAdjustDialog';
import { usePOSStore } from '../store/pos-store';
import { usePendingBillCopies } from '../lib/pending-bill-copy';
import { deliverReservedCopy, printOrder, type PrintBillCopyResult } from '../lib/print';
import { resolvePrintFormat } from '../lib/invoice-api';
import { useShowReopenedCheck } from '../lib/open-check';
import { formatMoneyAmount } from '../lib/void-return-api';
import ReturnCheckDialog from '../components/ReturnCheckDialog';
import ReopenAdjustCheckDialog from '../components/ReopenAdjustCheckDialog';

import { CheckList, Receipt, Summary } from './ClosedCheck';
import { type Bill, type CheckPage, label, quickFilters } from './closed-check-data';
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

function isRoomChargeBill(b: Bill | null): boolean {
  if (!b) return false;
  if (b.is_room_charge) return true;
  if (typeof b.room_number === 'string' && b.room_number.trim()) return true;
  if (typeof b.custom_room_charge_stay === 'string' && b.custom_room_charge_stay.trim()) return true;
  return (b.payments || []).some(
    (p) => Number(p.amount) > 0 && /\b(room[\s_-]*charge|folio)\b/i.test(p.mode_of_payment || ''),
  );
}

function localDate(days = 0) {
  const d = new Date();
  d.setDate(d.getDate() + days);
  return [
    d.getFullYear(),
    String(d.getMonth() + 1).padStart(2, '0'),
    String(d.getDate()).padStart(2, '0'),
  ].join('-');
}

function businessScope(params: Record<string, string>, activeDate: string) {
  const next = { ...params };
  delete next.date_from;
  delete next.date_to;
  delete next.business_date;
  if (activeDate) next.business_date = activeDate;
  else next.date_from = next.date_to = localDate();
  return next;
}

export default function SettledBills() {
  const location = useLocation();
  const navigate = useNavigate();
  const showReopenedCheck = useShowReopenedCheck();
  const query = new URLSearchParams(location.search);
  const setQuery = (next:URLSearchParams) => navigate({pathname:location.pathname,search:next.toString()});
  const linkedCheck = query.get('check');
  const status = quickFilters.find(([key])=>key===query.get('status'))?.[0] || 'all';
  const [page, setPage] = useState<CheckPage | null>(null);
  const rows = page?.rows;
  const [bill, select] = useState<Bill | null>(null);
  const [filtersUsed, setFilters] = useState<Record<string, string>>({});
  const profile = usePOSStore((state) => state.posProfile);
  const activeDate = profile?.active_business_date || '';
  const [draft, setDraft] = useState<Record<string, string>>({});
  const [preset, setPreset] = useState('Business Date');
  const followsBusinessDate = useRef(true);
  const applied = useRef<Record<string, string>>({ status_filter: status });
  const [request] = useState(() => ({ id: 0 }));
  const receipt = useRef<HTMLElement>(null);
  useEffect(() => {
    if (bill && window.matchMedia?.('(max-width: 1023px)').matches) {
      receipt.current?.scrollIntoView?.({ block: 'start' });
    }
  }, [bill]);
  const [start, setStart] = useState(0);
  const [acting, setBusy] = useState(false);
  const [loading, setLoading] = useState(false);
  const busy = acting || loading;
  const [scopeError, setScopeError] = useState('');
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

  const search = useCallback(
    async (params: Record<string, string>, offset: number, preserveSelection = false) => {
      applied.current = params;
      const id = ++request.id;
      setFilters(params);
      setStart(offset);
      setLoading(true);
      if (!preserveSelection) {
        select(null);
        setPage(null);
        setMessage('');
      }
      setScopeError('');
      try {
        const response = await call.get<{ message: CheckPage }>(method + 'list_settled_bills', {
          ...params,
          start: offset,
          page_length: PAGE,
        });
        if (id === request.id) setPage(response.message);
      } catch (error) {
        if (id === request.id) setMessage(parseFrappeError(error));
      } finally {
        if (id === request.id) setLoading(false);
      }
    },
    [request],
  );

  useEffect(
    () => () => {
      request.id++;
    },
    [request],
  );
  const outlet = profile?.name;
  const previousOutlet = useRef(outlet);
  useEffect(() => {
    const sameOutlet = previousOutlet.current === outlet;
    previousOutlet.current = outlet;
    if (applied.current.status_filter !== status) {
      void search({...applied.current,status_filter:status},0);
      return;
    }
    if (!followsBusinessDate.current) return;
    void search(businessScope(applied.current, activeDate), 0, sameOutlet);
  }, [activeDate, outlet, search, status]);
  useEffect(()=>{
    if (!linkedCheck) { select(null); return; }
    let active = true;
    call.get<{message:Bill}>(method+'get_closed_check',{invoice:linkedCheck})
      .then(reply=>{if(active && reply.message?.name===linkedCheck) select(reply.message);})
      .catch(error=>{if(active) setMessage(parseFrappeError(error));});
    return ()=>{active=false;};
  },[linkedCheck]);

  function applyDraft(
    next: Record<string, string>,
    selected: string,
    status = applied.current.status_filter,
  ) {
    const params = Object.fromEntries(
      Object.entries(next)
        .map(([k, v]) => [k, v.trim()])
        .filter(([, v]) => v),
    );
    const scope = selected === 'Business Date' ? businessScope(params, activeDate) : params;
    if (!scope.business_date) {
      const {date_from: from, date_to: to} = scope;
      if ((!from || !to) && (from || to || !scope.bill_no)) {
        setScopeError(label('Date scope required'));
        return;
      }
      if (from && to) {
        const days = (Date.parse(to) - Date.parse(from)) / 86400000;
        if (!(days >= 0 && days <= 31)) {
          setScopeError(label('Date span invalid'));
          return;
        }
      }
    }
    const nextQuery = new URLSearchParams(query);
    nextQuery.delete('check');
    nextQuery.set('status', status);
    setQuery(nextQuery);
    void search({ ...scope, status_filter: status }, 0);
  }

  function choosePreset(selected: string) {
    followsBusinessDate.current = selected === 'Business Date';
    setPreset(selected);
    if (selected === 'Custom') {
      setDraft({ ...draft, date_from: displayDate('date_from'), date_to: displayDate('date_to') });
      return;
    }
    const from =
      selected === 'Yesterday' ? localDate(-1) : selected === 'Last 7 Days' ? localDate(-6) : localDate();
    const next = { ...draft, date_from: from, date_to: selected === 'Yesterday' ? from : localDate() };
    setDraft(next);
    applyDraft(next, selected);
  }

  function displayDate(key: string) {
    return preset === 'Business Date' ? activeDate || localDate() : draft[key] || '';
  }

  async function printAuditCopy() {
    if (!bill || busy) return;
    setBusy(true);
    setMessage('');
    try {
      const { message } = await call.post<{ message: { html: string } }>(
        method + 'get_void_audit_copy', { invoice: bill.name },
      );
      const slip = window.open('', '_blank');
      if (!slip) throw new Error(label('Allow audit print window'));
      slip.opener = null;
      slip.document.open();
      slip.document.write(message.html);
      slip.document.close();
      slip.print();
    } catch (error) {
      setMessage(parseFrappeError(error));
    } finally {
      setBusy(false);
    }
  }

  async function print(approval?: ManagerApprovalResult, overrideKey?: string) {
    const targetBill = pendingCopyApproval?.bill ?? bill;
    if (!targetBill || targetBill.docstatus === 2 || busy) return;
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

  const isConsolidated = Boolean(
    bill && (bill.consolidated_invoice || bill.status === 'Consolidated'),
  );
  const canReturnClosed = Boolean(
    bill && bill.docstatus !== 2 && Number(bill.is_return || 0) !== 1,
  );
  const canModifyClosed = Boolean(canReturnClosed && !isConsolidated);
  const noOpenShift = profile?.active_opening_entry === null && profile.name === bill?.pos_profile;

  return (
    <main className="flex-1 overflow-auto p-4 space-y-4">
      <Link className="text-blue-700 underline" to="/orders">
        {t('footer.orders')}
      </Link>
      <h1 className="text-xl font-semibold">{t('orders.settled_closed')}</h1>
      <form
        className="grid gap-3 rounded-lg border bg-white p-4 shadow-sm"
        onSubmit={(e) => {
          e.preventDefault();
          applyDraft(draft, preset);
        }}
      >
        <div className="flex flex-wrap gap-2">
          {['Business Date', 'Today', 'Yesterday', 'Last 7 Days', 'Custom'].map((name) => (
            <Button
              type="button"
              className="min-h-11 rounded-full"
              variant={preset === name ? 'default' : 'outline'}
              key={name}
              disabled={busy}
              aria-pressed={preset === name}
              onClick={() => choosePreset(name)}
            >
              {label(name)}
            </Button>
          ))}
        </div>
        <div className="grid gap-3 sm:grid-cols-3 xl:grid-cols-6">
          {Object.entries(filters).map(([name, title]) => (
            <label key={name} className="grid gap-1 text-sm font-medium">
              {label(title)}
              <Input
                className="min-h-11 min-w-0 rounded-md border border-slate-300 px-3"
                name={name}
                type={name.startsWith('date_') ? 'date' : 'text'}
                value={name.startsWith('date_') ? displayDate(name) : draft[name] || ''}
                onChange={(e) => {
                  if (name.startsWith('date_')) {
                    followsBusinessDate.current = false;
                    setDraft({
                      ...draft,
                      date_from: displayDate('date_from'),
                      date_to: displayDate('date_to'),
                      [name]: e.target.value,
                    });
                    setPreset('Custom');
                  } else setDraft({ ...draft, [name]: e.target.value });
                }}
              />
            </label>
          ))}
        </div>
        <div className="flex gap-2">
          <Button className="min-h-11" type="submit" disabled={busy}>
            {label('Search')}
          </Button>
          <Button
            className="min-h-11"
            type="button"
            variant="outline"
            disabled={busy}
            onClick={() => {
              followsBusinessDate.current = true;
              setDraft({});
              setPreset('Business Date');
              applyDraft({}, 'Business Date', 'all');
            }}
          >
            {label('Reset')}
          </Button>
        </div>
      </form>
      {busy && (
        <p role="status">
          <span className="me-2 inline-block h-4 w-4 animate-spin rounded-full border-2 border-t-transparent" />
          {label('Working')}
        </p>
      )}
      {scopeError && <p role="alert" className="text-sm text-red-700">{scopeError}</p>}
      {message && <p role="status">{message}</p>}
      {rows && page && (
        <>
          <Summary summary={page.summary} />
          <div className="flex flex-wrap gap-2">
            {quickFilters.map(([code, title, count]) => (
              <Button
                key={code}
                type="button"
                className="min-h-11 rounded-full"
                variant={code === filtersUsed.status_filter ? 'default' : 'outline'}
                disabled={busy}
                aria-pressed={code === filtersUsed.status_filter}
                onClick={() => {
                  const next = new URLSearchParams(query);
                  next.set('status',code);
                  next.delete('check');
                  setQuery(next);
                  if (code===status) void search({...filtersUsed,status_filter:code},0);
                }}
              >
                {label(title)} <span className="tabular-nums">{page.summary[count]}</span>
              </Button>
            ))}
          </div>
          <div className="grid items-start gap-4 lg:grid-cols-[minmax(0,3fr)_minmax(0,2fr)]">
            <section className="min-w-0 rounded-lg border bg-white" aria-label={label('Search results')}>
              <CheckList
                rows={rows}
                selected={bill}
                busy={busy}
                pick={(row) => {
                  select(row);
                  const next = new URLSearchParams(query);
                  next.set('check',row.name);
                  setQuery(next);
                  setMessage('');
                  setOutcome(copies.pending(row.name) ? 'SUBMITTED' : '');
                }}
              />
              <footer className="flex flex-wrap items-center justify-between gap-2 border-t p-2 text-sm tabular-nums">
                <Button
                  className="min-h-11"
                  variant="outline"
                  disabled={busy || start === 0}
                  onClick={() => search(filtersUsed, start - PAGE)}
                >
                  {label('Previous')}
                </Button>
                {t('inquiry.Page range', {
                  range: rows.length ? `${start + 1}–${start + rows.length}` : '0',
                  total: page.total_count,
                })}
                <Button
                  className="min-h-11"
                  variant="outline"
                  disabled={busy || start + PAGE >= page.total_count}
                  onClick={() => search(filtersUsed, start + PAGE)}
                >
                  {label('Next')}
                </Button>
              </footer>
            </section>
            {bill ? (
              <article
                ref={receipt}
                className="min-w-0 space-y-3 rounded-lg border bg-white p-3 lg:max-h-[80vh] lg:overflow-auto"
              >
                <div data-audit-content><Receipt bill={bill} /></div>
                <div className="flex flex-wrap items-center gap-2 pt-2">
                  {bill.can_print_audit_copy && bill.detail_loaded !== false && (bill.docstatus===2 || !!bill.voided_items?.length) &&
                    <Button variant="outline" disabled={busy} onClick={() => void printAuditCopy()}>
                      {label('Print Audit Copy (Not a Receipt)')}
                    </Button>}
                  <Button disabled={busy || bill.docstatus===2} className="min-h-11" onClick={() => void print()}>
                    {t(
                      !displayedRetry
                        ? 'order.print_receipt'
                        : ['FAILED', 'ERROR'].includes(outcome)
                          ? 'order.retry_copy'
                          : 'order.check_copy',
                    )}
                  </Button>
                  <Button
                    type="button"
                    variant="outline"
                    disabled={busy || !canModifyClosed}
                    className="min-h-11"
                    onClick={() => {
                      if (isRoomChargeBill(bill)) {
                        setShowReopenDialog(true);
                      } else {
                        setShowTipDialog(true);
                      }
                    }}
                  >
                    {t('privileged_actions.tip_adjust')}
                  </Button>
                  <Button
                    type="button"
                    variant="outline"
                    disabled={busy || !canReturnClosed}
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
                {canReturnClosed && noOpenShift && (
                  <p className="text-xs text-gray-600">{t('void_return.no_open_shift', { till: bill.pos_profile })}</p>
                )}
                {!canModifyClosed && (
                  <p className="text-xs text-gray-600">
                    {bill.docstatus===2 ? label('Cancelled checks have no guest receipt') : bill.is_return ? label('Return locked') : t('void_return.consolidated_locked_hint')}
                  </p>
                )}
              </article>
            ) : (
              <p className="rounded-lg border bg-white p-4 text-slate-600">{label('Select a check')}</p>
            )}
          </div>
        </>
      )}

      {bill && showReturnDialog && (
        <ReturnCheckDialog
          open={showReturnDialog}
          invoiceId={bill.name}
          originalPosProfile={bill.pos_profile}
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
            showToast.success(
              t('void_return.reopen_success', {
                replacement: target,
                reversal: res.reversal_return,
              }),
            );
            void search(filtersUsed, start);
            if (res.action === 'reopen_closed_check') void showReopenedCheck(target);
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
          onOpenAdjust={() => setShowReopenDialog(true)}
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
