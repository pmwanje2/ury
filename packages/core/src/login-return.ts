/** A return destination must be an absolute path inside this app, outside its login route. */
export function loginReturnTarget(base: '/mosaic' | '/urypos' | '/ury/serve', destination: unknown): string {
  if (typeof destination !== 'string' || /[\u0000-\u001f\u007f]/.test(destination)) return base;
  const path = destination.split(/[?#]/, 1)[0];
  if (path !== base && !path.startsWith(base + '/')) return base;
  // Reject ambiguous separators and double encoding before decoding path segments.
  if (/\\|\/\/|%(?:2f|5c|25)/i.test(path)) return base;
  try {
    const segments = decodeURIComponent(path.slice(base.length)).split('/');
    if (segments.some(segment => segment === '.' || segment === '..')) return base;
    if (segments[1]?.toLowerCase() === 'login') return base;
  } catch {
    return base;
  }
  // Vue Router needs a leading slash even when only a query or hash follows the base.
  if (path === base && destination !== base) return base + '/' + destination.slice(base.length);
  return destination === base + '/' ? base : destination;
}
