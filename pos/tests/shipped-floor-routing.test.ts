import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { describe, expect, it } from 'vitest';

const html = readFileSync('../ury/www/pos.html', 'utf8');
const page = new DOMParser().parseFromString(html, 'text/html');
const entry = page.querySelector('script[type="module"][src]')?.getAttribute('src');
const prefix = '/assets/ury/pos/';
if (!entry?.startsWith(prefix)) throw new Error('Missing shipped POS entry');
const bundle = readFileSync(resolve('../ury/public/pos', entry.slice(prefix.length)), 'utf8');

// Match stable application strings at each navigation site, allowing Rollup
// to rename locals and to share the floor-home constant between both exits.
function replaceTarget(pattern: RegExp) {
  const target = bundle.match(pattern)?.[1];
  if (!target || target.startsWith('"')) return target;
  return bundle.match(new RegExp(`(?:^|[,; ])${target.replaceAll('$', '\\$')}=("[^"]*")`))?.[1];
}

describe(`shipped floor navigation in ${entry}`, () => {
  it('opens POS home after verified PIN login', () => {
    expect(bundle.match(/"floor_pin\.login_failed"\)\);await [^;{}]+?[,;](window\.location\.[^}]+)/)?.[1])
      .toBe('window.location.replace("/pos")');
  });

  it('opens POS home when the floor tab locks or signs out', () => {
    expect(replaceTarget(/window\.dispatchEvent\(new Event\([\w$]+\)\),window\.location\.replace\(([^)]+)\)/)).toBe('"/pos"');
    expect(replaceTarget(/window\.location\.replace\(([^)]+)\)[);]*,?[\w$]+\?"signed_out":"logout_failed"/)).toBe('"/pos"');
  });

  it('routes non-PIN logout through the platform /login seam with zero client-side IdP URL builder', () => {
    expect(bundle).toContain('"/login?redirect-to=/pos&signed-out=1"');
    expect(bundle).not.toContain('idp_logout_url');
    expect(bundle).not.toContain('ury_floor_idp_logout_state');
    expect(bundle).not.toContain('/protocol/openid-connect/logout');
  });
});
