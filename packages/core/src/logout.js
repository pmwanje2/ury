import { postLogout } from './frappe/floor-request';
import { clearAppStorage, purgeOfflineSession } from './storage';
import { navigateToLogoutSeam } from './logout-seam';

export async function logout({ includeMosaicStrikes = false, floorUser, navigate = !floorUser, redirectTo } = {}) {
  await postLogout(floorUser);
  clearAppStorage({ includeMosaicStrikes });
  await purgeOfflineSession();
  if (navigate) {
    navigateToLogoutSeam(redirectTo);
  }
}
