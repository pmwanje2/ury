import { call } from '@ury/core';
import type { PrivilegedActionAuth } from './privileged-actions-api';
import { t } from '../i18n';
import { extractAuthErrorCode, isReasonRequiredError, type OverrideReason } from './override-api';
import { printOrder } from './print';

export interface BillPrintState {
  pos_profile?: string | null;
  printed: boolean;
  next_print_number: number;
  is_reprint: boolean;
  requires_reason: boolean;
  approval: 'none' | 'self' | 'manager';
  reasons: OverrideReason[];
  settle_requires_print: boolean;
}

function isValidPrintReason(row: unknown): boolean {
  if (row === null || typeof row !== 'object') return false;
  const prototype = Object.getPrototypeOf(row);
  if (prototype !== Object.prototype && prototype !== null) return false;

  const { code, description, requires_note } = row as Record<string, unknown>;
  return typeof code === 'string' && code.trim().length > 0 &&
    typeof description === 'string' && description.trim().length > 0 &&
    (requires_note === 0 || requires_note === 1);
}

const BILL_READ_TIMEOUT_MS = 5000;

export function billDelay(ms: number, signal: AbortSignal): Promise<void> {
  return new Promise(resolve => {
    if (signal.aborted) { resolve(); return; }
    const timer = setTimeout(finish, ms);
    function finish() {
      clearTimeout(timer);
      signal.removeEventListener('abort', finish);
      resolve();
    }
    signal.addEventListener('abort', finish);
  });
}

async function withBillReadDeadline<T>(read: (signal: AbortSignal) => Promise<T>, parent?: AbortSignal) {
  const controller = new AbortController();
  const abort = () => controller.abort();
  if (parent?.aborted) throw new Error(t('order.print_state_unavailable'));
  parent?.addEventListener('abort', abort);
  try {
    const result = read(controller.signal);
    const deadline = billDelay(BILL_READ_TIMEOUT_MS, controller.signal).then(() => {
      throw new Error(t('order.print_state_unavailable'));
    });
    return await Promise.race([deadline, result]);
  } finally {
    abort();
    parent?.removeEventListener('abort', abort);
  }
}

export async function fetchBillPrintState(invoice: string, posProfile?: string, signal?: AbortSignal) {
  const response = await withBillReadDeadline(() =>
    call.get<{message: BillPrintState | null}>('ury.ury_pos.floor_actions.bill_print_state', {
      invoice, ...(posProfile ? {pos_profile: posProfile} : {}),
    }), signal);
  const state = response?.message;
  if (!state || typeof state !== 'object' ||
      !['none', 'self', 'manager'].includes(state.approval) ||
      typeof state.requires_reason !== 'boolean' || typeof state.is_reprint !== 'boolean' ||
      !Number.isInteger(state.next_print_number) || state.next_print_number < 1 ||
      !Array.isArray(state.reasons) || !state.reasons.every(isValidPrintReason) ||
      (state.pos_profile != null && typeof state.pos_profile !== 'string')) {
    throw new Error(t('order.print_state_unavailable'));
  }
  return state;
}

export function billPrintLabel(state?: BillPrintState | null) {
  return state?.is_reprint ? t('order.reprint_copy', {number: state.next_print_number}) : t('order.print_bill');
}

export type BillPrintParams = Pick<Parameters<typeof printOrder>[0], 'orderId' | 'posProfile' | 'printFormat'>;
export interface PrintPrompt {
  posProfile: string;
  title: string;
  approverMode: 'self' | 'manager';
  reasons: OverrideReason[];
  printNumber: number;
}
export type BillApproval = PrivilegedActionAuth;

function isPrintPolicyRace(error: unknown): boolean {
  if (isReasonRequiredError(error)) return true;
  const code = extractAuthErrorCode(error);
  return code === 'POS-AUTH-REQUIRED' || code === 'POS-AUTH-CHANGED';
}

export async function printBillGuarded(params: BillPrintParams,
  prompt: (request: PrintPrompt) => Promise<BillApproval | null>, current = () => true, signal?: AbortSignal) {
  for (const retry of [false, true]) {
    const state = await fetchBillPrintState(params.orderId, params.posProfile.name, signal);
    if (!current()) return false;
    let approval: BillApproval = {};
    if (state.requires_reason || state.approval !== 'none') {
      const result = await prompt({
        posProfile: state.pos_profile || params.posProfile.name,
        title: billPrintLabel(state),
        approverMode: state.approval === 'self' ? 'self' : 'manager',
        reasons: state.reasons, printNumber: state.next_print_number,
      });
      if (!result || !current()) return false;
      approval = state.approval === 'self' ? {reason: result.reason, reasonNote: result.reasonNote} : result;
    }
    try {
      const receipt = await printOrder({...params, ...approval});
      // A tracked job already exists even when the initiating view has closed.
      return typeof receipt === 'object' ? receipt : current();
    } catch (error) {
      if (retry) throw error;
      const message = error instanceof Error ? error.message : '';
      if (!isPrintPolicyRace(message) && !isPrintPolicyRace(error)) throw error;
    }
  }
  return false;
}


export const billJobMessage = {
  pending: 'payment.bill_pending',
  failed: 'payment.bill_job_failed',
  superseded: 'payment.bill_superseded',
  missing: 'payment.bill_job_expired',
} as const;

type BillJobStatus = keyof typeof billJobMessage | 'delivered';

export function withBillStatusDeadline(read: (signal: AbortSignal) => Promise<BillJobStatus>, signal?: AbortSignal) {
  return withBillReadDeadline(read, signal).catch(() => 'pending' as const);
}

export function trackedBillStatus(invoice: string, profile: string, jobs: string[], current = () => true, signal?: AbortSignal) {
  return withBillStatusDeadline(scope => readJobStatuses(invoice, profile, jobs, current, scope), signal);
}

async function readJobStatuses(invoice: string, profile: string, jobs: string[], current: () => boolean, signal: AbortSignal) {
  type Job = {status: string; delivery_outcome?: 'delivered' | 'pending' | 'superseded'};
  type JobResponse = {status: string; code?: string; print_job?: Job};
  let finished = false;
  let confirm!: (status: 'delivered') => void;
  const delivered = new Promise<'delivered'>(resolve => { confirm = resolve; });
  let policyCheck: Promise<BillJobStatus> | undefined;
  async function checkPolicy(): Promise<BillJobStatus> {
    try {
      const policy = await fetchBillPrintState(invoice, profile, signal);
      if (signal.aborted || !current()) return 'pending';
      if (policy.settle_requires_print === false && policy.printed === true) {
        finished = true;
        confirm('delivered');
        return 'delivered';
      }
      return policy.settle_requires_print === true ? 'superseded' : 'pending';
    } catch {
      return 'pending';
    }
  }

  const checks = jobs.map(async (print_job_id): Promise<BillJobStatus> => {
    const response = await call.get<{message: JobResponse}>(
      'ury.ury.api.ury_print.get_print_job_status', {print_job_id, invoice}).catch(() => undefined);
    const message = response?.message;
    if (message?.status === 'Failure' && message.code === 'JOB_NOT_FOUND') return 'missing';
    const job = message?.status === 'Success' ? message.print_job : undefined;
    if (job?.status === 'FAILED' || job?.status === 'CANCELED') return 'failed';
    if (job?.status === 'COMPLETED') {
      if (job.delivery_outcome === 'superseded') return 'superseded';
      if (job.delivery_outcome === 'delivered' && !finished && !signal.aborted && current()) {
        policyCheck ??= checkPolicy().finally(() => { policyCheck = undefined; });
        return policyCheck;
      }
    }
    return 'pending';
  });

  const all = Promise.all(checks).then((statuses): BillJobStatus => {
    if (!statuses.length || statuses.includes('pending')) return 'pending';
    if (statuses.includes('superseded')) return 'superseded';
    if (statuses.includes('missing')) return 'missing';
    return 'failed';
  });
  return Promise.race([delivered, all]);
}
