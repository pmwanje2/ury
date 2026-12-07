import { beforeEach, expect, it, vi } from 'vitest';
import { call } from '@ury/core';
import { printOrder } from './print';
import type { PosProfileCombined } from './pos-profile-api';

vi.mock('../offline/cashier', () => ({ assertOfflineActionAllowed: vi.fn() }));
vi.mock('@ury/core', async (importOriginal) => ({
  ...await importOriginal<typeof import('@ury/core')>(),
  call: { post: vi.fn() },
}));

beforeEach(() => {
  vi.mocked(call.post).mockReset().mockResolvedValue({
    message: { delivery_id: 'D', html: 'Receipt', invoice_revision: 'rev', delivered: true },
  });
});

it.each(['socket', 'qz'])('sends the selected till for %s receipt preparation', async print_type => {
  const posProfile = { name: 'Cashier Till', print_type } as PosProfileCombined;
  await printOrder({ orderId: 'INV-1', posProfile });
  expect(call.post).toHaveBeenCalledWith('ury.ury.api.ury_print.prepare_receipt_delivery',
    expect.objectContaining({ invoice: 'INV-1', pos_profile: 'Cashier Till' }));
});

it('omits a blank till from receipt preparation', async () => {
  const posProfile = { name: '', print_type: 'socket' } as PosProfileCombined;
  await printOrder({ orderId: 'INV-1', posProfile });
  expect(vi.mocked(call.post).mock.calls[0][1]).not.toHaveProperty('pos_profile');
});

it('sends the selected till to a directly configured network printer', async () => {
  const posProfile = { name: 'Main Till', print_type: 'network', cashier: 'cashier', multiple_cashier: 0,
    printer: 'Bill Printer 1' } as PosProfileCombined;
  vi.mocked(call.post).mockResolvedValue({ message: { status: 'Success' } });
  await printOrder({ orderId: 'INV-1', posProfile });
  expect(call.post).toHaveBeenCalledWith('ury.ury.api.ury_print.network_printing',
    expect.objectContaining({ name: 'INV-1', printer_setting: 'Bill Printer 1', pos_profile: 'Main Till' }));
});
