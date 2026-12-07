import { fireEvent, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import OpenEntries from './OpenEntries';
import { getOpenPosOpeningEntries } from '../lib/pos-closing-api';

vi.mock('../lib/pos-closing-api', () => ({ getOpenPosOpeningEntries: vi.fn() }));
vi.mock('../store/pos-store', () => ({ usePOSStore: () => ({ posProfile: { name: 'POS-001' } }) }));
vi.mock('../i18n', () => ({ t: (key: string) => key }));
vi.mock('../components/POSClosingDialog', () => ({
  default: ({ open, requiredOpeningId, onOpenChange }: {
    open: boolean;
    requiredOpeningId: string;
    onOpenChange: (open: boolean) => void;
  }) => open && (
    <div role="dialog" aria-label={requiredOpeningId}>
      <button onClick={() => onOpenChange(false)}>Dismiss</button>
    </div>
  ),
}));

const targetId = 'POS-OPE-2026-00016';
const entries = ['POS-OPE-2026-00015', targetId].map((name, index) => ({
  name, user: `cashier-${index}`, pos_profile: 'POS-001', period_start_date: '2026-01-15T10:30:00',
}));
const originalUrl = window.location.href;

function visit(entry: string) {
  window.history.replaceState(null, '', `/pos/open-entries?entry=${entry}`);
  return render(<OpenEntries />);
}

beforeEach(() => vi.mocked(getOpenPosOpeningEntries).mockResolvedValue(entries));
afterEach(() => window.history.replaceState(null, '', originalUrl));

it('opens the matching entry after the authorized rows load', async () => {
  visit(targetId);
  expect(screen.queryByRole('dialog')).toBeNull();
  expect(await screen.findByRole('dialog', { name: targetId })).toBeInTheDocument();
});

it('shows the normal list when the requested entry is absent from the authorized rows', async () => {
  visit('POS-OPE-UNKNOWN');
  expect(await screen.findByRole('cell', { name: 'cashier-1' })).toBeInTheDocument();
  expect(screen.queryByRole('dialog')).toBeNull();
});

it('keeps the dialog dismissed across a re-render', async () => {
  const view = visit(targetId);
  fireEvent.click(await screen.findByRole('button', { name: 'Dismiss' }));
  view.rerender(<OpenEntries />);
  expect(screen.getByRole('table')).toBeInTheDocument();
  expect(screen.queryByRole('dialog')).toBeNull();
});
