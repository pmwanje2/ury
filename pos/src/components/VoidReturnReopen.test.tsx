import { settledPage } from '../test/settled-page';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { act } from 'react';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { call } from '@ury/core';
import { showToast } from '@ury/ui';
import { initI18n } from '../i18n';
import SettledBills from '../pages/SettledBills';
import { usePOSStore } from '../store/pos-store';
import VoidItemDialog from './VoidItemDialog';
import ReturnCheckDialog from './ReturnCheckDialog';
import ReopenAdjustCheckDialog from './ReopenAdjustCheckDialog';
import { formatMoneyAmount } from '../lib/void-return-api';

const __dir = dirname(fileURLToPath(import.meta.url));
const LOCALE_DIR = join(__dir, '..', 'i18n', 'locales');

beforeEach(async () => {
  document.cookie = 'user_id=cashier%40example.com; Path=/';
  await initI18n('en');
  vi.spyOn(showToast, 'error').mockImplementation(() => '' as never);
  vi.spyOn(showToast, 'success').mockImplementation(() => '' as never);
});

afterEach(() => {
  vi.restoreAllMocks();
});

describe('VoidItemDialog (sent item void & waste)', () => {
  it('loads POS reasons, marks waste write-off, opens ManagerApproval on POS-AUTH-REQUIRED, and retries with token', async () => {
    vi.spyOn(call, 'get').mockImplementation(async (method: string) => {
      if (method === 'ury.ury_pos.override.list_reasons') {
        return {
          message: [
            { code: 'VOID-GUEST', description: 'Guest changed mind', requires_note: 0, applies_to: ['void_sent_item', 'reduce_sent_qty'] },
            { code: 'WASTE-SPOILED', description: 'Spoiled or dropped item (waste)', requires_note: 0, applies_to: ['void_sent_item', 'reduce_sent_qty'] },
            { code: 'OTHER', description: 'Other', requires_note: 1, applies_to: [] },
          ],
        };
      }
      if (method === 'ury.ury_pos.override.list_approvers') {
        return { message: [{ user: 'mgr@example.com', full_name: 'Alice Manager' }] };
      }
      if (method === 'ury.ury_pos.override.privilege_policy') {
        return { message: { privilege: 'reduce_sent_qty', label: 'Reduce Sent Qty', may_perform: false, requires_reason: false } };
      }
      return { message: [] };
    });

    const postSpy = vi.spyOn(call, 'post').mockImplementation(async (method: string, payload?: unknown) => {
      const body = (payload || {}) as Record<string, unknown>;
      if (method === 'ury.ury.api.ury_pos_invoice_qty_reduction.reduce_order_item_qty') {
        if (!body.approval_token) {
          throw new Error('A manager must approve this action. [POS-AUTH-REQUIRED]');
        }
        return {
          message: {
            invoice: 'POS-INV-10',
            item_row_name: 'ROW-1',
            item_code: 'STEAK',
            previous_qty: 2,
            new_qty: 1,
            delta: -1,
            cancel_kot_names: ['CNCL-KOT-1'],
            is_waste: true,
            waste_stock_entry: 'STE-WASTE-1',
            approver: 'mgr@example.com',
          },
        };
      }
      if (method === 'ury.ury_pos.override.authorise') {
        return { message: { token: 'tok-waste-1', approver: 'mgr@example.com', approver_name: 'Alice Manager', expires_in: 120 } };
      }
      return { message: null };
    });

    const onCompleted = vi.fn();
    render(
      <VoidItemDialog
        open
        posProfile="Till A"
        invoiceId="POS-INV-10"
        currency="UGX"
        item={{ name: 'ROW-1', item_code: 'STEAK', item_name: 'Steak', qty: 2, rate: 35000 }}
        onCompleted={onCompleted}
        onClose={vi.fn()}
      />,
    );

    const select = await screen.findByLabelText(/reason/i);
    fireEvent.change(select, { target: { value: 'WASTE-SPOILED' } });

    // Waste write-off checkbox auto-activates for WASTE-* reason
    const wasteCheckbox = screen.getByLabelText(/waste/i) as HTMLInputElement;
    expect(wasteCheckbox.checked).toBe(true);

    fireEvent.click(screen.getByRole('button', { name: /confirm void/i }));

    // ManagerApproval opens with PIN pad
    await screen.findByText(/Alice Manager/);
    for (const digit of ['7', '4', '1', '2']) {
      fireEvent.click(screen.getByRole('button', { name: digit }));
    }
    fireEvent.click(screen.getByRole('button', { name: /approve/i }));

    await waitFor(() => expect(onCompleted).toHaveBeenCalledTimes(1));
    const retryCall = postSpy.mock.calls.filter((c) => c[0] === 'ury.ury.api.ury_pos_invoice_qty_reduction.reduce_order_item_qty').at(-1);
    expect((retryCall?.[1] as Record<string, unknown>)?.approval_token).toBe('tok-waste-1');
    expect((retryCall?.[1] as Record<string, unknown>)?.is_waste).toBe(1);
    expect((retryCall?.[1] as Record<string, unknown>)?.reason).toBe('WASTE-SPOILED');
  });

  it('includes proportionally scaled linked child modifier values in VoidItemDialog display and ManagerApproval amount', async () => {
    const getSpy = vi.spyOn(call, 'get').mockImplementation(async (method: string) => {
      if (method === 'ury.ury_pos.override.list_reasons') {
        return {
          message: [
            { code: 'WASTE-SPOILED', description: 'Spoiled or dropped item (waste)', requires_note: 0, applies_to: ['void_sent_item', 'reduce_sent_qty'] },
          ],
        };
      }
      if (method === 'ury.ury_pos.override.list_approvers') {
        return { message: [{ user: 'mgr@example.com', full_name: 'Alice Manager' }] };
      }
      if (method === 'ury.ury_pos.override.privilege_policy') {
        return { message: { privilege: 'reduce_sent_qty', label: 'Reduce Sent Qty', may_perform: false, requires_reason: false } };
      }
      return { message: [] };
    });

    vi.spyOn(call, 'post').mockImplementation(async (method: string, payload?: unknown) => {
      const body = (payload || {}) as Record<string, unknown>;
      if (method === 'ury.ury.api.ury_pos_invoice_qty_reduction.reduce_order_item_qty') {
        if (!body.approval_token) {
          throw Object.assign(new Error('A manager must approve this action. [POS-AUTH-REQUIRED]'), {
            pos_auth_challenge: { amount: 49000 },
          });
        }
        return {
          message: {
            invoice: 'POS-INV-MOD',
            item_row_name: 'ROW-RIB',
            item_code: 'RIBEYE',
            previous_qty: 2,
            new_qty: 1,
            delta: -1,
            cancel_kot_names: ['CNCL-KOT-10'],
            is_waste: true,
            waste_stock_entry: 'STE-WASTE-10',
            approver: 'mgr@example.com',
          },
        };
      }
      if (method === 'ury.ury_pos.override.authorise') {
        return { message: { token: 'tok-mod-1', approver: 'mgr@example.com', approver_name: 'Alice Manager', expires_in: 120 } };
      }
      return { message: null };
    });

    const parentItem = {
      name: 'ROW-RIB',
      item_code: 'RIBEYE',
      item_name: 'Ribeye Steak',
      qty: 2,
      rate: 45000,
      reservation_line_key: 'k-rib',
      custom_is_modifier: 0,
    };
    const childModifier = {
      name: 'ROW-CHZ',
      item_code: 'EXTRA-CHEESE',
      item_name: 'Aged Cheddar',
      qty: 2,
      rate: 4000,
      custom_is_modifier: 1,
      custom_parent_line_key: 'k-rib',
    };

    const onCompleted = vi.fn();
    render(
      <VoidItemDialog
        open
        posProfile="Till A"
        invoiceId="POS-INV-MOD"
        currency="UGX"
        item={parentItem}
        orderItems={[parentItem, childModifier]}
        onCompleted={onCompleted}
        onClose={vi.fn()}
      />,
    );

    // Summary shows combined void amount 45,000 + 4,000 = UGX 49,000
    expect(await screen.findByText(/49,000/)).toBeInTheDocument();

    const select = await screen.findByLabelText(/reason/i);
    fireEvent.change(select, { target: { value: 'WASTE-SPOILED' } });
    fireEvent.click(screen.getByRole('button', { name: /confirm void/i }));

    await screen.findByText(/Alice Manager/);
    const approversCall = getSpy.mock.calls.find((c) => c[0] === 'ury.ury_pos.override.list_approvers');
    expect((approversCall?.[1] as Record<string, unknown>)?.amount).toBe(49000);
    for (const digit of ['1', '2', '3', '4']) {
      fireEvent.click(screen.getByRole('button', { name: digit }));
    }
    fireEvent.click(screen.getByRole('button', { name: /approve/i }));

    await waitFor(() => expect(onCompleted).toHaveBeenCalledTimes(1));
  });
});

describe('ReturnCheckDialog linked child modifiers', () => {
  it('proportionally scales linked child modifiers with parent return qty and blocks orphaning child lines', async () => {
    const previewCalls: Array<Array<{ item_row_name: string; qty: number }>> = [];
    vi.spyOn(call, 'get').mockImplementation(async (method: string, params?: Record<string, unknown>) => {
      if (method === 'ury.ury_pos.void_return_reopen.get_returnable_check') {
        return {
          message: {
            invoice: 'POS-INV-MOD-RET',
            pos_profile: 'Till A',
            branch: 'Branch A',
            customer: 'Walk-in',
            currency: 'UGX',
            precision: 0,
            grand_total: 98000,
            discount_amount: 0,
            total_taxes_and_charges: 0,
            net_paid_amount: 98000,
            already_refunded_amount: 0,
            remaining_refundable_amount: 98000,
            original_payments: [{ mode_of_payment: 'Cash', amount: 98000 }],
            available_modes: ['Cash'],
            is_room_charge: false,
            room_number: null,
            is_fiscalised: false,
            items: [
              {
                item_row_name: 'ROW-RIB',
                item_code: 'RIBEYE',
                item_name: 'Ribeye Steak',
                sold_qty: 2,
                returned_qty: 0,
                remaining_qty: 2,
                rate: 45000,
                amount: 90000,
                reservation_line_key: 'k-rib',
                custom_is_modifier: 0,
                custom_line_role: 'Standard',
              },
              {
                item_row_name: 'ROW-CHZ',
                item_code: 'EXTRA-CHEESE',
                item_name: 'Aged Cheddar',
                sold_qty: 2,
                returned_qty: 0,
                remaining_qty: 2,
                rate: 4000,
                amount: 8000,
                reservation_line_key: 'k-chz',
                custom_parent_line_key: 'k-rib',
                custom_is_modifier: 1,
                custom_line_role: 'Modifier',
                custom_modifier_prefix: 'Extra',
              },
            ],
            reasons: [
              { code: 'RET-QUALITY', description: 'Item quality complaint', requires_note: 0, applies_to: ['return'] },
            ],
          },
        };
      }
      if (method === 'ury.ury_pos.void_return_reopen.preview_pos_return') {
        const parsed = JSON.parse(String(params?.items || '[]')) as Array<{ item_row_name: string; qty: number }>;
        previewCalls.push(parsed);
        const total = parsed.reduce((acc, row) => acc + (row.item_row_name === 'ROW-RIB' ? 45000 : 4000) * row.qty, 0);
        return {
          message: {
            original_invoice: 'POS-INV-MOD-RET',
            currency: 'UGX',
            precision: 0,
            items: parsed.map((row) => ({
              item_row_name: row.item_row_name,
              item_code: row.item_row_name === 'ROW-RIB' ? 'RIBEYE' : 'EXTRA-CHEESE',
              item_name: row.item_row_name === 'ROW-RIB' ? 'Ribeye Steak' : 'Aged Cheddar',
              qty: row.qty,
              rate: row.item_row_name === 'ROW-RIB' ? 45000 : 4000,
              gross: (row.item_row_name === 'ROW-RIB' ? 45000 : 4000) * row.qty,
            })),
            subtotal: total,
            discount_amount: 0,
            tax_amount: 0,
            refund_total: total,
            max_cash_refundable: total,
            unpaid_credit_reduction: 0,
            default_refund_payments: [{ mode_of_payment: 'Cash', amount: total }],
            refund_payments: [{ mode_of_payment: 'Cash', amount: total }],
            is_room_charge: false,
            is_fiscalised: false,
          },
        };
      }
      return { message: null };
    });

    render(<ReturnCheckDialog open invoiceId="POS-INV-MOD-RET" onCompleted={vi.fn()} onClose={vi.fn()} />);

    const incRibeye = await screen.findByRole('button', { name: /increase.*ribeye steak/i });
    fireEvent.click(incRibeye);

    await waitFor(() => {
      expect(previewCalls.length).toBeGreaterThan(0);
      const last = previewCalls.at(-1);
      expect(last).toEqual([
        { item_row_name: 'ROW-RIB', qty: 1 },
        { item_row_name: 'ROW-CHZ', qty: 1 },
      ]);
    });

    // Linked child modifier cannot be decremented below its proportional minimum while parent qty=1
    const decCheese = screen.getByRole('button', { name: /decrease.*aged cheddar/i });
    expect(decCheese).toBeDisabled();

    // Decrementing parent back to 0 also brings linked child back to 0
    const decRibeye = screen.getByRole('button', { name: /decrease.*ribeye steak/i });
    fireEvent.click(decRibeye);
    expect(decRibeye).toBeDisabled();
  });
});

describe('ReturnCheckDialog (whole/partial return, UGX rounding, room charge, EFRIS, PIN)', () => {
  it('previews proportional UGX refund, enforces room charge folio lock, and completes with ManagerApproval', async () => {
    vi.spyOn(call, 'get').mockImplementation(async (method: string) => {
      if (method === 'ury.ury_pos.void_return_reopen.get_returnable_check') {
        return {
          message: {
            invoice: 'POS-INV-55',
            pos_profile: 'Till A',
            branch: 'Branch A',
            customer: 'Walk-in',
            currency: 'UGX',
            precision: 0,
            grand_total: 25000,
            discount_amount: 5000,
            total_taxes_and_charges: 0,
            net_paid_amount: 25000,
            already_refunded_amount: 0,
            remaining_refundable_amount: 25000,
            original_payments: [{ mode_of_payment: 'Room Charge', amount: 25000 }],
            available_modes: ['Cash', 'Card', 'Room Charge'],
            is_room_charge: true,
            room_number: '304',
            is_fiscalised: true,
            items: [
              { item_row_name: 'ROW-1', item_code: 'BURGER', item_name: 'Burger', sold_qty: 3, returned_qty: 0, remaining_qty: 3, rate: 10000, amount: 30000 },
            ],
            reasons: [
              { code: 'RET-QUALITY', description: 'Item quality complaint', requires_note: 0, applies_to: ['return'] },
            ],
          },
        };
      }
      if (method === 'ury.ury_pos.void_return_reopen.preview_pos_return') {
        return {
          message: {
            original_invoice: 'POS-INV-55',
            currency: 'UGX',
            precision: 0,
            items: [{ item_row_name: 'ROW-1', item_code: 'BURGER', item_name: 'Burger', qty: 1, rate: 10000, gross: 10000 }],
            subtotal: 10000,
            discount_amount: 1667,
            tax_amount: 0,
            refund_total: 8333,
            max_cash_refundable: 8333,
            unpaid_credit_reduction: 0,
            default_refund_payments: [{ mode_of_payment: 'Room Charge', amount: 8333 }],
            refund_payments: [{ mode_of_payment: 'Room Charge', amount: 8333 }],
            is_room_charge: true,
            is_fiscalised: true,
          },
        };
      }
      if (method === 'ury.ury_pos.override.list_approvers') {
        return { message: [{ user: 'mgr2@example.com', full_name: 'Bob Manager' }] };
      }
      if (method === 'ury.ury_pos.override.privilege_policy') {
        return { message: { privilege: 'return', label: 'Return / Refund', may_perform: false, requires_reason: false } };
      }
      return { message: [] };
    });

    const postSpy = vi.spyOn(call, 'post').mockImplementation(async (method: string, payload?: unknown) => {
      const body = (payload || {}) as Record<string, unknown>;
      if (method === 'ury.ury_pos.void_return_reopen.create_pos_return') {
        if (!body.approval_token) {
          throw new Error('A manager must approve this action. [POS-AUTH-REQUIRED]');
        }
        return {
          message: {
            return_invoice: 'POS-RET-55',
            original_invoice: 'POS-INV-55',
            currency: 'UGX',
            refund_total: 8333,
            refund_payments: [{ mode_of_payment: 'Room Charge', amount: 8333 }],
            approver: 'mgr2@example.com',
            reason: 'RET-QUALITY',
            is_fiscalised: true,
            efris_creditnote_reasoncode: '101:Return of products due to expiry or damage, etc.',
          },
        };
      }
      if (method === 'ury.ury_pos.override.authorise') {
        return { message: { token: 'tok-ret-55', approver: 'mgr2@example.com', approver_name: 'Bob Manager', expires_in: 120 } };
      }
      return { message: null };
    });

    const onCompleted = vi.fn();
    render(
      <ReturnCheckDialog
        open
        invoiceId="POS-INV-55"
        onCompleted={onCompleted}
        onClose={vi.fn()}
      />,
    );

    // Loads room charge & fiscalised notices and Burger line
    await screen.findByText(/Burger/);
    expect(screen.getByText(/304/)).toBeTruthy();
    expect(screen.getByText(/credit note/i)).toBeTruthy();

    // Select 1 Burger to return
    fireEvent.click(screen.getByRole('button', { name: /increase return quantity for burger/i }));
    expect((await screen.findAllByText(/8,333|8333/)).length).toBeGreaterThanOrEqual(1);

    // Pick reason and submit
    fireEvent.change(screen.getByLabelText(/return reason/i), { target: { value: 'RET-QUALITY' } });
    fireEvent.click(screen.getByRole('button', { name: /process return/i }));

    // ManagerApproval opens
    await screen.findByText(/Bob Manager/);
    for (const digit of ['1', '2', '3', '4']) {
      fireEvent.click(screen.getByRole('button', { name: digit }));
    }
    fireEvent.click(screen.getByRole('button', { name: /approve/i }));

    await waitFor(() => expect(onCompleted).toHaveBeenCalledTimes(1));
    const retCall = postSpy.mock.calls.filter((c) => c[0] === 'ury.ury_pos.void_return_reopen.create_pos_return').at(-1);
    expect((retCall?.[1] as Record<string, unknown>)?.approval_token).toBe('tok-ret-55');
  });
});

describe('ReopenAdjustCheckDialog & SettledBills integration', () => {
  it('requires explicit credit-and-rebill confirmation on fiscalised check before adjusting tender', async () => {
    vi.spyOn(call, 'get').mockImplementation(async (method: string) => {
      if (method === 'ury.ury_pos.override.list_reasons') {
        return {
          message: [
            { code: 'REOPEN-TENDER', description: 'Wrong payment method', requires_note: 0, applies_to: ['adjust_closed_check', 'reopen_check'] },
          ],
        };
      }
      return { message: [] };
    });

    const postSpy = vi.spyOn(call, 'post').mockResolvedValue({
      message: {
        action: 'adjust_closed_check',
        original_invoice: 'POS-INV-99',
        reversal_return: 'POS-REV-99',
        replacement_invoice: 'POS-REP-99',
        approver: 'mgr@example.com',
        credit_and_rebill: true,
      },
    });

    const onCompleted = vi.fn();
    render(
      <ReopenAdjustCheckDialog
        open
        bill={{
          name: 'POS-INV-99',
          pos_profile: 'Till A',
          currency: 'UGX',
          grand_total: 50000,
          rounded_total: 50000,
          efris_irn: 'FDN-99',
          items: [{ item_name: 'Steak', qty: 1, amount: 50000 }],
          payments: [{ mode_of_payment: 'Cash', amount: 50000 }],
        }}
        availableModes={['Cash', 'Card']}
        onCompleted={onCompleted}
        onClose={vi.fn()}
      />,
    );

    const reasonSel = await screen.findByLabelText(/reason/i);
    fireEvent.change(reasonSel, { target: { value: 'REOPEN-TENDER' } });

    const submitBtn = screen.getByRole('button', { name: /apply adjustment/i }) as HTMLButtonElement;
    expect(submitBtn.disabled).toBe(true);

    // Tick explicit credit-and-rebill confirmation
    fireEvent.click(screen.getByLabelText(/credit note and rebill/i));
    expect(submitBtn.disabled).toBe(false);

    fireEvent.click(submitBtn);
    await waitFor(() => expect(onCompleted).toHaveBeenCalledTimes(1));
    expect(postSpy).toHaveBeenCalledWith(
      'ury.ury_pos.void_return_reopen.adjust_closed_check',
      expect.objectContaining({ invoice_id: 'POS-INV-99', credit_and_rebill: 1, reason: 'REOPEN-TENDER' }),
    );
  });

  it('exposes Return / Refund and Reopen / Adjust on SettledBills for non-consolidated closed checks', async () => {
    vi.spyOn(call, 'get').mockResolvedValue(settledPage([
        {
          name: 'INV-OPEN-DAY',
          status: 'Paid',
          posting_date: '2026-11-24',
          posting_time: '10:00:00',
          currency: 'UGX',
          pos_profile: 'Till A',
          restaurant_table: 'T1',
          consolidated_invoice: null,
          is_return: 0,
          grand_total: 30000,
          rounded_total: 30000,
          outstanding_amount: 0,
          total_taxes_and_charges: 0,
          items: [{ name: 'ROW-1', item_code: 'BURGER', item_name: 'Burger', qty: 3, rate: 10000, amount: 30000 }],
          taxes: [],
          payments: [{ mode_of_payment: 'Cash', amount: 30000 }],
        },
      ]));

    render(<MemoryRouter><SettledBills /></MemoryRouter>);
    fireEvent.click(screen.getByRole('button', { name: 'Search' }));
    fireEvent.click(await screen.findByRole('button', { name: /INV-OPEN-DAY/ }));

    expect(screen.getByRole('button', { name: /return \/ refund/i })).toBeTruthy();
    expect(screen.getByRole('button', { name: /reopen \/ adjust/i })).toBeTruthy();
  });

  it('keeps Return / Refund open for consolidated bills on SettledBills while keeping Reopen / Adjust locked', async () => {
    const prevProfile = usePOSStore.getState().posProfile;
    usePOSStore.setState({
      posProfile: { ...(prevProfile || {}), name: 'Till A', active_opening_entry: 'POS-OPE-TODAY' } as NonNullable<typeof prevProfile>,
    });
    vi.spyOn(call, 'get').mockResolvedValue(settledPage([
      {
        name: 'INV-CONS-1',
        status: 'Consolidated',
        posting_date: '2026-11-23',
        posting_time: '19:00:00',
        currency: 'UGX',
        pos_profile: 'Till A',
        restaurant_table: 'T2',
        consolidated_invoice: 'SINV-2026-001',
        is_return: 0,
        grand_total: 30000,
        rounded_total: 30000,
        outstanding_amount: 0,
        total_taxes_and_charges: 0,
        items: [{ name: 'ROW-1', item_code: 'BURGER', item_name: 'Burger', qty: 3, rate: 10000, amount: 30000 }],
        taxes: [],
        payments: [{ mode_of_payment: 'Cash', amount: 30000 }],
      },
    ]));

    try {
      render(<MemoryRouter><SettledBills /></MemoryRouter>);
      fireEvent.click(screen.getByRole('button', { name: 'Search' }));
      fireEvent.click(await screen.findByRole('button', { name: /INV-CONS-1/ }));

      const returnBtn = screen.getByRole('button', { name: /return \/ refund/i }) as HTMLButtonElement;
      const reopenBtn = screen.getByRole('button', { name: /reopen \/ adjust/i }) as HTMLButtonElement;
      expect(returnBtn.disabled).toBe(false);
      expect(reopenBtn.disabled).toBe(true);
    } finally {
      usePOSStore.setState({ posProfile: prevProfile });
    }
  });

  it.each([
    ['en', 'This check is currently being consolidated. [POS-RETURN-CONSOLIDATED]',
      "This bill is being merged into the day's sales right now. Wait a minute and try again."],
    ['fr', 'This check is currently being consolidated. [POS-RETURN-CONSOLIDATED]',
      'Cette addition est en cours d’intégration aux ventes du jour. Attendez une minute et réessayez.'],
    ['en', 'Session non valide. [POS-RETURN-SHIFT-OUTDATED]',
      'The open shift is from an earlier day. Close it, open a new one and try again.'],
    ['es', 'La sesión ha caducado. [POS-RETURN-SHIFT-OUTDATED]',
      'El turno abierto es de un día anterior. Ciérrelo, abra uno nuevo y vuelva a intentarlo.'],
    ['en', 'Plusieurs sessions ouvertes. [POS-RETURN-SHIFT-MULTIPLE]',
      'This till has more than one open shift. Close the older one and try again.'],
    ['ar', 'Plusieurs sessions ouvertes. [POS-RETURN-SHIFT-MULTIPLE]',
      'هناك أكثر من وردية مفتوحة على هذا الصندوق. أغلق الوردية الأقدم ثم حاول مرة أخرى.'],
  ])('shows return guidance in %s for %s', async (lang, message, guidance) => {
    await initI18n(lang);
    vi.spyOn(call, 'get').mockRejectedValue(new Error(message));
    render(<ReturnCheckDialog open invoiceId="INV-RETURN" onCompleted={vi.fn()} onClose={vi.fn()} />);

    expect((await screen.findByRole('alert')).textContent).toBe(guidance);
  });

  it.each([
    ['en', 'OUTDATED', 'The open shift on Till A is from an earlier day. Close it, open a new one and try again.'],
    ['en', 'MULTIPLE', 'Till A has more than one open shift. Close the older one and try again.'],
    ['es', 'OUTDATED', 'El turno abierto en la caja Till A es de un día anterior. Ciérrelo, abra uno nuevo y vuelva a intentarlo.'],
    ['fr', 'MULTIPLE', 'Plusieurs sessions sont ouvertes sur la caisse Till A. Fermez la plus ancienne et réessayez.'],
  ])('names the till whose shift stops the refund in %s: %s', async (lang, code, guidance) => {
    await initI18n(lang);
    vi.spyOn(call, 'get').mockRejectedValue(new Error(`Session non valide. [POS-RETURN-SHIFT-${code}]`));
    render(<ReturnCheckDialog open invoiceId="INV-RETURN" originalPosProfile="Till A" onCompleted={vi.fn()} onClose={vi.fn()} />);

    expect((await screen.findByRole('alert')).textContent).toBe(guidance);
  });

  it.each([
    'Outdated POS Opening Entry',
    'No open POS Opening Entry',
    'The POS profile must have exactly one open shift.',
    'POS-RETURN-SHIFT-MULTIPLE',
    'POS-RETURN-NO-OPEN-SHIFT',
    'POS-RETURN-CONSOLIDATED',
  ])('does not infer a return code from unbracketed text: %s', async (message) => {
    vi.spyOn(call, 'get').mockRejectedValue(new Error(message));
    render(<ReturnCheckDialog open invoiceId="INV-RETURN" onCompleted={vi.fn()} onClose={vi.fn()} />);

    expect((await screen.findByRole('alert')).textContent).toBe(message);
  });

  it.each([
    { name: 'Till A', active_opening_entry: null },
    { name: 'Till B', active_opening_entry: 'POS-OPEN-B' },
  ])('names the original till when refunding from $name', async (profile) => {
    const prevProfile = usePOSStore.getState().posProfile;
    usePOSStore.setState({
      posProfile: { ...(prevProfile || {}), ...profile } as NonNullable<typeof prevProfile>,
    });
    vi.spyOn(call, 'get').mockImplementation(async (method: string) => {
      if (method === 'ury.ury_pos.void_return_reopen.get_returnable_check') {
        throw new Error('Aucune session ouverte. [POS-RETURN-NO-OPEN-SHIFT]');
      }
      return settledPage([
        {
          name: 'INV-CONS-NO-SHIFT',
          status: 'Consolidated',
          posting_date: '2026-11-23',
          posting_time: '19:00:00',
          currency: 'UGX',
          pos_profile: 'Till A',
          restaurant_table: 'T2',
          consolidated_invoice: 'SINV-2026-002',
          is_return: 0,
          grand_total: 20000,
          rounded_total: 20000,
          outstanding_amount: 0,
          total_taxes_and_charges: 0,
          items: [{ name: 'ROW-1', item_code: 'BURGER', item_name: 'Burger', qty: 2, rate: 10000, amount: 20000 }],
          taxes: [],
          payments: [{ mode_of_payment: 'Cash', amount: 20000 }],
        },
      ]);
    });

    try {
      render(<MemoryRouter><SettledBills /></MemoryRouter>);
      fireEvent.click(screen.getByRole('button', { name: 'Search' }));
      fireEvent.click(await screen.findByRole('button', { name: /INV-CONS-NO-SHIFT/ }));

      const guidance = "Open a shift on Till A first. The refund is paid out of today's till.";
      if (!profile.active_opening_entry) expect(screen.getByText(guidance)).toBeTruthy();

      fireEvent.click(screen.getByRole('button', { name: /return \/ refund/i }));
      const alert = await screen.findByRole('alert');
      expect(alert.textContent).toBe(guidance);
      expect(alert.textContent).not.toContain('POS-RETURN-NO-OPEN-SHIFT');
    } finally {
      usePOSStore.setState({ posProfile: prevProfile });
    }
  });

  it('ships complete en/fr/es/ar void_return translations with zero vendor names (URY/HUF/Kamra)', () => {
    const enJson = JSON.parse(readFileSync(join(LOCALE_DIR, 'en.json'), 'utf-8'));
    expect(enJson.void_return).toBeDefined();
    const enKeys = Object.keys(enJson.void_return).sort();
    expect(enKeys.length).toBeGreaterThanOrEqual(20);

    for (const lang of ['en', 'fr', 'es', 'ar']) {
      const json = JSON.parse(readFileSync(join(LOCALE_DIR, `${lang}.json`), 'utf-8'));
      expect(json.void_return, `${lang}.json missing void_return`).toBeDefined();
      expect(Object.keys(json.void_return).sort()).toEqual(enKeys);
      const serialized = JSON.stringify(json.void_return);
      expect(serialized).not.toMatch(/\b(URY|HUF|Kamra|Tridz)\b/i);
    }
  });

  it('formats 0dp (UGX), 2dp (USD), and 3dp (KWD) currencies accurately', () => {
    expect(formatMoneyAmount(8333, 'UGX')).toMatch(/UGX\s+8,333$/);
    expect(formatMoneyAmount(12.5, 'USD')).toMatch(/USD\s+12\.50$/);
    expect(formatMoneyAmount(3.25, 'KWD')).toMatch(/KWD\s+3\.250$/);
  });

  it('reloads POS reasons when switching from Adjust to Reopen tab and hydrates bill details when payments are missing', async () => {
    const requestedPrivs: string[] = [];
    const getSpy = vi.spyOn(call, 'get').mockImplementation(async (method: string, params?: unknown) => {
      const q = (params || {}) as Record<string, unknown>;
      if (method === 'ury.ury_pos.override.list_reasons') {
        requestedPrivs.push(String(q.privilege || ''));
        return {
          message: [
            { code: 'REOPEN-SPLIT', description: 'Split after close', requires_note: 0, applies_to: ['reopen_check'] },
          ],
        };
      }
      if (method === 'ury.ury_pos.void_return_reopen.get_returnable_check') {
        return {
          message: {
            invoice: 'POS-INV-HYDRATE',
            pos_profile: 'Till A',
            branch: 'Branch A',
            customer: 'Walk-in',
            currency: 'KWD',
            precision: 3,
            grand_total: 12.5,
            discount_amount: 0,
            total_taxes_and_charges: 0,
            net_paid_amount: 12.5,
            already_refunded_amount: 0,
            remaining_refundable_amount: 12.5,
            original_payments: [{ mode_of_payment: 'Card', amount: 12.5 }],
            available_modes: ['Cash', 'Card'],
            is_room_charge: false,
            is_fiscalised: true,
            items: [{ item_row_name: 'R-1', item_code: 'STEAK', item_name: 'Steak', sold_qty: 1, returned_qty: 0, remaining_qty: 1, rate: 12.5, amount: 12.5 }],
            reasons: [],
          },
        };
      }
      return { message: [] };
    });

    render(
      <ReopenAdjustCheckDialog
        open
        bill={{
          name: 'POS-INV-HYDRATE',
          pos_profile: 'Till A',
          currency: 'KWD',
          grand_total: 12.5,
          rounded_total: 12.5,
          items: [{ item_name: 'Steak', qty: 1, amount: 12.5 }],
          payments: [],
        }}
        onCompleted={vi.fn()}
        onClose={vi.fn()}
      />,
    );

    // Hydrates fiscalised notice & original payments from get_returnable_check when bill.payments is empty
    await screen.findByLabelText(/credit note and rebill/i);
    expect(getSpy).toHaveBeenCalledWith(
      'ury.ury_pos.void_return_reopen.get_returnable_check',
      { invoice_id: 'POS-INV-HYDRATE' },
    );

    // Switching to Reopen tab fetches reopen_check reasons
    fireEvent.click(screen.getByRole('tab', { name: /reopen check/i }));
    await waitFor(() => expect(requestedPrivs).toContain('reopen_check'));
  });

  it('uses localized aria-labels on ReturnCheckDialog quantity buttons in French', async () => {
    await initI18n('fr');
    vi.spyOn(call, 'get').mockImplementation(async (method: string) => {
      if (method === 'ury.ury_pos.void_return_reopen.get_returnable_check') {
        return {
          message: {
            invoice: 'POS-INV-FR',
            pos_profile: 'Till A',
            branch: 'Branch A',
            customer: 'Walk-in',
            currency: 'EUR',
            precision: 2,
            grand_total: 20,
            discount_amount: 0,
            total_taxes_and_charges: 0,
            net_paid_amount: 20,
            already_refunded_amount: 0,
            remaining_refundable_amount: 20,
            original_payments: [{ mode_of_payment: 'Cash', amount: 20 }],
            available_modes: ['Cash'],
            is_room_charge: false,
            is_fiscalised: false,
            items: [{ item_row_name: 'R-FR', item_code: 'FISH', item_name: 'Poisson', sold_qty: 2, returned_qty: 0, remaining_qty: 2, rate: 10, amount: 20 }],
            reasons: [{ code: 'RET-QUALITY', description: 'Qualité', requires_note: 0, applies_to: ['return'] }],
          },
        };
      }
      return { message: [] };
    });

    render(<ReturnCheckDialog open invoiceId="POS-INV-FR" onCompleted={vi.fn()} onClose={vi.fn()} />);
    await screen.findByText(/Poisson/);
    expect(screen.queryByRole('button', { name: /Increase return quantity for Poisson/i })).toBeNull();
    expect(screen.getAllByRole('button', { name: /Poisson/i }).length).toBeGreaterThanOrEqual(2);
  });

  it('rounds decimal/KWD tip adjustments to currency precision before signing manager claim and posting adjust_closed_check (2.1 + 0.2 -> 2.3, 2.125 + 0.25 -> 2.375)', async () => {
    const runKwdCase = async (opts: {
      invoice: string;
      precision: number;
      grandTotal: number;
      chargedTip: number;
      newTipInput: string;
      expectedTotal: number;
      expectedTotalStr: string;
      expectedTip: number;
    }) => {
      const authoriseClaims: Array<Record<string, unknown>> = [];
      const adjustPayloads: Array<Record<string, unknown>> = [];

      const getSpy = vi.spyOn(call, 'get').mockImplementation(async (method: string) => {
        if (method === 'ury.ury_pos.void_return_reopen.get_returnable_check') {
          return {
            message: {
              invoice: opts.invoice,
              pos_profile: 'Till KWD',
              branch: 'Branch A',
              customer: 'Walk-in',
              currency: 'KWD',
              precision: opts.precision,
              grand_total: opts.grandTotal,
              discount_amount: 0,
              total_taxes_and_charges: 0,
              charged_tip: opts.chargedTip,
              net_paid_amount: opts.grandTotal,
              already_refunded_amount: 0,
              remaining_refundable_amount: opts.grandTotal,
              original_payments: [{ mode_of_payment: 'Card', amount: opts.grandTotal }],
              available_modes: ['Cash', 'Card'],
              is_room_charge: false,
              is_fiscalised: false,
              items: [
                {
                  item_row_name: 'KWD-R1',
                  item_code: 'COFFEE',
                  item_name: 'Coffee',
                  sold_qty: 1,
                  returned_qty: 0,
                  remaining_qty: 1,
                  rate: opts.grandTotal - opts.chargedTip,
                  amount: opts.grandTotal - opts.chargedTip,
                },
              ],
              reasons: [],
            },
          };
        }
        if (method === 'ury.ury_pos.override.list_reasons') {
          return {
            message: [
              {
                code: 'REOPEN-TENDER',
                description: 'Wrong payment method',
                requires_note: 0,
                applies_to: ['adjust_closed_check', 'reopen_check'],
              },
            ],
          };
        }
        if (method === 'ury.ury_pos.override.list_approvers') {
          return { message: [{ user: 'mgr2@example.com', full_name: 'Manager Two' }] };
        }
        if (method === 'ury.ury_pos.override.privilege_policy') {
          return {
            message: {
              privilege: 'adjust_closed_check',
              label: 'Adjust Closed Check',
              may_perform: false,
              requires_reason: false,
            },
          };
        }
        return { message: [] };
      });

      vi.spyOn(call, 'post').mockImplementation(async (method: string, payload?: unknown) => {
        const body = (payload || {}) as Record<string, unknown>;
        if (method === 'ury.ury_pos.void_return_reopen.adjust_closed_check') {
          adjustPayloads.push(body);
          if (!body.approval_token) {
            throw new Error('A manager must approve this action. [POS-AUTH-REQUIRED]');
          }
          return {
            message: {
              action: 'adjust_closed_check',
              original_invoice: opts.invoice,
              reversal_return: `${opts.invoice}-REV`,
              replacement_invoice: `${opts.invoice}-REP`,
              approver: 'mgr2@example.com',
              credit_and_rebill: false,
            },
          };
        }
        if (method === 'ury.ury_pos.override.authorise') {
          const parsedClaim =
            typeof body.claim === 'string'
              ? (JSON.parse(body.claim) as Record<string, unknown>)
              : ((body.claim || {}) as Record<string, unknown>);
          authoriseClaims.push(parsedClaim);
          return {
            message: {
              token: `tok-${opts.invoice}`,
              approver: 'mgr2@example.com',
              approver_name: 'Manager Two',
              expires_in: 120,
            },
          };
        }
        return { message: null };
      });

      const onCompleted = vi.fn();
      render(
        <ReopenAdjustCheckDialog
          open
          bill={{
            name: opts.invoice,
            pos_profile: 'Till KWD',
            currency: 'KWD',
            grand_total: opts.grandTotal,
            rounded_total: opts.grandTotal,
            items: [{ item_name: 'Coffee', qty: 1, amount: opts.grandTotal }],
            payments: [{ mode_of_payment: 'Card', amount: opts.grandTotal }],
          }}
          availableModes={['Cash', 'Card']}
          onCompleted={onCompleted}
          onClose={vi.fn()}
        />,
      );

      await waitFor(() =>
        expect(getSpy).toHaveBeenCalledWith('ury.ury_pos.void_return_reopen.get_returnable_check', {
          invoice_id: opts.invoice,
        }),
      );
      const tipField = screen.getByLabelText(/tip/i) as HTMLInputElement;
      if (opts.chargedTip > 0) {
        await waitFor(() => expect(tipField.value).toBe(String(opts.chargedTip)));
      }
      fireEvent.change(tipField, { target: { value: opts.newTipInput } });

      const reasonSel = await screen.findByLabelText(/reason/i);
      fireEvent.change(reasonSel, { target: { value: 'REOPEN-TENDER' } });
      fireEvent.click(screen.getByRole('button', { name: /apply adjustment/i }));

      await screen.findByText(/Manager Two/);
      for (const digit of ['8', '5', '2', '3']) {
        fireEvent.click(screen.getByRole('button', { name: digit }));
      }
      fireEvent.click(screen.getByRole('button', { name: /approve/i }));

      await waitFor(() => expect(onCompleted).toHaveBeenCalledTimes(1));

      expect(authoriseClaims).toHaveLength(1);
      const signedPayments = authoriseClaims[0].payments as Array<{ mode_of_payment: string; amount: number }>;
      expect(signedPayments).toEqual([{ mode_of_payment: 'Card', amount: opts.expectedTotal }]);
      expect(String(signedPayments[0].amount)).toBe(opts.expectedTotalStr);
      expect(authoriseClaims[0].tip_amount).toBe(opts.expectedTip);

      const finalAdjust = adjustPayloads.at(-1);
      expect(finalAdjust?.payments).toEqual([{ mode_of_payment: 'Card', amount: opts.expectedTotal }]);
      expect(String((finalAdjust?.payments as Array<{ amount: number }>)[0].amount)).toBe(opts.expectedTotalStr);
      expect(finalAdjust?.tip_amount).toBe(opts.expectedTip);

      cleanup();
      vi.restoreAllMocks();
    };

    // Case 1: 2dp KWD (2.1 + 0.2 === 2.3000000000000003 in raw IEEE-754 -> must round to exact 2.3)
    await runKwdCase({
      invoice: 'KWD-2DP-1',
      precision: 2,
      grandTotal: 2.1,
      chargedTip: 0,
      newTipInput: '0.2',
      expectedTotal: 2.3,
      expectedTotalStr: '2.3',
      expectedTip: 0.2,
    });

    // Case 2: 3dp KWD (2.125 + 0.25 -> exact 2.375)
    await runKwdCase({
      invoice: 'KWD-3DP-1',
      precision: 3,
      grandTotal: 2.125,
      chargedTip: 0,
      newTipInput: '0.25',
      expectedTotal: 2.375,
      expectedTotalStr: '2.375',
      expectedTip: 0.25,
    });

    // Case 3: Existing tip subtraction drift (2.3 - 0.2 = 2.0999999999999996; + 0.1 = 2.1999999999999997 -> exact 2.2)
    await runKwdCase({
      invoice: 'KWD-3DP-SUB',
      precision: 3,
      grandTotal: 2.3,
      chargedTip: 0.2,
      newTipInput: '0.1',
      expectedTotal: 2.2,
      expectedTotalStr: '2.2',
      expectedTip: 0.1,
    });
  });
});
