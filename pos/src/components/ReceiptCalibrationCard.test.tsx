import { render, fireEvent, screen, waitFor } from '@testing-library/react';
import { beforeEach, expect, it, vi } from 'vitest';
import { call } from '@ury/core';
import ReceiptCalibrationCard from './ReceiptCalibrationCard';

vi.mock('@ury/core', () => ({ call: { get: vi.fn(), post: vi.fn() } }));
const saved = { paper_width: '80mm', printable_width_mm: 68, horizontal_offset_mm: 0, can_edit: true };
beforeEach(() => {
  vi.clearAllMocks();
  vi.mocked(call.get).mockResolvedValue({ message: saved });
  vi.mocked(call.post).mockResolvedValue({ message: '<html></html>' });
});

it('changes paper defaults, bounds nudges and prints the current settings', async () => {
  render(<ReceiptCalibrationCard posProfile="Till" />);
  const paper = await screen.findByRole('combobox');
  const width = screen.getByRole('spinbutton');
  expect(width).toHaveValue(68);
  fireEvent.change(paper, { target: { value: '58mm' } });
  expect(width).toHaveValue(44);
  fireEvent.change(paper, { target: { value: '80mm' } });
  expect(width).toHaveValue(68);
  const left = screen.getByRole('button', { name: /left/i });
  const right = screen.getByRole('button', { name: /right/i });
  const center = screen.getByRole('button', { name: /center/i });
  fireEvent.click(left);
  expect(screen.getByText('-0.5 mm')).toBeVisible();
  for (let i = 0; i < 15; i++) fireEvent.click(left);
  expect(left).toBeDisabled();
  fireEvent.click(center);
  for (let i = 0; i < 15; i++) fireEvent.click(right);
  expect(right).toBeDisabled();
  fireEvent.click(center);
  fireEvent.click(right);
  expect(screen.getByText('+0.5 mm')).toBeVisible();
  expect(screen.getByRole('button', { name: /save calibration/i })).toBeEnabled();
  fireEvent.click(screen.getByRole('button', { name: /print alignment/i }));
  await waitFor(() => expect(call.post).toHaveBeenCalledWith(expect.stringMatching(/get_alignment_test_slip_html$/), {
    pos_profile: 'Till', paper_width: '80mm', printable_width_mm: 68, horizontal_offset_mm: 0.5,
  }));
});

it('keeps cashier settings read-only and prints saved calibration', async () => {
  vi.mocked(call.get).mockResolvedValue({ message: { ...saved, can_edit: false } });
  render(<ReceiptCalibrationCard posProfile="Till" />);
  expect(await screen.findByRole('combobox')).toBeDisabled();
  expect(screen.getByRole('button', { name: /save calibration/i })).toBeDisabled();
  fireEvent.click(screen.getByRole('button', { name: /print alignment/i }));
  await waitFor(() => expect(call.post).toHaveBeenCalledWith(expect.stringMatching(/get_alignment_test_slip_html$/), { pos_profile: 'Till' }));
});
