import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { call } from '@ury/core';
import { initI18n } from '../src/i18n';
import ReopenAdjustCheckDialog from '../src/components/ReopenAdjustCheckDialog';

function makeBill(overrides: Record<string, unknown> = {}) {
  return {
    name: 'EXH00104',
    pos_profile: 'Till A',
    currency: 'UGX',
    grand_total: 50000,
    rounded_total: 50000,
    items: [{ item_name: 'Club Sandwich', qty: 1, amount: 50000 }],
    payments: [{ mode_of_payment: 'Cash', amount: 50000 }],
    ...overrides,
  };
}

function makeReturnablePayload(overrides: Record<string, unknown> = {}) {
  return {
    invoice: 'EXH00104',
    pos_profile: 'Till A',
    branch: 'Branch A',
    customer: 'Acme Corp',
    currency: 'UGX',
    precision: 0,
    grand_total: 50000,
    discount_amount: 0,
    total_taxes_and_charges: 0,
    charged_tip: 0,
    net_paid_amount: 50000,
    already_refunded_amount: 0,
    remaining_refundable_amount: 50000,
    original_payments: [{ mode_of_payment: 'Cash', amount: 50000 }],
    available_modes: ['Cash', 'Card'],
    adjust_modes: [
      { mode: 'Cash', kind: 'cash', reason: null, currency: 'UGX' },
      { mode: 'Card', kind: 'cash', reason: null, currency: 'UGX' },
    ],
    is_room_charge: false,
    room_number: null,
    room_charge: null,
    room_lookup_method: null,
    is_on_account: false,
    on_account: {
      enabled: true,
      selectable: true,
      eligible: true,
      is_default_customer: false,
      customer: 'Acme Corp',
      customer_name: 'Acme Corp',
      company: 'Hotel Co',
      currency: 'UGX',
      conversion_rate: 1,
      limit: 100000,
      balance: 20000,
      available: 80000,
      credit_hold: false,
      overdue_blocked: false,
      disabled: false,
      reason_code: null,
      reason: null,
    },
    is_fiscalised: false,
    items: [
      {
        item_row_name: 'ROW-1',
        item_code: 'SANDWICH',
        item_name: 'Club Sandwich',
        sold_qty: 1,
        returned_qty: 0,
        remaining_qty: 1,
        rate: 50000,
        amount: 50000,
      },
    ],
    reasons: [{ code: 'RET-QUALITY', description: 'Quality issue', requires_note: 0, applies_to: ['return'] }],
    ...overrides,
  };
}

beforeEach(async () => {
  document.cookie = 'user_id=cashier%40example.com; Path=/';
  await initI18n('en');
});

afterEach(() => {
  vi.restoreAllMocks();
});

describe('ReopenAdjustCheckDialog direct Cash <-> On Account flow', () => {
  it('surfaces On Account for eligible named customer, shows credit context, and posts on_account=1 with empty payments', async () => {
    vi.spyOn(call, 'get').mockImplementation(async (method: string) => {
      if (method === 'ury.ury_pos.void_return_reopen.get_returnable_check') {
        return { message: makeReturnablePayload() };
      }
      if (method === 'ury.ury_pos.override.list_reasons') {
        return {
          message: [
            { code: 'REOPEN-TENDER', description: 'Wrong payment method', requires_note: 0, applies_to: ['adjust_closed_check'] },
          ],
        };
      }
      return { message: [] };
    });

    const postSpy = vi.spyOn(call, 'post').mockResolvedValue({
      message: {
        action: 'adjust_closed_check',
        original_invoice: 'EXH00104',
        reversal_return: 'EXH00105',
        replacement_invoice: 'EXH00106',
        approver: 'mgr@example.com',
        credit_and_rebill: false,
      },
    });

    const onCompleted = vi.fn();
    render(
      <ReopenAdjustCheckDialog
        open
        bill={makeBill()}
        onCompleted={onCompleted}
        onClose={vi.fn()}
      />,
    );

    const tenderSelect = (await screen.findByLabelText(/replacement payment method/i)) as HTMLSelectElement;
    const oaOpt = (await screen.findByRole('option', { name: 'On Account' })) as HTMLOptionElement;
    expect(oaOpt.disabled).toBe(false);

    fireEvent.change(tenderSelect, { target: { value: oaOpt.value } });
    fireEvent.change(await screen.findByLabelText(/^reason$/i), { target: { value: 'REOPEN-TENDER' } });

    expect(screen.getByText(/Acme Corp/)).toBeInTheDocument();
    expect(screen.getByText(/100,000/)).toBeInTheDocument();
    expect(screen.getAllByText(/80,000/).length).toBeGreaterThanOrEqual(1);

    const submitBtn = screen.getByRole('button', { name: /apply adjustment/i }) as HTMLButtonElement;
    expect(submitBtn.disabled).toBe(false);
    fireEvent.click(submitBtn);

    await waitFor(() => expect(onCompleted).toHaveBeenCalledTimes(1));
    expect(postSpy).toHaveBeenCalledWith(
      'ury.ury_pos.void_return_reopen.adjust_closed_check',
      expect.objectContaining({
        invoice_id: 'EXH00104',
        payments: [],
        on_account: 1,
        reason: 'REOPEN-TENDER',
      }),
    );
  });

  it('requires on_account_over_limit manager PIN bound to orig.name when over limit, invalidates on tip change, and signs adjust_closed_check with on_account=1', async () => {
    const authoriseCalls: Array<Record<string, unknown>> = [];
    const adjustCalls: Array<Record<string, unknown>> = [];

    vi.spyOn(call, 'get').mockImplementation(async (method: string, params?: Record<string, unknown>) => {
      if (method === 'ury.ury_pos.void_return_reopen.get_returnable_check') {
        return {
          message: makeReturnablePayload({
            on_account: {
              enabled: true,
              selectable: true,
              eligible: true,
              is_default_customer: false,
              customer: 'Acme Corp',
              customer_name: 'Acme Corp',
              company: 'Hotel Co',
              currency: 'UGX',
              conversion_rate: 1,
              limit: 60000,
              balance: 30000,
              available: 30000,
              credit_hold: false,
              overdue_blocked: false,
              disabled: false,
              reason_code: null,
              reason: null,
            },
          }),
        };
      }
      if (method === 'ury.ury_pos.override.list_reasons') {
        const priv = String(params?.privilege || '');
        if (priv === 'on_account_over_limit') {
          return {
            message: [{ code: 'VIP-CREDIT', description: 'Approved corporate credit', requires_note: 0, applies_to: ['on_account_over_limit'] }],
          };
        }
        return {
          message: [{ code: 'REOPEN-TENDER', description: 'Wrong payment method', requires_note: 0, applies_to: ['adjust_closed_check'] }],
        };
      }
      if (method === 'ury.ury_pos.override.list_approvers') {
        return { message: [{ user: 'mgr@example.com', full_name: 'Alice Manager' }] };
      }
      if (method === 'ury.ury_pos.override.privilege_policy') {
        return { message: { privilege: params?.privilege, may_perform: false, requires_reason: false } };
      }
      return { message: [] };
    });

    vi.spyOn(call, 'post').mockImplementation(async (method: string, payload?: unknown) => {
      const body = (payload || {}) as Record<string, unknown>;
      if (method === 'ury.ury_pos.override.authorise') {
        authoriseCalls.push(body);
        const priv = String(body.privilege || '');
        return {
          message: {
            token: priv === 'on_account_over_limit' ? 'tok-credit-1' : 'tok-adjust-1',
            approver: 'mgr@example.com',
            approver_name: 'Alice Manager',
            expires_in: 120,
          },
        };
      }
      if (method === 'ury.ury_pos.void_return_reopen.adjust_closed_check') {
        adjustCalls.push(body);
        if (!body.approval_token) {
          throw new Error('A manager must approve this action. [POS-AUTH-REQUIRED]');
        }
        return {
          message: {
            action: 'adjust_closed_check',
            original_invoice: 'EXH00104',
            reversal_return: 'EXH00105',
            replacement_invoice: 'EXH00106',
            approver: 'mgr@example.com',
            credit_and_rebill: false,
          },
        };
      }
      return { message: null };
    });

    const onCompleted = vi.fn();
    render(
      <ReopenAdjustCheckDialog
        open
        bill={makeBill()}
        onCompleted={onCompleted}
        onClose={vi.fn()}
      />,
    );

    const tenderSelect = (await screen.findByLabelText(/replacement payment method/i)) as HTMLSelectElement;
    const oaOpt = (await screen.findByRole('option', { name: 'On Account' })) as HTMLOptionElement;
    fireEvent.change(tenderSelect, { target: { value: oaOpt.value } });
    fireEvent.change(await screen.findByLabelText(/^reason$/i), { target: { value: 'REOPEN-TENDER' } });

    const submitBtn = screen.getByRole('button', { name: /apply adjustment/i }) as HTMLButtonElement;
    expect(submitBtn.disabled).toBe(true);

    // Request credit limit override
    fireEvent.click(screen.getByRole('button', { name: /request credit limit override/i }));
    await screen.findByText(/Alice Manager/);
    const reasonSelects = screen.getAllByRole('combobox');
    const modalReason = reasonSelects.at(-1)!;
    fireEvent.change(modalReason, { target: { value: 'VIP-CREDIT' } });
    for (const d of ['4', '3', '2', '1']) {
      fireEvent.click(screen.getByRole('button', { name: d }));
    }
    fireEvent.click(screen.getByRole('button', { name: /approve/i }));

    await waitFor(() => expect(submitBtn.disabled).toBe(false));

    // Changing tip invalidates stale credit override approval
    const tipInput = screen.getByLabelText(/tip amount/i);
    fireEvent.change(tipInput, { target: { value: '5000' } });
    await waitFor(() => expect(submitBtn.disabled).toBe(true));

    // Re-approve for new total (55,000 -> projected 85,000, excess 25,000)
    fireEvent.click(screen.getByRole('button', { name: /request credit limit override/i }));
    await screen.findByText(/Alice Manager/);
    const modalReason2 = screen.getAllByRole('combobox').at(-1)!;
    fireEvent.change(modalReason2, { target: { value: 'VIP-CREDIT' } });
    for (const d of ['4', '3', '2', '1']) {
      fireEvent.click(screen.getByRole('button', { name: d }));
    }
    fireEvent.click(screen.getByRole('button', { name: /approve/i }));
    await waitFor(() => expect(submitBtn.disabled).toBe(false));

    // Submit -> hits adjust_closed_check POS-AUTH-REQUIRED -> approve adjust_closed_check -> succeeds!
    fireEvent.click(submitBtn);
    await screen.findByRole('button', { name: '4' });
    for (const d of ['4', '3', '2', '1']) {
      fireEvent.click(screen.getByRole('button', { name: d }));
    }
    fireEvent.click(screen.getByRole('button', { name: /approve/i }));

    await waitFor(() => expect(onCompleted).toHaveBeenCalledTimes(1));

    const creditAuth = authoriseCalls.filter((c) => c.privilege === 'on_account_over_limit').at(-1)!;
    expect(creditAuth.reference_name).toBe('EXH00104');
    const parsedCreditClaim =
      typeof creditAuth.claim === 'string' ? JSON.parse(creditAuth.claim) : creditAuth.claim;
    expect(parsedCreditClaim).toEqual(
      expect.objectContaining({
        customer: 'Acme Corp',
        company: 'Hotel Co',
        proposed: 55000,
        projected: 85000,
        limit: 60000,
        currency: 'UGX',
      }),
    );

    const adjustAuth = authoriseCalls.find((c) => c.privilege === 'adjust_closed_check')!;
    const parsedAdjustClaim =
      typeof adjustAuth.claim === 'string' ? JSON.parse(adjustAuth.claim) : adjustAuth.claim;
    expect(parsedAdjustClaim).toEqual(
      expect.objectContaining({
        original_invoice: 'EXH00104',
        payments: [],
        on_account: 1,
        customer: 'Acme Corp',
        tip_amount: 5000,
      }),
    );

    const finalAdjust = adjustCalls.at(-1)!;
    expect(finalAdjust).toEqual(
      expect.objectContaining({
        invoice_id: 'EXH00104',
        payments: [],
        on_account: 1,
        on_account_approval: 'tok-credit-1',
        on_account_reason: 'Approved corporate credit',
        approval_token: 'tok-adjust-1',
        tip_amount: 5000,
      }),
    );
  });

  it('blocks submit and shows clear reason when named customer is ineligible (credit hold)', async () => {
    vi.spyOn(call, 'get').mockImplementation(async (method: string) => {
      if (method === 'ury.ury_pos.void_return_reopen.get_returnable_check') {
        return {
          message: makeReturnablePayload({
            on_account: {
              enabled: true,
              selectable: true,
              eligible: false,
              is_default_customer: false,
              customer: 'Hold Corp',
              customer_name: 'Hold Corp',
              company: 'Hotel Co',
              currency: 'UGX',
              conversion_rate: 1,
              limit: 100000,
              balance: 0,
              available: 100000,
              credit_hold: true,
              overdue_blocked: false,
              disabled: false,
              reason_code: 'CREDIT-005',
              reason: 'This customer account is on credit hold.',
            },
          }),
        };
      }
      if (method === 'ury.ury_pos.override.list_reasons') {
        return {
          message: [{ code: 'REOPEN-TENDER', description: 'Wrong payment method', requires_note: 0, applies_to: ['adjust_closed_check'] }],
        };
      }
      return { message: [] };
    });

    render(
      <ReopenAdjustCheckDialog
        open
        bill={makeBill()}
        onCompleted={vi.fn()}
        onClose={vi.fn()}
      />,
    );

    const tenderSelect = (await screen.findByLabelText(/replacement payment method/i)) as HTMLSelectElement;
    const oaOpt = (await screen.findByRole('option', { name: 'On Account' })) as HTMLOptionElement;
    fireEvent.change(tenderSelect, { target: { value: oaOpt.value } });
    fireEvent.change(await screen.findByLabelText(/^reason$/i), { target: { value: 'REOPEN-TENDER' } });

    expect(screen.getByRole('alert')).toHaveTextContent(/credit hold/i);
    const submitBtn = screen.getByRole('button', { name: /apply adjustment/i }) as HTMLButtonElement;
    expect(submitBtn.disabled).toBe(true);
  });

  it('guides walk-in checks to Reopen check when till allows On Account and handles Unpaid -> Cash adjustment cleanly', async () => {
    vi.spyOn(call, 'get').mockImplementation(async (method: string) => {
      if (method === 'ury.ury_pos.void_return_reopen.get_returnable_check') {
        return {
          message: makeReturnablePayload({
            invoice: 'EXH00107',
            customer: 'Acme Corp',
            original_payments: [],
            net_paid_amount: 0,
            remaining_refundable_amount: 0,
            is_on_account: true,
          }),
        };
      }
      if (method === 'ury.ury_pos.override.list_reasons') {
        return {
          message: [{ code: 'REOPEN-TENDER', description: 'Wrong payment method', requires_note: 0, applies_to: ['adjust_closed_check'] }],
        };
      }
      return { message: [] };
    });

    const postSpy = vi.spyOn(call, 'post').mockResolvedValue({
      message: {
        action: 'adjust_closed_check',
        original_invoice: 'EXH00107',
        reversal_return: 'EXH00108',
        replacement_invoice: 'EXH00109',
        approver: 'mgr@example.com',
        credit_and_rebill: false,
      },
    });

    const onCompleted = vi.fn();
    render(
      <ReopenAdjustCheckDialog
        open
        bill={makeBill({ name: 'EXH00107', payments: [] })}
        onCompleted={onCompleted}
        onClose={vi.fn()}
      />,
    );

    const tenderSelect = (await screen.findByLabelText(/replacement payment method/i)) as HTMLSelectElement;
    await waitFor(() => expect(tenderSelect.value).toBe('Cash'));
    expect(screen.getByText(/On Account \(Unpaid\)/i)).toBeInTheDocument();

    fireEvent.change(await screen.findByLabelText(/^reason$/i), { target: { value: 'REOPEN-TENDER' } });
    fireEvent.click(screen.getByRole('button', { name: /apply adjustment/i }));

    await waitFor(() => expect(onCompleted).toHaveBeenCalledTimes(1));
    expect(postSpy).toHaveBeenCalledWith(
      'ury.ury_pos.void_return_reopen.adjust_closed_check',
      expect.objectContaining({
        invoice_id: 'EXH00107',
        payments: [{ mode_of_payment: 'Cash', amount: 50000 }],
      }),
    );
    const postedBody = postSpy.mock.calls.at(-1)?.[1] as Record<string, unknown>;
    expect(postedBody.on_account).toBeUndefined();
  });

  it('hides On Account option on walk-in checks and shows the Reopen check hint', async () => {
    vi.spyOn(call, 'get').mockImplementation(async (method: string) => {
      if (method === 'ury.ury_pos.void_return_reopen.get_returnable_check') {
        return {
          message: makeReturnablePayload({
            customer: 'Walk-in',
            on_account: {
              enabled: true,
              selectable: false,
              eligible: false,
              is_default_customer: true,
              customer: 'Walk-in',
              customer_name: 'Walk-in',
              company: 'Hotel Co',
              currency: 'UGX',
              conversion_rate: 1,
              limit: 0,
              balance: 0,
              available: 0,
              credit_hold: false,
              overdue_blocked: false,
              disabled: false,
              reason_code: 'CREDIT-001',
              reason: 'Select a named customer account.',
            },
          }),
        };
      }
      if (method === 'ury.ury_pos.override.list_reasons') {
        return {
          message: [{ code: 'REOPEN-TENDER', description: 'Wrong payment method', requires_note: 0, applies_to: ['adjust_closed_check', 'reopen_check'] }],
        };
      }
      return { message: [] };
    });

    render(
      <ReopenAdjustCheckDialog
        open
        bill={makeBill()}
        onCompleted={vi.fn()}
        onClose={vi.fn()}
      />,
    );

    expect(await screen.findByText(/named customer.*Reopen check/i)).toBeInTheDocument();
    expect(screen.queryByRole('option', { name: 'On Account' })).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'Switch to Reopen check' }));
    await waitFor(() =>
      expect(screen.getByRole('tab', { name: 'Reopen check' })).toHaveAttribute('aria-selected', 'true'),
    );
  });

  it('adds unrounded balance + FX proposed before rounding to account precision so credit claim matches backend (R2 P2-2a)', async () => {
    const authoriseCalls: Array<Record<string, unknown>> = [];

    vi.spyOn(call, 'get').mockImplementation(async (method: string, params?: Record<string, unknown>) => {
      if (method === 'ury.ury_pos.void_return_reopen.get_returnable_check') {
        return {
          message: makeReturnablePayload({
            invoice: 'EXH00115',
            currency: 'USD',
            precision: 2,
            conversion_rate: 3650.04,
            grand_total: 10,
            net_paid_amount: 10,
            remaining_refundable_amount: 10,
            original_payments: [{ mode_of_payment: 'Cash', amount: 10 }],
            adjust_modes: [{ mode: 'Cash', kind: 'cash', reason: null, currency: 'USD' }],
            on_account: {
              enabled: true,
              selectable: true,
              eligible: true,
              is_default_customer: false,
              customer: 'Acme Corp',
              customer_name: 'Acme Corp',
              company: 'Hotel Co',
              currency: 'UGX',
              conversion_rate: 3650.04,
              limit: 36500,
              balance: 0.4,
              available: 36499.6,
              credit_hold: false,
              overdue_blocked: false,
              disabled: false,
              reason_code: null,
              reason: null,
            },
          }),
        };
      }
      if (method === 'ury.ury_pos.override.list_reasons') {
        const priv = String(params?.privilege || '');
        if (priv === 'on_account_over_limit') {
          return {
            message: [{ code: 'VIP-CREDIT', description: 'Approved corporate credit', requires_note: 0, applies_to: ['on_account_over_limit'] }],
          };
        }
        return {
          message: [{ code: 'REOPEN-TENDER', description: 'Wrong payment method', requires_note: 0, applies_to: ['adjust_closed_check'] }],
        };
      }
      if (method === 'ury.ury_pos.override.list_approvers') {
        return { message: [{ user: 'mgr@example.com', full_name: 'Alice Manager' }] };
      }
      if (method === 'ury.ury_pos.override.privilege_policy') {
        return { message: { privilege: params?.privilege, may_perform: false, requires_reason: false } };
      }
      return { message: [] };
    });

    vi.spyOn(call, 'post').mockImplementation(async (method: string, payload?: unknown) => {
      const body = (payload || {}) as Record<string, unknown>;
      if (method === 'ury.ury_pos.override.authorise') {
        authoriseCalls.push(body);
        return {
          message: {
            token: 'tok-fx-credit-1',
            approver: 'mgr@example.com',
            approver_name: 'Alice Manager',
            expires_in: 120,
          },
        };
      }
      return { message: null };
    });

    render(
      <ReopenAdjustCheckDialog
        open
        bill={makeBill({
          name: 'EXH00115',
          currency: 'USD',
          conversion_rate: 3650.04,
          grand_total: 10,
          rounded_total: 10,
          payments: [{ mode_of_payment: 'Cash', amount: 10 }],
        })}
        onCompleted={vi.fn()}
        onClose={vi.fn()}
      />,
    );

    const tenderSelect = (await screen.findByLabelText(/replacement payment method/i)) as HTMLSelectElement;
    const oaOpt = (await screen.findByRole('option', { name: 'On Account' })) as HTMLOptionElement;
    fireEvent.change(tenderSelect, { target: { value: oaOpt.value } });
    fireEvent.change(await screen.findByLabelText(/^reason$/i), { target: { value: 'REOPEN-TENDER' } });

    // Unrounded 0.4 + (10 * 3650.04 = 36500.4) = 36500.8 -> rounds to 36501 (> limit 36500)
    const submitBtn = screen.getByRole('button', { name: /apply adjustment/i }) as HTMLButtonElement;
    expect(submitBtn.disabled).toBe(true);
    const overrideBtn = screen.getByRole('button', { name: /request credit limit override/i });
    fireEvent.click(overrideBtn);

    await screen.findByText(/Alice Manager/);
    fireEvent.change(screen.getAllByRole('combobox').at(-1)!, { target: { value: 'VIP-CREDIT' } });
    for (const d of ['4', '3', '2', '1']) {
      fireEvent.click(screen.getByRole('button', { name: d }));
    }
    fireEvent.click(screen.getByRole('button', { name: /approve/i }));

    await waitFor(() => expect(submitBtn.disabled).toBe(false));
    const creditAuth = authoriseCalls.find((c) => c.privilege === 'on_account_over_limit')!;
    const parsedClaim = typeof creditAuth.claim === 'string' ? JSON.parse(creditAuth.claim) : creditAuth.claim;
    expect(parsedClaim).toEqual(
      expect.objectContaining({
        customer: 'Acme Corp',
        company: 'Hotel Co',
        proposed: 36500,
        projected: 36501,
        limit: 36500,
        currency: 'UGX',
      }),
    );
  });

  it('aligns sub-unit FX over-limit threshold and reveals override modal/button when server returns CREDIT-004 (R2 P2-2b)', async () => {
    const adjustCalls: Array<Record<string, unknown>> = [];
    let getCount = 0;

    vi.spyOn(call, 'get').mockImplementation(async (method: string, params?: Record<string, unknown>) => {
      if (method === 'ury.ury_pos.void_return_reopen.get_returnable_check') {
        getCount += 1;
        // Initial hydration looks strictly within client-rounded limit (balance 20k + 50k <= 100k);
        // even after refresh suppose balance is 50000 (projected === limit on 0dp client while backend saw fractional/concurrent overage).
        return {
          message: makeReturnablePayload({
            invoice: 'EXH00116',
            on_account: {
              enabled: true,
              selectable: true,
              eligible: true,
              is_default_customer: false,
              customer: 'Acme Corp',
              customer_name: 'Acme Corp',
              company: 'Hotel Co',
              currency: 'UGX',
              conversion_rate: 1,
              limit: 100000,
              balance: getCount === 1 ? 20000 : 50000,
              available: getCount === 1 ? 80000 : 50000,
              credit_hold: false,
              overdue_blocked: false,
              disabled: false,
              reason_code: null,
              reason: null,
            },
          }),
        };
      }
      if (method === 'ury.ury_pos.override.list_reasons') {
        const priv = String(params?.privilege || '');
        if (priv === 'on_account_over_limit') {
          return {
            message: [{ code: 'VIP-CREDIT', description: 'Approved corporate credit', requires_note: 0, applies_to: ['on_account_over_limit'] }],
          };
        }
        return {
          message: [{ code: 'REOPEN-TENDER', description: 'Wrong payment method', requires_note: 0, applies_to: ['adjust_closed_check'] }],
        };
      }
      if (method === 'ury.ury_pos.override.list_approvers') {
        return { message: [{ user: 'mgr@example.com', full_name: 'Alice Manager' }] };
      }
      if (method === 'ury.ury_pos.override.privilege_policy') {
        return { message: { privilege: params?.privilege, may_perform: false, requires_reason: false } };
      }
      return { message: [] };
    });

    vi.spyOn(call, 'post').mockImplementation(async (method: string, payload?: unknown) => {
      const body = (payload || {}) as Record<string, unknown>;
      if (method === 'ury.ury_pos.override.authorise') {
        return {
          message: {
            token: 'tok-credit-server-1',
            approver: 'mgr@example.com',
            approver_name: 'Alice Manager',
            expires_in: 120,
          },
        };
      }
      if (method === 'ury.ury_pos.void_return_reopen.adjust_closed_check') {
        adjustCalls.push(body);
        if (!body.on_account_approval) {
          throw new Error('[POS-CREDIT-004] The charge exceeds the available credit. [POS-AUTH-REQUIRED]');
        }
        return {
          message: {
            action: 'adjust_closed_check',
            original_invoice: 'EXH00116',
            reversal_return: 'EXH00117',
            replacement_invoice: 'EXH00118',
            approver: 'mgr@example.com',
            credit_and_rebill: false,
          },
        };
      }
      return { message: null };
    });

    const onCompleted = vi.fn();
    render(
      <ReopenAdjustCheckDialog
        open
        bill={makeBill({ name: 'EXH00116' })}
        onCompleted={onCompleted}
        onClose={vi.fn()}
      />,
    );

    const tenderSelect = (await screen.findByLabelText(/replacement payment method/i)) as HTMLSelectElement;
    const oaOpt = (await screen.findByRole('option', { name: 'On Account' })) as HTMLOptionElement;
    fireEvent.change(tenderSelect, { target: { value: oaOpt.value } });
    fireEvent.change(await screen.findByLabelText(/^reason$/i), { target: { value: 'REOPEN-TENDER' } });

    const submitBtn = screen.getByRole('button', { name: /apply adjustment/i }) as HTMLButtonElement;
    expect(submitBtn.disabled).toBe(false);
    fireEvent.click(submitBtn);

    // Server returns CREDIT-004 -> UI MUST reveal the on_account_over_limit modal immediately (never stuck!)
    await screen.findByRole('button', { name: '4' });
    // Even if user closes modal, the "Request credit limit override" button remains visible
    const cancelBtns = screen.getAllByRole('button', { name: /^cancel$/i });
    fireEvent.click(cancelBtns.at(-1)!);
    const reqBtn = await screen.findByRole('button', { name: /request credit limit override/i });
    fireEvent.click(reqBtn);

    await screen.findByRole('button', { name: '4' });
    fireEvent.change(screen.getAllByRole('combobox').at(-1)!, { target: { value: 'VIP-CREDIT' } });
    for (const d of ['4', '3', '2', '1']) {
      fireEvent.click(screen.getByRole('button', { name: d }));
    }
    fireEvent.click(screen.getByRole('button', { name: /approve/i }));

    await waitFor(() => expect(submitBtn.disabled).toBe(false));
    fireEvent.click(submitBtn);
    await waitFor(() => expect(onCompleted).toHaveBeenCalledTimes(1));
    expect(adjustCalls.at(-1)).toEqual(
      expect.objectContaining({
        invoice_id: 'EXH00116',
        on_account: 1,
        on_account_approval: 'tok-credit-server-1',
      }),
    );
  });

  it('flags sub-unit FX overage on 0dp account currency instead of tolerating +0.5 (R2 P2-2b)', async () => {
    vi.spyOn(call, 'get').mockImplementation(async (method: string) => {
      if (method === 'ury.ury_pos.void_return_reopen.get_returnable_check') {
        return {
          message: makeReturnablePayload({
            invoice: 'EXH00119',
            currency: 'USD',
            precision: 2,
            conversion_rate: 3650.04,
            grand_total: 10,
            net_paid_amount: 10,
            remaining_refundable_amount: 10,
            original_payments: [{ mode_of_payment: 'Cash', amount: 10 }],
            adjust_modes: [{ mode: 'Cash', kind: 'cash', reason: null, currency: 'USD' }],
            on_account: {
              enabled: true,
              selectable: true,
              eligible: true,
              is_default_customer: false,
              customer: 'Acme Corp',
              customer_name: 'Acme Corp',
              company: 'Hotel Co',
              currency: 'UGX',
              conversion_rate: 3650.04,
              limit: 36500,
              balance: 0,
              available: 36500,
              credit_hold: false,
              overdue_blocked: false,
              disabled: false,
              reason_code: null,
              reason: null,
            },
          }),
        };
      }
      if (method === 'ury.ury_pos.override.list_reasons') {
        return {
          message: [{ code: 'REOPEN-TENDER', description: 'Wrong payment method', requires_note: 0, applies_to: ['adjust_closed_check'] }],
        };
      }
      return { message: [] };
    });

    render(
      <ReopenAdjustCheckDialog
        open
        bill={makeBill({
          name: 'EXH00119',
          currency: 'USD',
          conversion_rate: 3650.04,
          grand_total: 10,
          rounded_total: 10,
          payments: [{ mode_of_payment: 'Cash', amount: 10 }],
        })}
        onCompleted={vi.fn()}
        onClose={vi.fn()}
      />,
    );

    const tenderSelect = (await screen.findByLabelText(/replacement payment method/i)) as HTMLSelectElement;
    const oaOpt = (await screen.findByRole('option', { name: 'On Account' })) as HTMLOptionElement;
    fireEvent.change(tenderSelect, { target: { value: oaOpt.value } });
    fireEvent.change(await screen.findByLabelText(/^reason$/i), { target: { value: 'REOPEN-TENDER' } });

    // Backend checks flt(36500.4, eff_prec=2) > flt(36500.0, 2) -> over_limit=True
    expect(screen.getByRole('button', { name: /request credit limit override/i })).toBeInTheDocument();
    expect((screen.getByRole('button', { name: /apply adjustment/i }) as HTMLButtonElement).disabled).toBe(true);
  });

  it('clears the previous error banner when switching between Adjust and Reopen tabs (R2 P3)', async () => {
    vi.spyOn(call, 'get').mockImplementation(async (method: string) => {
      if (method === 'ury.ury_pos.void_return_reopen.get_returnable_check') {
        return { message: makeReturnablePayload() };
      }
      if (method === 'ury.ury_pos.override.list_reasons') {
        return {
          message: [
            { code: 'REOPEN-TENDER', description: 'Wrong payment method', requires_note: 0, applies_to: ['adjust_closed_check', 'reopen_check'] },
          ],
        };
      }
      return { message: [] };
    });

    vi.spyOn(call, 'post').mockRejectedValue(new Error('Simulated adjust error'));

    render(
      <ReopenAdjustCheckDialog
        open
        bill={makeBill()}
        onCompleted={vi.fn()}
        onClose={vi.fn()}
      />,
    );

    fireEvent.change(await screen.findByLabelText(/^reason$/i), { target: { value: 'REOPEN-TENDER' } });
    fireEvent.click(screen.getByRole('button', { name: /apply adjustment/i }));

    expect(await screen.findByText(/Simulated adjust error/i)).toBeInTheDocument();

    // Switching to Reopen tab clears the error banner
    fireEvent.click(screen.getByRole('tab', { name: /reopen check/i }));
    await waitFor(() => expect(screen.queryByText(/Simulated adjust error/i)).toBeNull());

    // Triggering an error on Reopen tab and switching back to Adjust tab also clears it
    fireEvent.change(await screen.findByLabelText(/^reason$/i), { target: { value: 'REOPEN-TENDER' } });
    fireEvent.click(screen.getByRole('button', { name: /reopen check/i }));
    expect(await screen.findByText(/Simulated adjust error/i)).toBeInTheDocument();

    fireEvent.click(screen.getByRole('tab', { name: /adjust tender/i }));
    await waitFor(() => expect(screen.queryByText(/Simulated adjust error/i)).toBeNull());
  });
});
