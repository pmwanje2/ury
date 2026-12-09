import 'fake-indexeddb/auto';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, within } from '@testing-library/react';
import { initI18n } from '../i18n';
import { setupClosingMocks } from './pos-closing-test-fixture';
import POSClosingDialog from './POSClosingDialog';

const scroll = vi.fn();
beforeEach(async () => {
  await initI18n('en');
  Object.defineProperty(HTMLElement.prototype, 'scrollIntoView', { configurable: true, value: scroll });
});
afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  scroll.mockClear();
  Reflect.deleteProperty(HTMLElement.prototype, 'scrollIntoView');
});
const close = () => screen.getByRole('button', { name: 'Close POS' });
const strip = () => screen.getByTestId('pos-closing-issues-strip');
const reason = () => screen.getByLabelText('Reason for closing this shift');
async function open(tips?: string[]) {
  const mocks = setupClosingMocks({ tolerance: null, tips, solo: !tips,
    openEntries: [{ name: 'OPEN', user: tips ? 'cashier@example.com' : 'other', is_own: !!tips,
      period_start_date: '2026-11-24 08:00:00', pos_profile: 'Main Till' }] });
  render(<POSClosingDialog open requiredOpeningId="OPEN" onOpenChange={vi.fn()} />);
  await screen.findByText('Cash');
  return mocks;
}

it('enables finalization with a missing solo reason', async () => {
  await open();
  expect(close()).toBeEnabled();
  expect(close()).toHaveAttribute('aria-describedby', 'pos-closing-issues-strip');
});
it('pins the informational strip outside the scrolling count form', async () => {
  await open();
  expect(screen.getByTestId('pos-closing-scroll-body')).not.toContainElement(strip());
  expect(strip()).toHaveAttribute('data-severity', 'information');
});
it('reveals the first invalid field before any confirmation, approval or POST', async () => {
  const { postSpy } = await open();
  fireEvent.click(close());
  expect(reason()).toHaveFocus();
  expect(scroll).toHaveBeenCalledWith(expect.objectContaining({ block: 'center' }));
  expect(reason()).toHaveAttribute('aria-invalid', 'true');
  expect(strip()).toHaveAttribute('data-severity', 'error');
  expect(screen.queryByText(/manager authorisation required|yes, close pos/i)).toBeNull();
  expect(postSpy).not.toHaveBeenCalled();
});
it('navigates from the informational strip to the first field', async () => {
  await open();
  fireEvent.click(screen.getByRole('button', { name: 'Go to field' }));
  expect(reason()).toHaveFocus();
});
it('clears the issue and opens confirmation after entering the handover reason', async () => {
  await open();
  fireEvent.click(close());
  fireEvent.change(reason(), { target: { value: 'Count verified' } });
  expect(reason()).not.toHaveAttribute('aria-invalid');
  expect(screen.queryByTestId('pos-closing-issues-strip')).toBeNull();
  fireEvent.click(close());
  expect(await screen.findByRole('button', { name: /yes, close pos/i })).toBeVisible();
});
it('labels the required reason within the amber till context', async () => {
  await open();
  const card = screen.getByTestId('pos-closing-till-context');
  expect(card).toHaveClass('bg-amber-50');
  expect(card).toContainElement(reason());
  expect(reason()).toBeRequired();
  expect(reason()).toHaveAttribute('aria-required', 'true');
  expect(card.querySelector('label[for="pos-closing-close-other-reason"]')).toHaveClass("after:content-['*']");
});
it('uses one responsive tips table with labeled cells and full-width inputs', async () => {
  await open(['Alice', 'Bob']);
  const table = screen.getByTestId('pos-closing-tips-table');
  expect(table).toHaveClass('block', 'lg:table');
  expect(table.querySelectorAll('tbody tr')).toHaveLength(2);
  expect(table.querySelectorAll('tbody td[data-label]')).toHaveLength(12);
  for (const input of table.querySelectorAll('input')) expect(input).toHaveClass('w-full', 'h-11');
});
it('flags each untouched declaration and focuses the first', async () => {
  await open(['Alice', 'Bob']);
  fireEvent.click(close());
  const inputs = within(screen.getByTestId('pos-closing-tips-table')).getAllByRole('spinbutton');
  expect(inputs[0]).toHaveFocus();
  for (const input of inputs) expect(input).toHaveAttribute('aria-invalid', 'true');
});
it('places Force Close and logout in utilities and cancel and submit in actions', async () => {
  await open();
  const utilities = screen.getByTestId('pos-closing-footer-utilities');
  const force = within(utilities).getByRole('button', { name: 'Force Close' });
  expect(force).toHaveClass('text-destructive');
  const actions = screen.getByTestId('pos-closing-footer-actions');
  expect(actions).toContainElement(close());
  expect(within(actions).getByRole('button', { name: 'Cancel' })).toBeVisible();
  for (const button of within(screen.getByTestId('pos-closing-footer')).getAllByRole('button')) expect(button).toHaveClass('min-h-11');
});
it('reveals and focuses the force reason when expanded', async () => {
  await open();
  fireEvent.click(screen.getByTestId('pos-closing-force-close-toggle'));
  expect(document.getElementById('pos-closing-force-reason')).toHaveFocus();
});
it('keeps dialog IDs unique while validation and force close are visible', async () => {
  await open();
  fireEvent.click(close());
  fireEvent.click(screen.getByTestId('pos-closing-force-close-toggle'));
  const ids = Array.from(screen.getByRole('dialog').querySelectorAll('[id]'), el => el.id);
  expect(new Set(ids).size).toBe(ids.length);
});
it('disables finalization during loading and enables it after counts load', async () => {
  setupClosingMocks();
  render(<POSClosingDialog open onOpenChange={vi.fn()} />);
  expect(close()).toBeDisabled();
  await screen.findByText('Cash');
  expect(close()).toBeEnabled();
});

it('validates the visible blind variance reason on a second finalization', async () => {
  const {getSpy, postSpy} = setupClosingMocks({blind: true, tolerance: 5000, closeThrowsBlindVarianceFirst: true});
  render(<POSClosingDialog open onOpenChange={vi.fn()} />);
  fireEvent.change(await screen.findByRole('spinbutton'), {target: {value: '120000'}});
  fireEvent.click(close());
  fireEvent.click(await screen.findByRole('button', {name: /yes, close pos/i}));
  const field = await screen.findByLabelText(/Over\/Short reason/i);
  getSpy.mockClear();
  postSpy.mockClear();

  fireEvent.click(close());
  expect(field).toHaveFocus();
  expect(field).toHaveAttribute('aria-invalid', 'true');
  expect(field).toHaveAccessibleDescription('Enter a value');
  expect(strip()).toHaveAttribute('data-severity', 'error');
  expect(screen.queryByRole('button', {name: /yes, close pos/i})).toBeNull();
  expect(getSpy).not.toHaveBeenCalled();
  expect(postSpy).not.toHaveBeenCalled();
  const ids = Array.from(screen.getByRole('dialog').querySelectorAll('[id]'), el => el.id);
  expect(new Set(ids).size).toBe(ids.length);
  expect(document.body.textContent).not.toMatch(/150,?000|Grand Total/i);

  fireEvent.change(field, {target: {value: 'Verified recount'}});
  expect(field).not.toHaveAttribute('aria-invalid');
  expect(screen.queryByTestId('pos-closing-issues-strip')).toBeNull();
  fireEvent.click(close());
  expect(await screen.findByRole('button', {name: /yes, close pos/i})).toBeVisible();
});
