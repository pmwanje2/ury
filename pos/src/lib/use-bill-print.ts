import { isLinkDown } from '@ury/core';
import { showToast } from '@ury/ui';
import { t } from '../i18n';
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { BILL_READ_TIMEOUT_MS, billJobMessage, billPrintLabel, fetchBillPrintState, printBillGuarded, trackedBillStatus, withBillStatusDeadline, type BillApproval, type BillPrintParams, type BillPrintState } from './bill-print';
import { billJobKey, pendingJobs, replaceJobs } from './pending-bill-jobs';
import type { ManagerApprovalProps, SelfApprovalProps } from '../components/ManagerApproval';

export function useBillLabel(invoice?: string | null, profile?: string, revision?: unknown) {
  const [label, setLabel] = useState<{invoice: string; profile: string; state: BillPrintState}>();
  useEffect(() => {
    let current = true;
    if (invoice && profile) {
      fetchBillPrintState(invoice, profile).then(state => {
        if (current) setLabel({invoice, profile, state});
      }).catch(() => {});
    }
    return () => { current = false; };
  }, [invoice, profile, revision]);
  return billPrintLabel(label?.invoice === invoice && label?.profile === profile ? label?.state : undefined);
}

export function useBillPrint(scope: unknown, profile?: string, cashier?: string | null) {
  const session = useMemo(() => ({active: false}), [scope, profile, cashier]);
  const locked = useRef(false);
  const cancel = useRef<(() => void) | undefined>(undefined);
  const [dialog, setDialog] = useState<ManagerApprovalProps | SelfApprovalProps | null>(null);
  const [revision, setRevision] = useState(0);
  useLayoutEffect(() => {
    session.active = true;
    return () => {
      session.active = false;
      cancel.current?.();
    };
  }, [session]);

  async function print(params: BillPrintParams, confirmQueued?: (jobs: string[]) => Promise<boolean>) {
    if (locked.current || !session.active) return false;
    locked.current = true;
    const key = billJobKey(params.orderId, params.posProfile.name, cashier);
    const reservation: string[] = [];
    try {
      const existing = pendingJobs(key);
      if (existing) {
        const status = existing.length ? await withBillStatusDeadline(
          current => trackedBillStatus(params.orderId, params.posProfile.name, existing, current),
          () => session.active && pendingJobs(key) === existing,
        ) : 'pending';
        if (!session.active || pendingJobs(key) !== existing) return false;
        if (status !== 'pending') replaceJobs(key, existing);
        if (status === 'delivered') { setRevision(n => n + 1); return true; }
        if (status === 'missing') setRevision(n => n + 1);
        showToast.info(t(billJobMessage[status]));
        return false;
      }
      replaceJobs(key, undefined, reservation);
      const printed = await printBillGuarded(params, request => new Promise(resolve => {
        const dismiss = () => finish(null);
        function finish(value: BillApproval | null) {
          if (cancel.current !== dismiss) return;
          cancel.current = undefined;
          setDialog(null);
          resolve(value);
        }
        cancel.current = dismiss;
        const common = {
          open: true, privilege: 'reprint_bill', reference: params.orderId, posProfile: request.posProfile,
          claim: {action: 'reprint_open_bill', invoice: params.orderId, print_number: request.printNumber},
          title: request.title, summaryLines: [params.orderId],
          requireReason: true, reasons: request.reasons, onCancel: dismiss,
        };
        setDialog(request.approverMode === 'self'
          ? {...common, approverMode: 'self', onApproved: finish}
          : {...common, approverMode: 'manager', onApproved: result => finish({
              approvalToken: result.token, reason: result.reason, reasonNote: result.note,
            })});
      }), () => session.active && pendingJobs(key) === reservation);
      let delivered: boolean;
      if (typeof printed === 'object') {
        if (!replaceJobs(key, reservation, printed.pendingJobs) || !session.active) return false;
        if (!confirmQueued) {
          showToast.info(t('payment.bill_pending'));
          return false;
        }
        delivered = await confirmQueued(printed.pendingJobs);
      } else {
        delivered = printed && pendingJobs(key) === reservation;
      }
      if (delivered && session.active) setRevision(n => n + 1);
      return delivered && session.active;
    } catch (error) {
      if (!session.active) return false;
      throw error;
    } finally {
      replaceJobs(key, reservation);
      locked.current = false;
    }
  }
  return {print, dialog, revision};
}


type SettlementPrintStatus = 'loading' | 'required' | 'ready' | 'unavailable' | 'offline';

export function useSettlementPrintState(invoice: string, profile: string) {
  const [status, setStatus] = useState<SettlementPrintStatus>('loading');
  const sequence = useRef(0);
  const refresh = useCallback(async () => {
    const request = ++sequence.current;
    setStatus('loading');
    let timer: ReturnType<typeof setTimeout>;
    const deadline = new Promise<undefined>(resolve => {
      timer = setTimeout(() => resolve(undefined), BILL_READ_TIMEOUT_MS);
    });
    try {
      const state = profile && await Promise.race([fetchBillPrintState(invoice, profile), deadline]);
      if (request !== sequence.current) return;
      if (!state || typeof state.settle_requires_print !== 'boolean' || typeof state.printed !== 'boolean') {
        setStatus('unavailable');
        return;
      }
      setStatus(state.settle_requires_print ? 'required' : 'ready');
    } catch (error) {
      if (request === sequence.current) setStatus(isLinkDown(error) ? 'offline' : 'unavailable');
    } finally {
      clearTimeout(timer!);
    }
  }, [invoice, profile]);
  useLayoutEffect(() => {
    void refresh();
    return () => { sequence.current++; };
  }, [refresh]);
  return {status, refresh, delivered: () => setStatus('ready')};
}
