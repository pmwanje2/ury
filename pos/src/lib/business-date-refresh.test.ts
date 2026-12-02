import { act, renderHook } from '@testing-library/react';
import { expect, it, vi } from 'vitest';
import { useBusinessDateRefresh } from './business-date-refresh';

const mocks = vi.hoisted(() => ({get: vi.fn(), on: vi.fn(), off: vi.fn()}));
vi.mock('@ury/core', () => ({call: {get: mocks.get}}));
vi.mock('./realtime', () => ({getRealtimeSocket: async () => mocks}));

it('debounces branch events and removes both subscriptions on unmount', async () => {
  vi.useFakeTimers();
  try {
    mocks.get.mockResolvedValue({message: {business_date_state: 'current'}});
    const {unmount} = renderHook(() => useBusinessDateRefresh('Till', 'West'));
    await act(async () => {});
    const update = mocks.on.mock.calls.find(([event]) => event === 'business_date_update_West')![1];
    await act(async () => { update(); update(); vi.advanceTimersByTime(499); });
    expect(mocks.get).toHaveBeenCalledTimes(1);
    await act(async () => vi.advanceTimersByTime(1));
    expect(mocks.get).toHaveBeenCalledTimes(2);
    unmount();
    expect(mocks.off).toHaveBeenCalledWith('business_date_update_West', update);
    expect(mocks.off).toHaveBeenCalledWith('kamra_business_date_rolled', expect.any(Function));
  } finally { vi.useRealTimers(); }
});
