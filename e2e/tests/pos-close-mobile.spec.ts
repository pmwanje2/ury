import { expect, test, type Page } from '@playwright/test';
import { readFile } from 'node:fs/promises';
import { fileURLToPath } from 'node:url';

const user = 'cashier@example.test';
const profile = { name: 'Till', company: 'Hotel', currency: 'USD', owner: user, country: 'US',
  multiple_cashier: 0, enable_payment_without_printing: 1 };
const opening = { name: 'OPEN-1', pos_profile: profile.name, user, is_own: true,
  period_start_date: '2026-11-24 08:00:00' };

async function openClosing(page: Page, failed = false) {
  const root = new URL('../../ury/public/pos/', import.meta.url);
  const index = await readFile(new URL('index.html', root), 'utf8');
  const assets = index.match(/<(?:script type="module"|link rel="stylesheet")[^>]+>(?:<\/script>)?/g);
  if (!assets?.length) throw new Error('Production entry assets missing');
  const origin = 'https://floor.example.test';
  const replies: Record<string, unknown> = {
    get_logged_user: user,
    get_target_close_context: { profile, modes: [{ mode_of_payment: 'Cash', type: 'Cash' }] },
    getPosProfile: { ...profile, pos_profile: profile.name }, getPosProfileFull: profile, list_open_tills: [opening], get_open_pos_opening_entries: [opening],
    get_till_invoices: [], get_server_time: '2026-11-24T18:00:00',
    get_shift_cash_movement_totals: { by_mode: {}, pending_count: 0 },
    get_till_close_preview: { pos_opening_entry: opening.name, open_checks: [], open_checks_count: 0,
      existing_closing: failed ? { name: 'CLOSE-1', status: 'Failed', creation: '2026-11-24 18:02:45', counted: [], invoices_count: 0,
        owner: user, can_retry: true, can_reopen: true, error_message: 'Posting unavailable' } : null },
    get_shift_tip_declaration_rows: { require_tip_declaration: true, rows: [{
      user: 'server', full_name: 'Alex Server', declared_cash_tips: 0, remarks: '',
      charged_tips_collected: 10, tips_paid_from_till: 1, net_tips_payable: 9,
    }] },
  };
  await page.route('**/*', async route => {
    const url = new URL(route.request().url());
    if (url.origin !== origin) return route.abort();
    if (url.pathname.startsWith('/assets/ury/pos/')) return route.fulfill({
      path: fileURLToPath(new URL(url.pathname.slice('/assets/ury/pos/'.length), root)),
    });
    if (route.request().isNavigationRequest()) return route.fulfill({ contentType: 'text/html',
      body: '<!doctype html><meta name="viewport" content="width=device-width, initial-scale=1">' +
        assets.join('\n') + '<div id="root"></div>' });
    if (url.pathname.startsWith('/api/resource/')) return route.fulfill({
      json: { data: { ...opening, balance_details: [{ mode_of_payment: 'Cash', opening_amount: 10 }] } },
    });
    const method = url.pathname.split(/[/.]/).pop() ?? '';
    return route.fulfill({ json: { message: replies[method] ?? {} } });
  });
  await page.addInitScript(({ user, profile }) => {
    document.cookie = 'user_id=' + user + '; path=/';
    Object.assign(window, { frappe: { boot: { user: { roles: ['URY Cashier'], full_name: 'Cashier' } } }, floor_pad: { paired: false, till_open: true, central_login: false } });
    sessionStorage.setItem('posProfile:' + user, JSON.stringify(profile));
  }, { user, profile });
  await page.goto(origin + '/pos/register?close_opening=OPEN-1');
}

for (const width of [360, 390, 430]) {
  test.describe(width + 'px mobile till', () => {
    test.use({ viewport: { width, height: 844 } });
    test('reveals missing cash tips and fits the count and footer controls', async ({ page }) => {
      await openClosing(page);
      const dialog = page.getByRole('dialog');
      const tip = dialog.getByRole('spinbutton', { name: /Alex Server/i });
      await expect(tip).toBeAttached();
      const close = dialog.getByRole('button', { name: 'Close POS', exact: true });
      await expect(close).toBeEnabled();
      await close.tap();
      await expect(tip).toBeFocused();
      await expect(tip).toBeInViewport({ ratio: 1 });
      const body = page.getByTestId('pos-closing-scroll-body');
      expect(await body.evaluate(el => el.scrollWidth <= el.clientWidth)).toBe(true);
      for (const input of await page.getByTestId('pos-closing-tips-table').locator('input').all()) {
        const bounds = await input.boundingBox();
        expect(bounds!.x).toBeGreaterThanOrEqual(0);
        expect(bounds!.x + bounds!.width).toBeLessThanOrEqual(width);
      }
      const footer = page.getByTestId('pos-closing-footer');
      expect((await footer.boundingBox())!.height).toBeLessThanOrEqual(136);
      for (const button of await footer.getByRole('button').all()) {
        expect((await button.boundingBox())!.height).toBeGreaterThanOrEqual(44);
      }
    });
    test('keeps failed closing recovery in the mobile action group', async ({ page }) => {
      await openClosing(page, true);
      await expect(page.getByTestId('pos-closing-existing-closing')).toHaveAttribute('data-status', 'Failed');
      await expect(page.getByTestId('pos-closing-footer-actions').getByRole('button', { name: /retry consolidation/i })).toBeVisible();
      await expect(page.getByTestId('pos-closing-force-close-toggle')).toHaveCount(0);
    });
  });
}
