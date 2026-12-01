import { act, renderHook } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import type { PosProfileCombined } from './pos-profile-api';
import { useShiftState } from './shift-state';

afterEach(() => vi.useRealTimers());

function shift(clock: string, deadline: string, extra = {}) {
  vi.useFakeTimers();
  const profile = {
    business_date_state: 'current', shift_clock: clock, shift_post_until: deadline,
    shift_clock_received_at: Date.now(), ...extra,
  } as PosProfileCombined;
  return renderHook(() => useShiftState(profile)).result;
}

it('expires at the first representable instant after a submillisecond server sample', () => {
  const state = shift('2026-12-01 23:59:59.999999', '2026-12-02 00:00:00');
  expect(state.current).toBe('expiring');
  act(() => vi.advanceTimersByTime(1));
  expect(state.current).toBe('expired');
});

it('moves from current through day close due to expiring and expired on an untouched till', () => {
  const state = shift('2026-12-01 03:59:59', '2026-12-02 00:00:00', {
    business_date_lagging_at: '2026-12-01 04:00:00',
  });
  expect(state.current).toBe('current');
  act(() => vi.advanceTimersByTime(1000));
  expect(state.current).toBe('lagging');
  act(() => vi.advanceTimersByTime(19 * 3600000 + 1));
  expect(state.current).toBe('expiring');
  act(() => vi.advanceTimersByTime(3600000 - 1));
  expect(state.current).toBe('expired');
});

it('preserves audit closure after a deadline', () => {
  expect(shift('2026-12-02 00:01:00', '2026-12-02 00:00:00', {business_date_state: 'closed'}).current).toBe('closed');
});

it('treats a failed server clock as unknown', () => {
  expect(shift('invalid', '2026-12-02 00:00:00').current).toBe('unknown');
});
