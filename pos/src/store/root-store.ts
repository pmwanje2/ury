import { onProfilePairing } from './profile-pairing';
import { clearPendingBillJobs } from '../lib/pending-bill-jobs';
import { create } from 'zustand';
import { createAuthSlice, AuthSlice } from './slices/auth-slice';
import { createConfigSlice, ConfigSlice } from './slices/config-slice';
import { createOrdersSlice, OrdersSlice } from './slices/orders-slice';

export type RootState = AuthSlice & ConfigSlice & OrdersSlice;

export const useRootStore = create<RootState>()((...args) => ({
  ...createAuthSlice(...args),
  ...createConfigSlice(...args),
  ...createOrdersSlice(...args),
}));

onProfilePairing(update => {
  const { user, posProfile } = useRootStore.getState();
  const retained = update(posProfile, user?.name);
  if (retained !== posProfile) useRootStore.setState({ posProfile: retained });
});

useRootStore.subscribe((state, previous) => {
  if (previous.user && previous.user.name !== state.user?.name) clearPendingBillJobs();
});
