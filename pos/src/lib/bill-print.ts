import { call } from '@ury/core';
import type { PrivilegedActionAuth } from './privileged-actions-api';
import { t } from '../i18n';
import { isAuthRequiredError, isReasonRequiredError, type OverrideReason } from './override-api';
import { printOrder } from './print';

export interface BillPrintState {
  printed: boolean;
  next_print_number: number;
  is_reprint: boolean;
  requires_reason: boolean;
  approval: 'none' | 'self' | 'manager';
  reasons: OverrideReason[];
  settle_requires_print: boolean;
}

export async function fetchBillPrintState(invoice: string, posProfile?: string) {
  const { message } = await call.get<{message: BillPrintState}>('ury.ury_pos.floor_actions.bill_print_state', {
    invoice, ...(posProfile ? {pos_profile: posProfile} : {}),
  });
  return message;
}

export function billPrintLabel(state?: BillPrintState | null) {
  return state?.is_reprint ? t('order.reprint_copy', {number: state.next_print_number}) : t('order.print_bill');
}

export type BillPrintParams = Pick<Parameters<typeof printOrder>[0], 'orderId' | 'posProfile' | 'printFormat'>;
export interface PrintPrompt {
  approverMode: 'self' | 'manager';
  reasons: OverrideReason[];
  printNumber: number;
}
export type BillApproval = PrivilegedActionAuth;

export async function printBillGuarded(params: BillPrintParams,
  prompt: (request: PrintPrompt) => Promise<BillApproval | null>, current = () => true) {
  for (const retry of [false, true]) {
    const state = await fetchBillPrintState(params.orderId, params.posProfile.name);
    if (!current()) return false;
    let approval: BillApproval = {};
    if (retry || state.requires_reason || state.approval !== 'none') {
      const result = await prompt({
        approverMode: state.approval === 'self' ? 'self' : 'manager',
        reasons: state.reasons, printNumber: state.next_print_number,
      });
      if (!result || !current()) return false;
      approval = state.approval === 'self' ? {reason: result.reason, reasonNote: result.reasonNote} : result;
    }
    try {
      await printOrder({...params, ...approval});
      return current();
    } catch (error) {
      if (retry) throw error;
      const message = error instanceof Error ? error.message : '';
      if (!isReasonRequiredError(message) && !isAuthRequiredError(message)
          && !isReasonRequiredError(error) && !isAuthRequiredError(error)) throw error;
    }
  }
  return false;
}
