import 'fake-indexeddb/auto';
import { cleanup, render, screen, within } from '@testing-library/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import POSClosingDialog from '../src/components/POSClosingDialog';
import { setupClosingMocks } from '../src/components/pos-closing-test-fixture';
import { initI18n } from '../src/i18n';
import { usePOSStore } from '../src/store/pos-store';
import { useRootStore } from '../src/store/root-store';

const rootInit = useRootStore.getState();
const posInit = usePOSStore.getState();

beforeEach(async () => {
  await initI18n('en');
});

afterEach(() => {
  cleanup();
  localStorage.clear();
  sessionStorage.clear();
  vi.restoreAllMocks();
  useRootStore.setState(rootInit, true);
  usePOSStore.setState(posInit, true);
});

it('names the table and amount of each open bill that keeps the shift open', async () => {
  setupClosingMocks({ carryApproval: true });
  render(<POSClosingDialog open onOpenChange={vi.fn()} />);

  const row = (await screen.findByText(/POS-DRAFT-1/)).closest('li') as HTMLElement;

  expect(within(row).getByText(/T-4/)).toBeVisible();
  expect(row.textContent).toMatch(/25,000/);
});

it('tells staff how to clear an open bill that should not be carried over', async () => {
  setupClosingMocks({ carryApproval: true });
  render(<POSClosingDialog open onOpenChange={vi.fn()} />);

  await screen.findByText(/POS-DRAFT-1/);

  expect(screen.getByText(/open it in Orders and take payment or cancel it/i)).toBeVisible();
});
