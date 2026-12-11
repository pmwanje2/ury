export const PLATFORM_LOGOUT_PATH = '/login';
export const POS_LOGOUT_SEAM_PATH = '/login?redirect-to=/pos&signed-out=1';

/**
 * Resolve the L0 platform RP-logout seam URL matching maximus_branding.sign_out.
 * - /pos (and /pos/*) uses /login?redirect-to=/pos&signed-out=1 so SSO sessions
 *   end at Keycloak and return straight to /pos, while password sessions bounce
 *   locally to /pos with zero Keycloak hop.
 * - All other URY surfaces (/ury/serve, /mosaic, /urypos, /ury) use /login so
 *   maximus_branding ends Keycloak cleanly and returns to /login (allowlisted;
 *   zero Invalid redirect uri).
 */
export function platformLogoutUrl(pathname?: string): string {
  const path = pathname ?? (typeof window !== 'undefined' ? window.location?.pathname || '' : '');
  if (path === '/pos' || path.startsWith('/pos/')) {
    return POS_LOGOUT_SEAM_PATH;
  }
  return PLATFORM_LOGOUT_PATH;
}

export function navigateToLogoutSeam(target?: string): boolean {
  if (typeof window === 'undefined' || !window.location) return false;
  const destination = target ?? platformLogoutUrl();
  try {
    if (typeof window.location.replace === 'function') {
      window.location.replace(destination);
      return true;
    }
    if (typeof window.location.assign === 'function') {
      window.location.assign(destination);
      return true;
    }
    window.location.href = destination;
    return true;
  } catch {
    return false;
  }
}
