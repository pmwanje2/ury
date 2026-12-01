import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { expect, it } from 'vitest';

it('serves one compiled POS entry with shift handling, modifiers and side panes', () => {
  const app = resolve(process.cwd(), '../ury');
  const html = readFileSync(resolve(app, 'public/pos/index.html'), 'utf8');
  expect(html).toBe(readFileSync(resolve(app, 'www/pos.html'), 'utf8'));
  const entry = html.match(/<script type="module"[^>]+src="\/assets\/ury\/pos\/(assets\/[^"]+)"/)?.[1];
  expect(entry).toBeTruthy();
  const bundle = readFileSync(resolve(app, 'public/pos', entry!), 'utf8');
  for (const feature of ['floor.expired_send', 'custom_modifiers_json', 'ury:side-pane:v1:', 'checks.mode86']) {
    expect(bundle.includes(feature), feature).toBe(true);
  }
});
