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

describe('ReopenAdjustCheckDialog reopen_only mode routing (U-TENDER-RC-1)', () => {
  it('disables reopen_only options, displays the hint, and switches to Reopen check keeping reason and note', async () => {
    vi.spyOn(call, 'get').mockImplementation(async (method: string) => {
      if (method === 'ury.ury_pos.void_return_reopen.get_returnable_check') {
        return {
          message: {
            invoice: 'POS-RO-1',
            pos_profile: 'Till A',
            branch: 'Branch A',
            customer: 'Walk-in',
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
            available_modes: ['Cash', 'Card', 'Package Allowance', 'Mobile Money', 'USD Cash'],
            adjust_modes: [
              { mode: 'Cash', kind: 'cash', reason: null, currency: 'UGX' },
              { mode: 'Card', kind: 'cash', reason: null, currency: 'UGX' },
              { mode: 'Package Allowance', kind: 'reopen_only', reason: 'package_allowance', currency: 'UGX' },
              { mode: 'Mobile Money', kind: 'reopen_only', reason: 'phone_payment', currency: 'UGX' },
              { mode: 'USD Cash', kind: 'reopen_only', reason: 'fx_tender', currency: 'USD' },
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
            {
              code: 'REOPEN-SPLIT',
              description: 'Guest requested split or correction',
              requires_note: 0,
              applies_to: ['adjust_closed_check', 'reopen_check'],
            },
          ],
        };
      }
      return { message: [] };
    });

    render(
      <ReopenAdjustCheckDialog
        open
        bill={{
          name: 'POS-RO-1',
          pos_profile: 'Till A',
          currency: 'UGX',
          grand_total: 50000,
          rounded_total: 50000,
          items: [{ item_name: 'Steak', qty: 1, amount: 50000 }],
          payments: [{ mode_of_payment: 'Cash', amount: 50000 }],
        }}
        onCompleted={vi.fn()}
        onClose={vi.fn()}
      />,
    );

    const pkgOpt = (await screen.findByRole('option', { name: 'Package Allowance' })) as HTMLOptionElement;
    const phoneOpt = screen.getByRole('option', { name: 'Mobile Money' }) as HTMLOptionElement;
    const fxOpt = screen.getByRole('option', { name: 'USD Cash' }) as HTMLOptionElement;
    const cashOpt = screen.getByRole('option', { name: 'Cash' }) as HTMLOptionElement;
    const cardOpt = screen.getByRole('option', { name: 'Card' }) as HTMLOptionElement;

    expect(pkgOpt.disabled).toBe(true);
    expect(phoneOpt.disabled).toBe(true);
    expect(fxOpt.disabled).toBe(true);
    expect(cashOpt.disabled).toBe(false);
    expect(cardOpt.disabled).toBe(false);

    expect(screen.getByText(/Use Reopen check to settle with/i)).toBeInTheDocument();

    // Select a reason and type a note before switching
    const reasonSelect = (await screen.findByLabelText(/^reason$/i)) as HTMLSelectElement;
    fireEvent.change(reasonSelect, { target: { value: 'REOPEN-SPLIT' } });
    const noteBox = (await screen.findByLabelText(/additional note/i)) as HTMLTextAreaElement;
    fireEvent.change(noteBox, { target: { value: 'Guest wants USD Cash settlement' } });

    // One-click Switch to Reopen check preserves both reason and note
    fireEvent.click(screen.getByRole('button', { name: 'Switch to Reopen check' }));

    const reopenTab = screen.getByRole('tab', { name: 'Reopen check' });
    await waitFor(() => expect(reopenTab).toHaveAttribute('aria-selected', 'true'));

    await waitFor(() => {
      const updatedReason = screen.getByLabelText(/^reason$/i) as HTMLSelectElement;
      const updatedNote = screen.getByLabelText(/additional note/i) as HTMLTextAreaElement;
      expect(updatedReason.value).toBe('REOPEN-SPLIT');
      expect(updatedNote.value).toBe('Guest wants USD Cash settlement');
    });
  });
});
