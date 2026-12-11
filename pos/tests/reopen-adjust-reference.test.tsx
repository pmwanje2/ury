import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { call } from '@ury/core';
import { initI18n } from '../src/i18n';
import ReopenAdjustCheckDialog from '../src/components/ReopenAdjustCheckDialog';

beforeEach(async () => {
  document.cookie = 'user_id=cashier%40example.com; Path=/';
  await initI18n('en');
});

afterEach(() => {
  vi.restoreAllMocks();
});

describe('ReopenAdjustCheckDialog inline Reference capture (U-TENDER-RC-1)', () => {
  it('renders inline Reference number & Reference date (defaulting to today), gates submit, and posts reference fields', async () => {
    vi.spyOn(call, 'get').mockImplementation(async (method: string) => {
      if (method === 'ury.ury_pos.void_return_reopen.get_returnable_check') {
        return {
          message: {
            invoice: 'POS-REF-UI-1',
            pos_profile: 'Till A',
            branch: 'Branch A',
            customer: 'Walk-in',
            currency: 'UGX',
            precision: 0,
            grand_total: 42000,
            discount_amount: 0,
            total_taxes_and_charges: 0,
            charged_tip: 0,
            net_paid_amount: 42000,
            already_refunded_amount: 0,
            remaining_refundable_amount: 42000,
            original_payments: [{ mode_of_payment: 'Cash', amount: 42000 }],
            available_modes: ['Cash', 'Card'],
            adjust_modes: [
              { mode: 'Cash', kind: 'cash', reason: null, currency: 'UGX' },
              {
                mode: 'Card',
                kind: 'reference',
                reason: null,
                currency: 'UGX',
                reference_label: null,
                reference_date_required: true,
              },
            ],
            is_room_charge: false,
            room_number: null,
            room_charge: null,
            room_lookup_method: null,
            is_fiscalised: false,
            items: [],
            reasons: [],
          },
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

    const postSpy = vi.spyOn(call, 'post').mockResolvedValue({
      message: {
        action: 'adjust_closed_check',
        original_invoice: 'POS-REF-UI-1',
        reversal_return: 'POS-REV-REF-1',
        replacement_invoice: 'POS-REP-REF-1',
        approver: 'mgr@example.com',
        credit_and_rebill: false,
      },
    });

    const onCompleted = vi.fn();
    render(
      <ReopenAdjustCheckDialog
        open
        bill={{
          name: 'POS-REF-UI-1',
          pos_profile: 'Till A',
          currency: 'UGX',
          grand_total: 42000,
          rounded_total: 42000,
          items: [{ item_name: 'Pizza', qty: 1, amount: 42000 }],
          payments: [{ mode_of_payment: 'Cash', amount: 42000 }],
        }}
        onCompleted={onCompleted}
        onClose={vi.fn()}
      />,
    );

    const tenderSelect = await screen.findByLabelText(/replacement payment method/i);
    await waitFor(() => expect(screen.getByRole('option', { name: 'Card' })).toBeInTheDocument());
    fireEvent.change(tenderSelect, { target: { value: 'Card' } });
    fireEvent.change(await screen.findByLabelText(/^reason$/i), { target: { value: 'REOPEN-TENDER' } });

    const refNoInput = screen.getByLabelText('Reference number') as HTMLInputElement;
    const refDateInput = screen.getByLabelText('Reference date') as HTMLInputElement;
    expect(refDateInput.value).toMatch(/^\d{4}-\d{2}-\d{2}$/);

    const submitBtn = screen.getByRole('button', { name: /apply adjustment/i }) as HTMLButtonElement;
    expect(submitBtn.disabled).toBe(true);

    fireEvent.change(refNoInput, { target: { value: 'AUTH-8842' } });
    expect(submitBtn.disabled).toBe(false);

    fireEvent.click(submitBtn);
    await waitFor(() => expect(onCompleted).toHaveBeenCalledTimes(1));
    expect(postSpy).toHaveBeenCalledWith(
      'ury.ury_pos.void_return_reopen.adjust_closed_check',
      expect.objectContaining({
        invoice_id: 'POS-REF-UI-1',
        payments: [{ mode_of_payment: 'Card', amount: 42000 }],
        reference_no: 'AUTH-8842',
        reference_date: refDateInput.value,
      }),
    );
  });

  it('R1 P3-1: validates reference_pattern client-side before enabling submit', async () => {
    vi.spyOn(call, 'get').mockImplementation(async (method: string) => {
      if (method === 'ury.ury_pos.void_return_reopen.get_returnable_check') {
        return {
          message: {
            invoice: 'POS-REF-PAT-1',
            pos_profile: 'Till A',
            branch: 'Branch A',
            customer: 'Walk-in',
            currency: 'UGX',
            precision: 0,
            grand_total: 42000,
            discount_amount: 0,
            total_taxes_and_charges: 0,
            charged_tip: 0,
            net_paid_amount: 42000,
            already_refunded_amount: 0,
            remaining_refundable_amount: 42000,
            original_payments: [{ mode_of_payment: 'Cash', amount: 42000 }],
            available_modes: ['Cash', 'Card'],
            adjust_modes: [
              { mode: 'Cash', kind: 'cash', reason: null, currency: 'UGX' },
              {
                mode: 'Card',
                kind: 'reference',
                reason: null,
                currency: 'UGX',
                reference_label: 'Auth Code',
                reference_pattern: '^[0-9]{6}$',
                reference_date_required: false,
              },
            ],
            is_room_charge: false,
            room_number: null,
            room_charge: null,
            room_lookup_method: null,
            is_fiscalised: false,
            items: [],
            reasons: [],
          },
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

    render(
      <ReopenAdjustCheckDialog
        open
        bill={{
          name: 'POS-REF-PAT-1',
          pos_profile: 'Till A',
          currency: 'UGX',
          grand_total: 42000,
          rounded_total: 42000,
          items: [{ item_name: 'Pizza', qty: 1, amount: 42000 }],
          payments: [{ mode_of_payment: 'Cash', amount: 42000 }],
        }}
        onCompleted={vi.fn()}
        onClose={vi.fn()}
      />,
    );

    const tenderSelect = await screen.findByLabelText(/replacement payment method/i);
    await waitFor(() => expect(screen.getByRole('option', { name: 'Card' })).toBeInTheDocument());
    fireEvent.change(tenderSelect, { target: { value: 'Card' } });
    fireEvent.change(await screen.findByLabelText(/^reason$/i), { target: { value: 'REOPEN-TENDER' } });

    const refNoInput = screen.getByLabelText('Auth Code') as HTMLInputElement;
    const submitBtn = screen.getByRole('button', { name: /apply adjustment/i }) as HTMLButtonElement;

    fireEvent.change(refNoInput, { target: { value: 'ABC' } });
    expect(submitBtn.disabled).toBe(true);

    fireEvent.change(refNoInput, { target: { value: '123456' } });
    expect(submitBtn.disabled).toBe(false);
  });
});
