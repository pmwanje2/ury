import { render, fireEvent, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { call } from '@ury/core';
import ReceiptCalibrationCard from './ReceiptCalibrationCard';

vi.mock('@ury/core', () => ({ call: { get: vi.fn(), post: vi.fn() } }));
const saved = { paper_width: '80mm', printable_width_mm: 68, horizontal_offset_mm: 0, can_edit: true, offset_limit: 6, bounds: {
  '80mm': { default: 68, min: 58, max: 72 }, '58mm': { default: 44, min: 38, max: 48 }, A4: { default: 190, min: 150, max: 200 },
} };
beforeEach(() => {
  vi.clearAllMocks();
  vi.mocked(call.get).mockResolvedValue({ message: saved });
  vi.mocked(call.post).mockResolvedValue({ message: '<html></html>' });
});

afterEach(() => {
  for (const frame of document.querySelectorAll('iframe')) {
    frame.contentWindow?.dispatchEvent(new Event('afterprint'));
    frame.remove();
  }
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

it('saves manager settings and cleans up the frame after printing', async () => {
  render(<ReceiptCalibrationCard posProfile="Till" />);
  await screen.findByRole('combobox');
  vi.mocked(call.post).mockResolvedValueOnce({ message: saved });
  fireEvent.click(screen.getByRole('button', { name: /save calibration/i }));
  expect(await screen.findByText('Calibration saved.')).toBeVisible();
  expect(call.post).toHaveBeenCalledWith(expect.stringMatching(/save_receipt_calibration$/), {
    pos_profile: 'Till', paper_width: '80mm', printable_width_mm: 68, horizontal_offset_mm: 0,
  });
  fireEvent.click(screen.getByRole('button', { name: /print alignment/i }));
  const frame = await screen.findByTitle('Print Alignment Test Slip', {}, { timeout: 1000 });
  const win = (frame as HTMLIFrameElement).contentWindow!;
  vi.spyOn(win, 'focus').mockImplementation(() => {});
  const print = vi.spyOn(win, 'print').mockImplementation(() => {});
  fireEvent.load(frame);
  expect(print).toHaveBeenCalled();
  win.dispatchEvent(new Event('afterprint'));
  expect(frame).not.toBeInTheDocument();
});

it.each([
  ['A4', 200, 6, 178, false],
  ['80mm', 72, -6, 68, true],
] as const)('uses the effective safe width for %s', async (paper, width, offset, effective, warning) => {
  render(<ReceiptCalibrationCard posProfile="Till" />);
  const selector = await screen.findByRole('combobox');
  fireEvent.change(selector, { target: { value: paper } });
  fireEvent.change(screen.getByRole('spinbutton'), { target: { value: String(width) } });
  const nudge = screen.getByRole('button', { name: offset < 0 ? /left/i : /right/i });
  for (let i = 0; i < 12; i++) fireEvent.click(nudge);
  const label = screen.getByText(effective + ' mm');
  expect(label.parentElement).toHaveStyle({ width: effective + 'mm' });
  expect(Boolean(screen.queryByText(/enters the shaded printer margin/i))).toBe(warning);
  if (paper === '80mm') expect(screen.getByText(/Select 80mm Receipt roll/)).toBeVisible();
});
