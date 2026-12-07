import { call } from '@ury/core';
import { afterEach, expect, it, vi } from 'vitest';
import { printBillGuarded, trackedBillStatus, type PrintPrompt } from './bill-print';
import type { PosProfileCombined } from './pos-profile-api';
import { printOrder } from './print';

vi.mock('./print', () => ({ printOrder: vi.fn() }));

afterEach(() => {
  vi.restoreAllMocks();
  vi.mocked(printOrder).mockReset();
});

it.each(['delivered', 'changed again'] as const)(
  'refreshes a stale copy approval and retries once when the retry is %s',
  async outcome => {
    const policy = { printed: true, is_reprint: true, requires_reason: true,
      approval: 'manager', reasons: [], settle_requires_print: false };
    const state = vi.spyOn(call, 'get')
      .mockResolvedValueOnce({ message: { ...policy, next_print_number: 2 } })
      .mockResolvedValueOnce({ message: { ...policy, next_print_number: 3 } });
    const prompt = vi.fn(async ({ printNumber }: PrintPrompt) => ({
      approvalToken: 'token-for-copy-' + printNumber, reason: 'GUEST',
    }));
    const firstError = { _server_messages: JSON.stringify([JSON.stringify({ message: '[POS-AUTH-CHANGED]' })]) };
    const secondError = new Error('[POS-AUTH-CHANGED] Copy #3 is stale');
    const print = vi.mocked(printOrder).mockRejectedValueOnce(firstError);
    if (outcome === 'delivered') print.mockResolvedValueOnce('network');
    else print.mockRejectedValueOnce(secondError);

    const result = printBillGuarded({ orderId: 'INV', posProfile: { name: 'Till' } as PosProfileCombined }, prompt);
    if (outcome === 'delivered') await expect(result).resolves.toBe(true);
    else await expect(result).rejects.toBe(secondError);

    expect(state).toHaveBeenCalledTimes(2);
    expect(prompt.mock.calls.map(([request]) => request.title)).toEqual(['Reprint (copy #2)', 'Reprint (copy #3)']);
    expect(print.mock.calls.map(([request]) => request.approvalToken)).toEqual(['token-for-copy-2', 'token-for-copy-3']);
  },
);

it.each([
  ['delivered', 'superseded', 'delivered'],
  ['delivered', 'PROCESSING', 'delivered'],
  ['missing', 'delivered', 'delivered'],
  ['PROCESSING', 'failed', 'pending'],
  ['superseded', 'QUEUED', 'pending'],
  ['missing', 'unreachable', 'pending'],
  ['failed', 'missing', 'missing'],
  ['failed', 'failed', 'failed'],
])('combines sibling outcomes %s and %s as %s', async (first, second, expected) => {
  vi.spyOn(call, 'get').mockImplementation(async (method, args) => {
    if (method.endsWith('bill_print_state')) return {message: {printed: true, settle_requires_print: false,
      next_print_number: 2, is_reprint: true, approval: 'none', requires_reason: false, reasons: []}};
    const state = String(args?.print_job_id);
    if (state === 'unreachable') throw new Error('Status unavailable');
    if (state === 'missing') return {message: {status: 'Failure', code: 'JOB_NOT_FOUND'}};
    const job = state === 'delivered' || state === 'superseded'
      ? {status: 'COMPLETED', delivery_outcome: state} : {status: state.toUpperCase()};
    return {message: {status: 'Success', print_job: job}};
  });
  await expect(trackedBillStatus('INV', 'Till', [first, second])).resolves.toBe(expected);
});

it.each(['slow', 'delivered'])('confirms delivery while the sibling is %s with one policy read', async sibling => {
  const completed = {message: {status: 'Success', print_job: {status: 'COMPLETED', delivery_outcome: 'delivered'}}};
  const policy = vi.fn(async () => ({message: {printed: true, settle_requires_print: false,
    next_print_number: 2, is_reprint: true, approval: 'none', requires_reason: false, reasons: []}}));
  const get = vi.spyOn(call, 'get').mockImplementation(async (name, args) => {
    if (name.endsWith('bill_print_state')) return policy();
    if (args.print_job_id === 'slow') return new Promise<never>(() => {});
    return completed;
  });
  const result = trackedBillStatus('INV', 'Till', ['first', sibling]);
  expect(get).toHaveBeenCalledTimes(2);
  await vi.waitFor(() => expect(policy).toHaveBeenCalledOnce());
  await expect(result).resolves.toBe('delivered');
  expect(policy).toHaveBeenCalledOnce();
});
