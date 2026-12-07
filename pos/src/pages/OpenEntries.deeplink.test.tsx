import { fireEvent, render, screen, within } from '@testing-library/react';
import { BrowserRouter, Link } from 'react-router-dom';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { call } from '@ury/core';
import OpenEntries from './OpenEntries';
import { getOpenPosOpeningEntries } from '../lib/pos-closing-api';

vi.mock('../lib/pos-closing-api', () => ({ getOpenPosOpeningEntries: vi.fn() }));
let profile = 'POS-001';
vi.mock('../store/pos-store', () => ({ usePOSStore: () => ({ posProfile: { name: profile } }) }));
vi.mock('../i18n', () => ({ t: (key: string) => key }));
vi.mock('@ury/core', async importOriginal => ({
  ...await importOriginal<typeof import('@ury/core')>(),
  call: { get: vi.fn() },
}));
vi.mock('../components/POSClosingDialog', async importOriginal => {
  const { default: ClosingDialog } = await importOriginal<typeof import('../components/POSClosingDialog')>();
  return {
    default: (props: React.ComponentProps<typeof ClosingDialog>) => props.resolveTarget
      ? <ClosingDialog {...props} />
      : props.open && (
        <div role="dialog" aria-label={props.requiredOpeningId}>
          <button onClick={() => props.onOpenChange(false)}>Dismiss</button>
        </div>
      ),
  };
});

const targetId = 'POS-OPE-2026-00016';
const entries = ['POS-OPE-2026-00015', targetId].map((name, index) => ({
  name, user: `cashier-${index}`, pos_profile: 'POS-001', period_start_date: '2026-01-15T10:30:00',
}));
const originalUrl = window.location.href;

function visit(entry: string) {
  window.history.replaceState(null, '', `/pos/open-entries?entry=${entry}`);
  return render(<OpenEntries />, {
    wrapper: ({ children }) => (
      <BrowserRouter>
        <Link to={`?entry=${targetId}`}>Target</Link>
        <Link to="?entry=UNKNOWN">Unknown</Link>
        <Link to="/pos/open-entries">Clear</Link>
        {children}
      </BrowserRouter>
    ),
  });
}

beforeEach(() => {
  profile = 'POS-001';
  vi.mocked(call.get).mockRejectedValue({ exception: 'frappe.PermissionError: Outside your branch' });
  vi.mocked(getOpenPosOpeningEntries).mockResolvedValue(entries);
});
afterEach(() => window.history.replaceState(null, '', originalUrl));

it('opens the matching entry after the authorized rows load', async () => {
  visit(targetId);
  expect(screen.queryByRole('dialog')).toBeNull();
  expect(await screen.findByRole('dialog', { name: targetId })).toBeInTheDocument();
});

it('resolves an unlisted entry and displays the server refusal', async () => {
  vi.mocked(getOpenPosOpeningEntries).mockResolvedValueOnce([]);
  visit('X');
  expect(call.get).not.toHaveBeenCalled();
  expect(await screen.findByText(/Outside your branch/)).toBeInTheDocument();
  expect(call.get).toHaveBeenCalledWith('ury.ury_pos.till_controls.get_target_close_context', { pos_opening_entry: 'X' });
  expect(screen.queryByText('open_entries.no_sessions')).toBeNull();
});

it('keeps the dialog dismissed across a re-render', async () => {
  const view = visit(targetId);
  fireEvent.click(await screen.findByRole('button', { name: 'Dismiss' }));
  view.rerender(<OpenEntries />);
  expect(screen.getByRole('table')).toBeInTheDocument();
  expect(screen.queryByRole('dialog')).toBeNull();
});

it('switches the open dialog when the entry query changes on the mounted page', async () => {
  visit(entries[0].name);
  await screen.findByRole('dialog', { name: entries[0].name });
  fireEvent.click(screen.getByRole('link', { name: 'Target' }));
  expect(await screen.findByRole('dialog', { name: targetId })).toBeInTheDocument();
});

it.each(['Unknown', 'Clear'])('closes the linked dialog on %s navigation', async link => {
  visit(entries[0].name);
  await screen.findByRole('dialog', { name: entries[0].name });
  fireEvent.click(screen.getByRole('link', { name: link }));
  expect(screen.queryByRole('dialog')).toBeNull();
  expect(screen.getByRole('table')).toBeInTheDocument();
  if (link === 'Unknown') expect(await screen.findByText(/Outside your branch/)).toBeInTheDocument();
});

it('matches the same link against a new profile after an empty result', async () => {
  vi.mocked(getOpenPosOpeningEntries).mockResolvedValueOnce([]);
  const view = visit(targetId);
  await screen.findByText(/Outside your branch/);
  profile = 'POS-002';
  vi.mocked(getOpenPosOpeningEntries).mockResolvedValueOnce([{ ...entries[1], pos_profile: profile }]);
  view.rerender(<OpenEntries />);
  expect(await screen.findByRole('dialog', { name: targetId })).toBeInTheDocument();
});

it('clears the previous profile’s dialog while the new profile is loading', async () => {
  const view = visit(targetId);
  await screen.findByRole('dialog', { name: targetId });
  profile = 'POS-002';
  vi.mocked(getOpenPosOpeningEntries).mockReturnValueOnce(new Promise(() => {}));
  view.rerender(<OpenEntries />);
  expect(screen.queryByRole('dialog')).toBeNull();
});

it.each(['', '%20%20'])('preserves a manually opened dialog when ?entry=%s is removed', async entry => {
  visit(entry);
  const row = await screen.findByRole('row', { name: /cashier-1/ });
  fireEvent.click(within(row).getByRole('button', { name: 'common.close' }));
  const dialog = screen.getByRole('dialog', { name: targetId });

  fireEvent.click(screen.getByRole('link', { name: 'Clear' }));
  expect(window.location.search).toBe('');
  expect(dialog).toBeInTheDocument();
});
