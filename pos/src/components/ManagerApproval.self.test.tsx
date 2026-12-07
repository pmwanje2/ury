import { fireEvent, render, screen } from '@testing-library/react';
import { expect, it, vi } from 'vitest';
import ManagerApproval from './ManagerApproval';
import * as api from '../lib/override-api';

const props = {open: true, privilege: 'reprint_bill', reference: 'INV', claim: {}, posProfile: 'Till',
  summaryLines: [], onApproved: vi.fn(), onCancel: vi.fn()};
const reasons = [{code: 'REPRINT-GUEST', description: 'Guest request', requires_note: 1, applies_to: []}];

it('requires four characters and confirms a self reprint without credentials', async () => {
  const authorize = vi.spyOn(api, 'authoriseOverride');
  vi.spyOn(api, 'listApprovers').mockResolvedValue([]);
  vi.spyOn(api, 'getPrivilegePolicy').mockResolvedValue(null as never);
  render(<ManagerApproval {...props} reasons={reasons} approverMode="self" />);
  fireEvent.change(await screen.findByRole('combobox', {name: /reason/i}), {target: {value: 'REPRINT-GUEST'}});
  expect(screen.queryByTestId('manager-pin-display')).toBeNull();
  expect(screen.getAllByRole('combobox')).toHaveLength(1);
  const note = screen.getByRole('textbox');
  const confirm = screen.getByRole('button', {name: /approve|confirm/i});
  fireEvent.change(note, {target: {value: 'abc'}});
  expect(confirm).toBeDisabled();
  fireEvent.change(note, {target: {value: 'abcd'}});
  fireEvent.click(confirm);
  expect(props.onApproved).toHaveBeenCalledWith({reason: 'REPRINT-GUEST', reasonNote: 'abcd'});
  expect(authorize).not.toHaveBeenCalled();
});

it('defaults to the manager selector and PIN', async () => {
  vi.spyOn(api, 'listApprovers').mockResolvedValue([{user: 'mgr', full_name: 'Manager'}]);
  vi.spyOn(api, 'getPrivilegePolicy').mockResolvedValue(null as never);
  render(<ManagerApproval {...props} />);
  expect(await screen.findByTestId('manager-pin-display')).toBeVisible();
  expect(screen.getByRole('combobox', {name: /manager/i})).toBeVisible();
});
