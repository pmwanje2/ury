import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { billPrintLabel, fetchBillPrintState, printBillGuarded, type BillApproval, type BillPrintParams, type BillPrintState } from './bill-print';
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

export function useBillPrint(scope: unknown, profile?: string) {
  const session = useMemo(() => ({active: false}), [scope, profile]);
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

  async function print(params: BillPrintParams) {
    if (locked.current || !session.active) return false;
    locked.current = true;
    try {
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
      }), () => session.active);
      if (printed) setRevision(n => n + 1);
      return printed;
    } catch (error) {
      if (!session.active) return false;
      throw error;
    } finally {
      locked.current = false;
    }
  }
  return {print, dialog, revision};
}


type SettlementPrintStatus = 'loading' | 'required' | 'ready' | 'unavailable';

export function useSettlementPrintState(invoice: string, profile: string) {
  const [status, setStatus] = useState<SettlementPrintStatus>('loading');
  const sequence = useRef(0);
  const refresh = useCallback(async () => {
    const request = ++sequence.current;
    setStatus('loading');
    try {
      const state = profile && await fetchBillPrintState(invoice, profile);
      if (request !== sequence.current) return;
      if (!state || typeof state.settle_requires_print !== 'boolean' || typeof state.printed !== 'boolean') {
        setStatus('unavailable');
        return;
      }
      setStatus(state.settle_requires_print ? 'required' : 'ready');
    } catch {
      if (request === sequence.current) setStatus('unavailable');
    }
  }, [invoice, profile]);
  useLayoutEffect(() => {
    void refresh();
    return () => { sequence.current++; };
  }, [refresh]);
  return {status, refresh, delivered: () => setStatus('ready')};
}
