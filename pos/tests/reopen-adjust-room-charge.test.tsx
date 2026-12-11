import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { call } from '@ury/core';
import { initI18n } from '../src/i18n';
import ReopenAdjustCheckDialog from '../src/components/ReopenAdjustCheckDialog';
import ReturnCheckDialog from '../src/components/ReturnCheckDialog';

const LOOKUP_METHOD = 'hospitality_kamra.room_charge_lookup';

function makeBill(overrides: Record<string, unknown> = {}) {
  return {
    name: 'POS-CASH-1',
    pos_profile: 'Till A',
    currency: 'UGX',
    grand_total: 38000,
    rounded_total: 38000,
    items: [{ item_name: 'Club Sandwich', qty: 1, amount: 38000 }],
    payments: [{ mode_of_payment: 'Cash', amount: 38000 }],
    ...overrides,
  };
}

function makeReturnablePayload(overrides: Record<string, unknown> = {}) {
  return {
    invoice: 'POS-CASH-1',
    pos_profile: 'Till A',
    branch: 'Branch A',
    customer: 'Walk-in',
    currency: 'UGX',
    precision: 0,
    grand_total: 38000,
    discount_amount: 0,
    total_taxes_and_charges: 0,
    charged_tip: 0,
    net_paid_amount: 38000,
    already_refunded_amount: 0,
    remaining_refundable_amount: 38000,
    original_payments: [{ mode_of_payment: 'Cash', amount: 38000 }],
    available_modes: ['Cash', 'Card', 'Room Charge'],
    adjust_modes: [
      { mode: 'Cash', kind: 'cash', reason: null, currency: 'UGX' },
      { mode: 'Card', kind: 'cash', reason: null, currency: 'UGX' },
      { mode: 'Room Charge', kind: 'room_charge', reason: null, currency: 'UGX' },
    ],
    is_room_charge: false,
    room_number: null,
    room_charge: null,
    room_lookup_method: LOOKUP_METHOD,
    is_fiscalised: false,
    items: [
      {
        item_row_name: 'ROW-1',
        item_code: 'SANDWICH',
        item_name: 'Club Sandwich',
        sold_qty: 1,
        returned_qty: 0,
        remaining_qty: 1,
        rate: 38000,
        amount: 38000,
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

describe('ReopenAdjustCheckDialog inline Room Charge flow (U-TENDER-RC-1)', () => {
  it('shows inline RoomChargePanel, gates submit until verified, and posts room_number + room_charge_stay', async () => {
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
      if (method === LOOKUP_METHOD) {
        return {
          message: {
            ok: true,
            posting_allowed: true,
            room_number: '107',
            reservation: 'RES-107',
            guest_name: 'Jane Doe',
            currency: 'UGX',
          },
        };
      }
      return { message: [] };
    });

    const postSpy = vi.spyOn(call, 'post').mockResolvedValue({
      message: {
        action: 'adjust_closed_check',
        original_invoice: 'POS-CASH-1',
        reversal_return: 'POS-REV-1',
        replacement_invoice: 'POS-REP-1',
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

    const tenderSelect = await screen.findByLabelText(/replacement payment method/i);
    await waitFor(() => expect(screen.getByRole('option', { name: 'Room Charge' })).toBeInTheDocument());
    fireEvent.change(tenderSelect, { target: { value: 'Room Charge' } });
    fireEvent.change(await screen.findByLabelText(/^reason$/i), { target: { value: 'REOPEN-TENDER' } });

    expect(screen.getByText('Charge to room')).toBeInTheDocument();
    const roomInput = screen.getByLabelText('Room or guest surname') as HTMLInputElement;
    expect(screen.getByText('Check the room before you submit.')).toBeInTheDocument();

    const submitBtn = screen.getByRole('button', { name: /apply adjustment/i }) as HTMLButtonElement;
    expect(submitBtn.disabled).toBe(true);

    fireEvent.change(roomInput, { target: { value: '107' } });
    expect(submitBtn.disabled).toBe(true);

    fireEvent.click(screen.getByRole('button', { name: 'Check room' }));
    expect(await screen.findByText('Charge to Jane Doe · Room 107')).toBeInTheDocument();
    expect(submitBtn.disabled).toBe(false);

    fireEvent.click(submitBtn);
    await waitFor(() => expect(onCompleted).toHaveBeenCalledTimes(1));
    expect(postSpy).toHaveBeenCalledWith(
      'ury.ury_pos.void_return_reopen.adjust_closed_check',
      expect.objectContaining({
        invoice_id: 'POS-CASH-1',
        payments: [{ mode_of_payment: 'Room Charge', amount: 38000 }],
        room_number: '107',
        room_charge_stay: 'RES-107',
      }),
    );
  });

  it('renders a sharer radio picker for shared rooms and sends the chosen stay', async () => {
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
      if (method === LOOKUP_METHOD) {
        return {
          message: {
            matches: [
              { room_number: '108', reservation: 'RES-108-B', guest_name: 'Guest B', posting_allowed: true },
              { room_number: '108', reservation: 'RES-108-C', guest_name: 'Guest C', posting_allowed: true },
            ],
          },
        };
      }
      return { message: [] };
    });

    const postSpy = vi.spyOn(call, 'post').mockResolvedValue({
      message: {
        action: 'adjust_closed_check',
        original_invoice: 'POS-CASH-1',
        reversal_return: 'POS-REV-2',
        replacement_invoice: 'POS-REP-2',
        approver: 'mgr@example.com',
        credit_and_rebill: false,
      },
    });

    const onCompleted = vi.fn();
    render(<ReopenAdjustCheckDialog open bill={makeBill()} onCompleted={onCompleted} onClose={vi.fn()} />);

    const tenderSelect = await screen.findByLabelText(/replacement payment method/i);
    await waitFor(() => expect(screen.getByRole('option', { name: 'Room Charge' })).toBeInTheDocument());
    fireEvent.change(tenderSelect, { target: { value: 'Room Charge' } });
    fireEvent.change(await screen.findByLabelText(/^reason$/i), { target: { value: 'REOPEN-TENDER' } });

    fireEvent.change(screen.getByLabelText('Room or guest surname'), { target: { value: '108' } });
    fireEvent.click(screen.getByRole('button', { name: 'Check room' }));

    expect(await screen.findByText('Choose the guest who signs')).toBeInTheDocument();
    const submitBtn = screen.getByRole('button', { name: /apply adjustment/i }) as HTMLButtonElement;
    expect(submitBtn.disabled).toBe(true);

    const radios = screen.getAllByRole('radio');
    expect(radios).toHaveLength(2);
    const guestCRadio = screen.getByRole('radio', { name: /Guest C/i });
    fireEvent.click(guestCRadio);

    expect(await screen.findByText('Charge to Guest C · Room 108')).toBeInTheDocument();
    expect(submitBtn.disabled).toBe(false);

    fireEvent.click(submitBtn);
    await waitFor(() => expect(onCompleted).toHaveBeenCalledTimes(1));
    expect(postSpy).toHaveBeenCalledWith(
      'ury.ury_pos.void_return_reopen.adjust_closed_check',
      expect.objectContaining({
        room_number: '108',
        room_charge_stay: 'RES-108-C',
      }),
    );
  });

  it('requires room_charge_over_limit PIN bound to orig.name before submit and forwards approval fields', async () => {
    vi.spyOn(call, 'get').mockImplementation(async (method: string, params?: unknown) => {
      const q = (params || {}) as Record<string, unknown>;
      if (method === 'ury.ury_pos.void_return_reopen.get_returnable_check') {
        return { message: makeReturnablePayload() };
      }
      if (method === 'ury.ury_pos.override.list_reasons') {
        if (q.privilege === 'room_charge_over_limit') {
          return {
            message: [{ code: 'RC-VIP', description: 'VIP guest', requires_note: 0, applies_to: ['room_charge_over_limit'] }],
          };
        }
        return {
          message: [
            { code: 'REOPEN-TENDER', description: 'Wrong payment method', requires_note: 0, applies_to: ['adjust_closed_check'] },
          ],
        };
      }
      if (method === 'ury.ury_pos.override.list_approvers') {
        return { message: [{ user: 'mgr@example.com', full_name: 'Alice Manager' }] };
      }
      if (method === 'ury.ury_pos.override.privilege_policy') {
        return { message: { privilege: String(q.privilege || ''), label: 'Override', may_perform: false, requires_reason: true } };
      }
      if (method === LOOKUP_METHOD) {
        return {
          message: {
            ok: true,
            posting_allowed: false,
            override_required: true,
            room_number: '107',
            reservation: 'RES-107',
            guest_name: 'Jane Doe',
            currency: 'UGX',
            charge_amount: 38000,
            reason: 'Charge exceeds room credit limit.',
          },
        };
      }
      return { message: [] };
    });

    const postSpy = vi.spyOn(call, 'post').mockImplementation(async (method: string, payload?: unknown) => {
      const body = (payload || {}) as Record<string, unknown>;
      if (method === 'ury.ury_pos.override.authorise') {
        return {
          message: {
            token: body.privilege === 'room_charge_over_limit' ? 'tok-rc-over-1' : 'tok-adj-1',
            approver: 'mgr@example.com',
            approver_name: 'Alice Manager',
            expires_in: 120,
          },
        };
      }
      if (method === 'ury.ury_pos.void_return_reopen.adjust_closed_check') {
        if (!body.approval_token) {
          throw new Error('Manager approval required. [POS-AUTH-REQUIRED]');
        }
        return {
          message: {
            action: 'adjust_closed_check',
            original_invoice: 'POS-CASH-1',
            reversal_return: 'POS-REV-3',
            replacement_invoice: 'POS-REP-3',
            approver: 'mgr@example.com',
            credit_and_rebill: false,
          },
        };
      }
      return { message: null };
    });

    const onCompleted = vi.fn();
    render(<ReopenAdjustCheckDialog open bill={makeBill()} onCompleted={onCompleted} onClose={vi.fn()} />);

    const tenderSelect = await screen.findByLabelText(/replacement payment method/i);
    await waitFor(() => expect(screen.getByRole('option', { name: 'Room Charge' })).toBeInTheDocument());
    fireEvent.change(tenderSelect, { target: { value: 'Room Charge' } });
    fireEvent.change(await screen.findByLabelText(/^reason$/i), { target: { value: 'REOPEN-TENDER' } });

    fireEvent.change(screen.getByLabelText('Room or guest surname'), { target: { value: '107' } });
    fireEvent.click(screen.getByRole('button', { name: 'Check room' }));

    const requestOverrideBtn = await screen.findByRole('button', { name: /request manager approval/i });
    const submitBtn = screen.getByRole('button', { name: /apply adjustment/i }) as HTMLButtonElement;
    expect(submitBtn.disabled).toBe(true);

    // 1) Approve room_charge_over_limit bound to orig.name = 'POS-CASH-1'
    fireEvent.click(requestOverrideBtn);
    await screen.findByText(/Alice Manager/);
    const approvalReason = document.getElementById('manager-approval-reason') as HTMLSelectElement;
    expect(approvalReason).not.toBeNull();
    fireEvent.change(approvalReason, { target: { value: 'RC-VIP' } });
    for (const d of ['7', '4', '1', '2']) {
      fireEvent.click(screen.getByRole('button', { name: d }));
    }
    fireEvent.click(screen.getByRole('button', { name: /approve/i }));

    await waitFor(() =>
      expect(postSpy).toHaveBeenCalledWith(
        'ury.ury_pos.override.authorise',
        expect.objectContaining({
          privilege: 'room_charge_over_limit',
          reference_doctype: 'POS Invoice',
          reference_name: 'POS-CASH-1',
          claim: expect.objectContaining({
            reservation: 'RES-107',
            room: '107',
            amount: 38000,
            currency: 'UGX',
            reason: 'VIP guest',
          }),
        }),
      ),
    );

    await waitFor(() => expect(submitBtn.disabled).toBe(false));

    // 2) Submit adjust_closed_check -> prompts adjust_closed_check approval whose claim includes room_number & stay
    fireEvent.click(submitBtn);
    await screen.findByText(/Alice Manager/);
    for (const d of ['7', '4', '1', '2']) {
      fireEvent.click(screen.getByRole('button', { name: d }));
    }
    fireEvent.click(screen.getByRole('button', { name: /approve/i }));

    await waitFor(() => expect(onCompleted).toHaveBeenCalledTimes(1));
    expect(postSpy).toHaveBeenCalledWith(
      'ury.ury_pos.override.authorise',
      expect.objectContaining({
        privilege: 'adjust_closed_check',
        reference_name: 'POS-CASH-1',
        claim: expect.objectContaining({
          original_invoice: 'POS-CASH-1',
          room_number: '107',
          room_charge_stay: 'RES-107',
        }),
      }),
    );
    expect(postSpy).toHaveBeenCalledWith(
      'ury.ury_pos.void_return_reopen.adjust_closed_check',
      expect.objectContaining({
        invoice_id: 'POS-CASH-1',
        approval_token: 'tok-adj-1',
        room_number: '107',
        room_charge_stay: 'RES-107',
        room_charge_approval: 'tok-rc-over-1',
        room_charge_reason: 'VIP guest',
      }),
    );
  });

  it('prefills room and stay when original check was Room Charge and shows stay guest name in ReturnCheckDialog', async () => {
    vi.spyOn(call, 'get').mockImplementation(async (method: string) => {
      if (method === 'ury.ury_pos.void_return_reopen.get_returnable_check') {
        return {
          message: makeReturnablePayload({
            invoice: 'POS-RC-1',
            original_payments: [{ mode_of_payment: 'Room Charge', amount: 38000 }],
            is_room_charge: true,
            room_number: '107',
            room_charge: { room_number: '107', stay: 'RES-107', guest_name: 'Jane Doe' },
          }),
        };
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

    const { unmount } = render(
      <ReopenAdjustCheckDialog
        open
        bill={makeBill({
          name: 'POS-RC-1',
          room_number: '107',
          payments: [{ mode_of_payment: 'Room Charge', amount: 38000 }],
        })}
        onCompleted={vi.fn()}
        onClose={vi.fn()}
      />,
    );

    const roomInput = (await screen.findByLabelText('Room or guest surname')) as HTMLInputElement;
    await waitFor(() => expect(roomInput.value).toBe('107'));
    expect(screen.getByText('Charge to Jane Doe · Room 107')).toBeInTheDocument();

    unmount();

    // Additive ReturnCheckDialog notice shows the stay's guest name when room_charge.stay is present (§5.7)
    render(<ReturnCheckDialog open invoiceId="POS-RC-1" onCompleted={vi.fn()} onClose={vi.fn()} />);
    expect(await screen.findByText(/Room 107 folio charge.*Jane Doe/)).toBeInTheDocument();
  });

  it('R1 P1-1a: changing tip invalidates stale roomCheck and forces re-check for the new adjustedTotal', async () => {
    const VERIFY_METHOD = 'hospitality_kamra.verify_room_charge';
    let checkedAmounts: number[] = [];
    vi.spyOn(call, 'get').mockImplementation(async (method: string, params?: unknown) => {
      const q = (params || {}) as Record<string, unknown>;
      if (method === 'ury.ury_pos.void_return_reopen.get_returnable_check') {
        return { message: makeReturnablePayload({ room_lookup_method: VERIFY_METHOD }) };
      }
      if (method === 'ury.ury_pos.override.list_reasons') {
        return {
          message: [
            { code: 'REOPEN-TENDER', description: 'Wrong payment method', requires_note: 0, applies_to: ['adjust_closed_check'] },
          ],
        };
      }
      if (method === VERIFY_METHOD) {
        checkedAmounts.push(Number(q.amount || 0));
        return {
          message: {
            ok: true,
            posting_allowed: false,
            override_required: true,
            room_number: '107',
            reservation: 'RES-107',
            guest_name: 'Jane Doe',
            currency: 'UGX',
            charge_amount: Number(q.amount || 38000),
            reason: 'Charge exceeds room credit limit.',
          },
        };
      }
      return { message: [] };
    });

    render(<ReopenAdjustCheckDialog open bill={makeBill()} onCompleted={vi.fn()} onClose={vi.fn()} />);
    const tenderSelect = await screen.findByLabelText(/replacement payment method/i);
    await waitFor(() => expect(screen.getByRole('option', { name: 'Room Charge' })).toBeInTheDocument());
    fireEvent.change(tenderSelect, { target: { value: 'Room Charge' } });
    fireEvent.change(await screen.findByLabelText(/^reason$/i), { target: { value: 'REOPEN-TENDER' } });

    fireEvent.change(screen.getByLabelText('Room or guest surname'), { target: { value: '107' } });
    fireEvent.click(screen.getByRole('button', { name: 'Check room' }));
    expect(await screen.findByRole('button', { name: /request manager approval/i })).toBeInTheDocument();
    expect(checkedAmounts).toEqual([38000]);

    // Increase tip -> roomCheck must invalidate (no stale 38000 override_required state)
    const tipInput = screen.getByLabelText(/tip amount/i) as HTMLInputElement;
    fireEvent.change(tipInput, { target: { value: '2000' } });
    await waitFor(() => expect(screen.getByText('Check the room before you submit.')).toBeInTheDocument());
    expect(screen.queryByRole('button', { name: /request manager approval/i })).not.toBeInTheDocument();
    expect((screen.getByLabelText('Room or guest surname') as HTMLInputElement).value).toBe('107');

    // Re-checking room verifies the updated 40000 total
    fireEvent.click(screen.getByRole('button', { name: 'Check room' }));
    expect(await screen.findByRole('button', { name: /request manager approval/i })).toBeInTheDocument();
    expect(checkedAmounts).toEqual([38000, 40000]);
  });

  it('R1 P1-1b: KMR-RC-005 [POS-AUTH-REQUIRED] on submit never misroutes to adjust_closed_check approval', async () => {
    const getSpy = vi.spyOn(call, 'get').mockImplementation(async (method: string) => {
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
      if (method === LOOKUP_METHOD) {
        return {
          message: {
            ok: true,
            posting_allowed: true,
            room_number: '107',
            reservation: 'RES-107',
            guest_name: 'Jane Doe',
            currency: 'UGX',
          },
        };
      }
      return { message: [] };
    });

    vi.spyOn(call, 'post').mockRejectedValue(
      new Error('Charge exceeds room credit limit. [KMR-RC-005] [POS-AUTH-REQUIRED]'),
    );

    render(<ReopenAdjustCheckDialog open bill={makeBill()} onCompleted={vi.fn()} onClose={vi.fn()} />);
    const tenderSelect = await screen.findByLabelText(/replacement payment method/i);
    await waitFor(() => expect(screen.getByRole('option', { name: 'Room Charge' })).toBeInTheDocument());
    fireEvent.change(tenderSelect, { target: { value: 'Room Charge' } });
    fireEvent.change(await screen.findByLabelText(/^reason$/i), { target: { value: 'REOPEN-TENDER' } });
    fireEvent.change(screen.getByLabelText('Room or guest surname'), { target: { value: '107' } });
    fireEvent.click(screen.getByRole('button', { name: 'Check room' }));
    expect(await screen.findByText('Charge to Jane Doe · Room 107')).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: /apply adjustment/i }));

    expect(await screen.findByText(/Charge exceeds room credit limit/i)).toBeInTheDocument();
    expect(getSpy).not.toHaveBeenCalledWith(
      'ury.ury_pos.override.list_approvers',
      expect.objectContaining({ privilege: 'adjust_closed_check' }),
    );
  });

  it('R1 P3-2: FX room folio without charge_amount falls back to conversion_rate in room_charge_over_limit claim', async () => {
    vi.spyOn(call, 'get').mockImplementation(async (method: string, params?: unknown) => {
      const q = (params || {}) as Record<string, unknown>;
      if (method === 'ury.ury_pos.void_return_reopen.get_returnable_check') {
        return { message: makeReturnablePayload({ currency: 'UGX', precision: 0 }) };
      }
      if (method === 'ury.ury_pos.override.list_reasons') {
        if (q.privilege === 'room_charge_over_limit') {
          return { message: [{ code: 'RC-VIP', description: 'VIP guest', requires_note: 0, applies_to: ['room_charge_over_limit'] }] };
        }
        return { message: [{ code: 'REOPEN-TENDER', description: 'Wrong payment method', requires_note: 0, applies_to: ['adjust_closed_check'] }] };
      }
      if (method === 'ury.ury_pos.override.list_approvers') {
        return { message: [{ user: 'mgr@example.com', full_name: 'Alice Manager' }] };
      }
      if (method === 'ury.ury_pos.override.privilege_policy') {
        return { message: { privilege: String(q.privilege || ''), label: 'Override', may_perform: false, requires_reason: true } };
      }
      if (method === LOOKUP_METHOD) {
        return {
          message: {
            ok: true,
            posting_allowed: false,
            override_required: true,
            room_number: '107',
            reservation: 'RES-107',
            guest_name: 'Jane Doe',
            currency: 'USD',
            charge_amount: null,
            reason: 'Charge exceeds room credit limit.',
          },
        };
      }
      return { message: [] };
    });

    const postSpy = vi.spyOn(call, 'post').mockResolvedValue({
      message: { token: 'tok-fx-rc', approver: 'mgr@example.com', approver_name: 'Alice Manager', expires_in: 120 },
    });

    render(
      <ReopenAdjustCheckDialog
        open
        bill={makeBill({ conversion_rate: 0.00027 })}
        onCompleted={vi.fn()}
        onClose={vi.fn()}
      />,
    );
    const tenderSelect = await screen.findByLabelText(/replacement payment method/i);
    await waitFor(() => expect(screen.getByRole('option', { name: 'Room Charge' })).toBeInTheDocument());
    fireEvent.change(tenderSelect, { target: { value: 'Room Charge' } });
    fireEvent.change(await screen.findByLabelText(/^reason$/i), { target: { value: 'REOPEN-TENDER' } });
    fireEvent.change(screen.getByLabelText('Room or guest surname'), { target: { value: '107' } });
    fireEvent.click(screen.getByRole('button', { name: 'Check room' }));

    fireEvent.click(await screen.findByRole('button', { name: /request manager approval/i }));
    await screen.findByText(/Alice Manager/);
    const approvalReason = document.getElementById('manager-approval-reason') as HTMLSelectElement;
    fireEvent.change(approvalReason, { target: { value: 'RC-VIP' } });
    for (const d of ['7', '4', '1', '2']) {
      fireEvent.click(screen.getByRole('button', { name: d }));
    }
    fireEvent.click(screen.getByRole('button', { name: /approve/i }));

    await waitFor(() =>
      expect(postSpy).toHaveBeenCalledWith(
        'ury.ury_pos.override.authorise',
        expect.objectContaining({
          privilege: 'room_charge_over_limit',
          claim: expect.objectContaining({
            amount: 10.26,
            currency: 'USD',
          }),
        }),
      ),
    );
  });
});
