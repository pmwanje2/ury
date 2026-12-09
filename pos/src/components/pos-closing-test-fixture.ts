import { vi } from 'vitest';
import { call, db } from '@ury/core';
import { usePOSStore } from '../store/pos-store';
import { useRootStore } from '../store/root-store';

export function setupClosingMocks(opts?: {
  tips?: string[];
  solo?: boolean;
  policyRequiresReason?: boolean;
  carryApproval?: boolean;
  blind?: boolean;
  tolerance?: number | null;
  openEntries?: Array<{ name: string; user: string; user_name?: string; period_start_date: string; pos_profile: string; is_own?: boolean }>;
  closeThrowsBlindVarianceFirst?: boolean;
  reasons?: Array<{ code: string; description: string; requires_note: number; applies_to: string[] }>;
}) {
  const blind = opts?.blind ?? false;
  const tolerance = opts?.tolerance === undefined ? 5000 : opts.tolerance;
  const entries = opts?.openEntries ?? [
    {
      name: 'POS-OPE-1',
      user: 'cashier@example.com',
      user_name: 'Grace Cashier',
      period_start_date: '2026-11-24 08:00:00',
      pos_profile: 'Main Till',
      is_own: true,
    },
  ];

  useRootStore.setState({
    user: { name: 'cashier@example.com', full_name: 'Grace Cashier', roles: ['URY Cashier'] },
  });
  usePOSStore.setState({
    paymentModes: ['Cash'],
    posProfile: {
      name: 'Main Till',
      company: 'Hotel Co',
      currency: 'UGX',
      owner: 'cashier@example.com',
      multiple_cashier: 0,
      custom_blind_cash_count: blind ? 1 : 0,
      over_short_tolerance: tolerance,
      payment_mode_meta: { Cash: { type: 'Cash', overtender_rule: 'Refuse', halo_max_amount: 500000 } },
    } as unknown as ReturnType<typeof usePOSStore.getState>['posProfile'],
  });

  vi.spyOn(db, 'getDoc').mockResolvedValue({
    name: entries[0].name,
    balance_details: [{ mode_of_payment: 'Cash', opening_amount: 100000 }],
  } as never);

  const getSpy = vi.spyOn(call, 'get').mockImplementation((method: string) => {
    if (method === 'ury.ury_pos.api.get_open_pos_opening_entries') {
      return Promise.resolve({ message: entries });
    }
    if (method === 'ury.ury_pos.till_controls.list_open_tills') {
      return Promise.resolve({ message: entries });
    }
    if (method === 'ury.ury.api.ury_server_time.get_server_time') {
      return Promise.resolve({ message: '2026-11-24T18:00:00' });
    }
    if (method === 'ury.ury_pos.api.get_till_invoices') {
      return Promise.resolve({
        message: [
          {
            name: 'POS-INV-1',
            grand_total: 50000,
            net_total: 50000,
            total_qty: 1,
            change_amount: 0,
            account_for_change_amount: 'Cash - HC',
            taxes: [],
            payments: [{ mode_of_payment: 'Cash', amount: 50000, account: 'Cash - HC' }],
          },
        ],
      });
    }
    if (method === 'ury.ury_pos.cash_movements.get_shift_cash_movement_totals') {
      return Promise.resolve({ message: { by_mode: {}, pending_count: 0 } });
    }
    if (method === 'ury.ury_pos.till_controls.get_target_close_context') {
      return Promise.resolve({ message: {
        profile: {name: 'Main Till', company: 'Hotel Co', currency: 'UGX', multiple_cashier: 0},
        modes: [{mode_of_payment: 'Cash', type: 'Cash', default_account: 'Cash - HC'}],
      } });
    }
    if (method.endsWith('.get_till_close_status')) {
      return Promise.resolve({message: {pos_opening_entry: entries[0].name, opening_status: 'Closed',
        next_opening_defaults: [{mode_of_payment: 'Cash', opening_amount: 150000}]}});
    }
    if (method === 'ury.ury_pos.till_controls.get_till_close_preview') {
      return Promise.resolve({
        message: {
          pos_profile: 'Main Till',
          pos_opening_entry: entries[0].name,
          opening_user: entries[0].user,
          close_other: { is_other: !entries[0].is_own, solo: !!opts?.solo, reason_required: !entries[0].is_own },
          blind_close: blind,
          over_short_tolerance: tolerance,
          no_sale_count: 2,
          ...(opts?.carryApproval === undefined ? {} : {
            open_checks_amount: 25000, needs_carry_approval: opts.carryApproval,
            carry_privilege: 'close_other_till', business_date_state: opts.carryApproval ? 'current' : 'expired',
          }),
          open_checks_count: 1,
          open_checks: [{ name: 'POS-DRAFT-1', restaurant_table: 'T-4', grand_total: 25000 }],
          pending_movements_count: 0,
          pending_movements: [],
        },
      });
    }
    if (method.endsWith('.get_shift_tip_declaration_rows')) {
      return Promise.resolve({ message: { require_tip_declaration: true, rows: (opts?.tips ?? []).map(user => ({
        user, full_name: user, declared_cash_tips: 0, remarks: '', charged_tips_collected: 0,
        tips_paid_from_till: 0, net_tips_payable: 0,
      })) } });
    }
    if (method === 'ury.ury_pos.api.get_checklist') {
      return Promise.resolve({ message: { log_status: 'Complete', items: [] } });
    }
    if (method === 'ury.ury_pos.override.list_approvers') {
      return Promise.resolve({ message: [{ user: 'manager@example.com', full_name: 'Alex Manager' }] });
    }
    if (method === 'ury.ury_pos.override.privilege_policy') {
      return Promise.resolve({ message: { may_perform: false, requires_reason: opts?.policyRequiresReason ?? true } });
    }
    if (method === 'ury.ury_pos.override.list_reasons') {
      return Promise.resolve({ message: opts?.reasons ?? [] });
    }
    return Promise.resolve({ message: {} });
  });

  let closeCalls = 0;
  const postSpy = vi.spyOn(call, 'post').mockImplementation((method: string) => {
    if (method === 'ury.ury_pos.override.authorise') {
      return Promise.resolve({
        message: { token: 'close-pin-tok-1', approver: 'manager@example.com', approver_name: 'Alex Manager', expires_in: 120 },
      });
    }
    if (method === 'ury.ury_pos.till_controls.close_till_with_controls') {
      closeCalls += 1;
      if (opts?.closeThrowsBlindVarianceFirst && closeCalls === 1) {
        return Promise.reject({
          message: '[POS-CLOSE-VARIANCE-APPROVAL] Counted cash is outside this till\'s allowed variance. Recount the drawer or ask a manager to approve with their PIN and a reason.',
        });
      }
      return Promise.resolve({ message: { name: 'POS-CLO-100', docstatus: 1, next_opening_defaults: [{mode_of_payment: 'Cash', opening_amount: 150000}] } });
    }
    if (method === 'ury.ury_pos.till_controls.force_close_till') {
      return Promise.resolve({ message: { name: 'POS-CLO-101', docstatus: 1, force_closed: true } });
    }
    return Promise.resolve({ message: {} });
  });

  return { getSpy, postSpy };
}
