import { act, renderHook } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import type { PosProfileCombined } from './pos-profile-api';
import { hasActiveShiftWindow, isOpeningExpired, useShiftState } from './shift-state';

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

it('keeps an untimed Single Shift per Business Day current with no shift_post_until and never expires on 24h age', () => {
  const now = Date.now();
  const profile = {
    business_date_state: 'current',
    shift_mode: 'Single Shift per Business Day',
    shift_max_hours: 0,
    shift_expiry_warning_minutes: 0,
    shift_started_at: '2026-12-01 06:00:00',
    shift_clock: '2026-12-02 12:00:00',
    shift_post_until: null,
    shift_clock_received_at: now,
  } as PosProfileCombined;
  expect(isOpeningExpired(profile, now)).toBe(false);
  expect(renderHook(() => useShiftState(profile)).result.current).toBe('current');
});

it('honors custom shift_max_hours and shift_expiry_warning_minutes thresholds', () => {
  const now = Date.now();
  const timedProfile = {
    business_date_state: 'current',
    shift_mode: 'Multi-Shift (Timed)',
    shift_max_hours: 12,
    shift_expiry_warning_minutes: 30,
    shift_started_at: '2026-12-01 06:00:00',
    shift_clock: '2026-12-01 18:00:01',
    shift_clock_received_at: now,
  } as PosProfileCombined;
  expect(isOpeningExpired(timedProfile, now)).toBe(true);

  // 45 minutes before deadline with 30-min warning -> still current until 15 min later
  const state = shift('2026-12-01 17:15:00', '2026-12-01 18:00:00', {
    shift_expiry_warning_minutes: 30,
  });
  expect(state.current).toBe('current');
  act(() => vi.advanceTimersByTime(15 * 60_000 + 1));
  expect(state.current).toBe('expiring');
});

it('treats shift_max_hours=0 as default 24h in Multi-Shift (Timed) mode instead of untimed', () => {
  const now = Date.now();
  const expiredMulti = {
    business_date_state: 'current',
    shift_mode: 'Multi-Shift (Timed)',
    shift_max_hours: 0,
    shift_started_at: '2026-12-01 06:00:00',
    shift_clock: '2026-12-02 07:00:00',
    shift_clock_received_at: now,
  } as PosProfileCombined;
  expect(isOpeningExpired(expiredMulti, now)).toBe(true);

  const freshMulti = {
    ...expiredMulti,
    shift_clock: '2026-12-01 08:00:00',
  } as PosProfileCombined;
  expect(isOpeningExpired(freshMulti, now)).toBe(false);
});

it('admits an untimed Single Shift per Business Day in hasActiveShiftWindow without shift_post_until', () => {
  const untimed = {
    shift_mode: 'Single Shift per Business Day',
    shift_max_hours: 0,
    shift_post_until: null,
  } as PosProfileCombined;
  expect(hasActiveShiftWindow(untimed, 'current')).toBe(true);
  expect(hasActiveShiftWindow(untimed, 'audit_overdue')).toBe(true);
  expect(hasActiveShiftWindow(untimed, 'closed')).toBe(false);
  expect(hasActiveShiftWindow(untimed, 'expired')).toBe(false);

  const missingDeadlineMulti = {
    shift_mode: 'Multi-Shift (Timed)',
    shift_max_hours: 24,
    shift_post_until: null,
  } as PosProfileCombined;
  expect(hasActiveShiftWindow(missingDeadlineMulti, 'current')).toBe(false);
});
