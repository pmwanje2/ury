import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { call } from '@ury/core';
import { showToast } from '@ury/ui';
import { initI18n } from '../src/i18n';
import en from '../src/i18n/locales/en.json';
import ar from '../src/i18n/locales/ar.json';
import es from '../src/i18n/locales/es.json';
import fr from '../src/i18n/locales/fr.json';
import SettledBills from '../src/pages/SettledBills';
import TipAdjustDialog from '../src/components/TipAdjustDialog';

const settledRoomChargePage = {
  message: {
    rows: [
      {
        name: 'POS-RC-55',
        customer: 'Alice Guest',
        status: 'Paid',
        posting_date: '2026-12-10',
        posting_time: '20:15:00',
        currency: 'UGX',
        restaurant_table: '',
        pos_profile: 'Till A',
        consolidated_invoice: null,
        is_return: 0,
        is_room_charge: true,
        room_number: '107',
        custom_room_charge_stay: 'RES-107',
        grand_total: 38000,
        rounded_total: 38000,
        outstanding_amount: 0,
        total_taxes_and_charges: 0,
        custom_charged_tip: 0,
        waiter: 'waiter@example.com',
        items: [{ name: 'ROW-1', item_code: 'DINNER', item_name: 'Dinner', qty: 1, rate: 38000, amount: 38000 }],
        taxes: [],
        payments: [{ mode_of_payment: 'Room Charge', amount: 38000 }],
      },
    ],
    total_count: 1,
    summary: {
      net_sales: 38000,
      gross_sales: 38000,
      unpaid_total: 0,
      paid_total: 38000,
      total_tax: 0,
      total_checks: 1,
      paid_count: 1,
      unpaid_count: 0,
      room_charge_count: 1,
      complimentary_count: 0,
      returns_count: 0,
      with_voids_count: 0,
      cancelled_count: 0,
      by_currency: {
        UGX: { net_sales: 38000, gross_sales: 38000, unpaid_total: 0, paid_total: 38000, total_tax: 0 },
      },
    },
  },
};

beforeEach(async () => {
  document.cookie = 'user_id=cashier%40example.com; Path=/';
  await initI18n('en');
  vi.spyOn(showToast, 'error').mockImplementation(() => '' as never);
  vi.spyOn(showToast, 'success').mockImplementation(() => '' as never);
});

afterEach(() => {
  vi.restoreAllMocks();
});

describe('SettledBills & TipAdjustDialog Room Charge tip routing (U-TENDER-RC-1)', () => {
  it('opens ReopenAdjustCheckDialog in adjust mode with Room Charge & stay preselected when clicking Tip adjust on a Room Charge row', async () => {
    vi.spyOn(call, 'get').mockImplementation(async (method: string) => {
      if (method === 'ury.ury_pos.api.list_settled_bills') {
        return settledRoomChargePage;
      }
      if (method === 'ury.ury_pos.api.get_closed_check') {
        return { message: settledRoomChargePage.message.rows[0] };
      }
      if (method === 'ury.ury_pos.void_return_reopen.get_returnable_check') {
        return {
          message: {
            invoice: 'POS-RC-55',
            pos_profile: 'Till A',
            branch: 'Branch A',
            customer: 'Alice Guest',
            currency: 'UGX',
            precision: 0,
            grand_total: 38000,
            discount_amount: 0,
            total_taxes_and_charges: 0,
            charged_tip: 0,
            net_paid_amount: 38000,
            already_refunded_amount: 0,
            remaining_refundable_amount: 38000,
            original_payments: [{ mode_of_payment: 'Room Charge', amount: 38000 }],
            available_modes: ['Cash', 'Room Charge'],
            adjust_modes: [
              { mode: 'Cash', kind: 'cash', reason: null, currency: 'UGX' },
              { mode: 'Room Charge', kind: 'room_charge', reason: null, currency: 'UGX' },
            ],
            is_room_charge: true,
            room_number: '107',
            room_charge: { room_number: '107', stay: 'RES-107', guest_name: 'Alice Guest' },
            room_lookup_method: 'hospitality_kamra.room_charge_lookup',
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
      <MemoryRouter>
        <SettledBills />
      </MemoryRouter>,
    );

    const rowBtn = await screen.findByRole('button', { name: /POS-RC-55/ });
    fireEvent.click(rowBtn);

    fireEvent.click(screen.getByRole('button', { name: /adjust tip/i }));

    // Opens ReopenAdjustCheckDialog in adjust mode — NOT TipAdjustDialog
    const dialog = await screen.findByRole('dialog', { name: /reopen or adjust closed check/i });
    expect(dialog).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /save tip/i })).toBeNull();
    expect(screen.getByRole('tab', { name: 'Adjust tender / tip' })).toHaveAttribute('aria-selected', 'true');
    const tenderSelect = screen.getByLabelText(/replacement payment method/i) as HTMLSelectElement;
    await waitFor(() => expect(tenderSelect.value).toBe('Room Charge'));
    expect(await screen.findByText('Charge to Alice Guest · Room 107')).toBeInTheDocument();
  });

  it('TipAdjustDialog maps TIP-ROOM-CHARGE-USE-ADJUST to an inline message with Open Adjust tender / tip button', async () => {
    vi.spyOn(call, 'get').mockResolvedValue({
      message: [{ code: 'TIP-SLIP', description: 'Signed slip', requires_note: 0 }],
    });
    vi.spyOn(call, 'post').mockRejectedValueOnce(
      new Error(
        '[POS-TIP-ROOM-CHARGE-USE-ADJUST] Tips on Room Charge checks are changed in Adjust tender / tip, so the guest folio and the ledger stay in step.',
      ),
    );

    const onOpenChange = vi.fn();
    const onOpenAdjust = vi.fn();
    render(
      <TipAdjustDialog
        open
        onOpenChange={onOpenChange}
        onOpenAdjust={onOpenAdjust}
        posProfile="Till A"
        invoiceName="POS-RC-55"
        currentTip={0}
        currency="UGX"
        onSuccess={vi.fn()}
      />,
    );

    fireEvent.change(await screen.findByLabelText(/tip amount/i), { target: { value: '2000' } });
    fireEvent.change(await screen.findByLabelText(/reason/i), { target: { value: 'TIP-SLIP' } });
    fireEvent.click(screen.getByRole('button', { name: /save tip/i }));

    const alert = await screen.findByRole('alert');
    expect(alert).toHaveTextContent('Tips on Room Charge checks are changed in Adjust tender / tip.');

    const openAdjustBtn = screen.getByRole('button', { name: 'Open Adjust tender / tip' });
    fireEvent.click(openAdjustBtn);
    expect(onOpenChange).toHaveBeenCalledWith(false);
    expect(onOpenAdjust).toHaveBeenCalledTimes(1);
  });

  it('ships all 13 U-TENDER-RC-1 void_return keys across en/ar/es/fr with matching placeholders and zero vendor leaks', () => {
    const expectedKeys: Record<string, string> = {
      adjust_mode_reopen_only_hint: '{{mode}}',
      switch_to_reopen: '',
      reference_number_label: '',
      reference_date_label: '',
      room_charge_panel_title: '',
      room_or_surname_label: '',
      check_room: '',
      room_charge_target: '{{guest}},{{room}}',
      choose_sharer: '',
      room_charge_needs_check: '',
      split_tender_use_reopen: '',
      tip_room_charge_use_adjust: '',
      open_adjust: '',
    };
    const placeholders = (value: string) => (value.match(/\{\{\w+\}\}/g) ?? []).sort().join(',');
    const forbidden = /\b(URY|HUF|Kamra|Tridz)\b/i;

    for (const [lang, bundle] of Object.entries({ en, ar, es, fr })) {
      const vr = (bundle as { void_return?: Record<string, string> }).void_return;
      expect(vr, `${lang} missing void_return`).toBeDefined();
      for (const [key, expectedPlaceholders] of Object.entries(expectedKeys)) {
        const val = vr?.[key];
        expect(val?.trim(), `${lang}.void_return.${key} missing`).toBeTruthy();
        expect(placeholders(val!), `${lang}.void_return.${key} placeholder mismatch`).toBe(expectedPlaceholders);
        expect(val, `${lang}.void_return.${key} leaks vendor name`).not.toMatch(forbidden);
      }
    }
  });
});
