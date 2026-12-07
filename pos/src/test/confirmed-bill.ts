import { vi } from 'vitest';

// Tender-specific suites exercise the flow after the bill policy has been confirmed.
vi.mock('../lib/use-bill-print', async (original) => ({
  ...await original<typeof import('../lib/use-bill-print')>(),
  useSettlementPrintState: () => ({status: 'ready'}),
}));
