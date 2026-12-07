import { call } from '@ury/core';
import { afterEach, expect, it, vi } from 'vitest';
import { printBillGuarded, type PrintPrompt } from './bill-print';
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
