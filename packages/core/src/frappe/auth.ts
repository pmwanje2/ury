import { postLogout } from './floor-request';
import { gatewayStatusOf } from '../gateway-status';
import { db, auth, NETWORK_FAILURE_MARK } from './client';
import { clearAppStorage, purgeOfflineSession } from '../storage';
import { navigateToLogoutSeam } from '../logout-seam';

type LoggedUserResponse = string | null;

interface UserDoc {
  name: string;
  full_name: string;
  roles: Array<{
    name: string;
    role: string;
    parent: string;
  }>;
}

// True only for the client's tagged "no HTTP answer" shape. 401/403 keep
// their httpStatus; other TypeErrors and messages are not offline.
export function isNetworkFailure(error: unknown): boolean {
  if (!error || typeof error !== 'object') return false;
  const failure = error as Record<string, unknown>;
  return failure.httpStatus === 0 && failure[NETWORK_FAILURE_MARK] === true;
}

// Transport failure or a gateway page (502/503/504/52x). 401/403/500 stay answers.
export function isLinkDown(error: unknown): boolean {
  // Native fetch rejects with browser-specific TypeErrors before an HTTP response exists.
  if (error instanceof TypeError && /^(Failed to fetch|Load failed|NetworkError when attempting to fetch resource\.?)$/i.test(error.message)) return true;
  return isNetworkFailure(error) || gatewayStatusOf(error) !== null;
}

export interface LoggedUserResult {
  user: LoggedUserResponse;
  networkFailure: boolean;
}

export const readLoggedUser = async (): Promise<LoggedUserResult> => {
  try {
    const response = await auth.getLoggedInUser();
    return { user: (response as LoggedUserResponse) || null, networkFailure: false };
  } catch (error) {
    console.error('Error getting logged user:', error);
    return { user: null, networkFailure: isLinkDown(error) };
  }
};

export const getLoggedUser = async (): Promise<LoggedUserResponse> => (await readLoggedUser()).user;

export const getUserRoles = async (email: string): Promise<{ roles: string[]; full_name: string }> => {
  try {
    // Prefer frappe.boot session data: it reflects the user's *effective* roles
    // (including roles granted outside the User doctype's persisted "Has Role"
    // child table, e.g. Administrator). A fresh db.getDoc('User', email) call
    // reads that child table directly, which is not guaranteed to be populated
    // the same way the session boot's role list is.
    // @ts-ignore - frappe boot shape isn't typed here
    const boot = (window as any)?.frappe?.boot;
    const bootRoles: string[] = boot?.user?.roles || boot?.user_roles || [];
    const bootFullName: string = boot?.user?.full_name || boot?.user_info?.[email]?.fullname || '';

    let roles: string[] = bootRoles;
    let full_name: string = bootFullName;

    // Fall back to (and merge with) the persisted User doctype when boot data
    // is unavailable or incomplete, e.g. when looking up a user other than the
    // current session user, or when frappe.boot hasn't loaded yet.
    if (!roles.length || !full_name) {
      const userDoc = await db.getDoc<UserDoc>('User', email);

      if (!roles.length && userDoc?.roles) {
        roles = userDoc.roles.map(role => role.role);
      }
      if (!full_name && userDoc?.full_name) {
        full_name = userDoc.full_name;
      }
    }

    return { roles, full_name };
  } catch (error) {
    console.error('Error getting user details:', error);
    return { roles: [], full_name: '' };
  }
};

export const login = async (username: string, password: string): Promise<void> => {
  await auth.loginWithUsernamePassword({ username, password });
};

export interface LogoutOptions {
  navigate?: boolean;
  redirectTo?: string;
}

export const logout = async (floorUser?: string, options?: LogoutOptions) => {
  try {
    const result = floorUser ? await postLogout(floorUser) : await auth.logout();
    // The POS worker must stop serving the old user's cached reads before navigation.
    clearAppStorage();
    await purgeOfflineSession();
    if (options?.navigate ?? !floorUser) {
      navigateToLogoutSeam(options?.redirectTo);
    }
    return result;
  }catch(e){
    if (floorUser && e instanceof Error && e.message === 'URY_FLOOR_SESSION_MISMATCH') throw e;
    console.error('Error logging out:', e);
    return false;
  }
}

