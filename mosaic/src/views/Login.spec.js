import { afterEach, expect, it, vi } from 'vitest';
import { mount, flushPromises } from '@vue/test-utils';
import Login from './Login.vue';

afterEach(() => vi.unstubAllGlobals());

it.each([['/mosaic/Kitchen', '/mosaic/Kitchen'], ['//outside.test', '/mosaic']])(
  'starts central sign-in for %s on click', async (redirect, target) => {
    const location = { replace: vi.fn(), assign: vi.fn() };
    vi.stubGlobal('window', { frappe: { boot: { central_login: true } }, location, csrf_token: 'csrf' });
    const request = vi.fn().mockResolvedValue(new Response(JSON.stringify({ message: { auth_url: 'https://id.test/auth' } })));
    vi.stubGlobal('fetch', request);
    const wrapper = mount(Login, { global: { mocks: { $route: { query: { redirect } } }, provide: { $auth: {} } } });
    expect(location.replace).not.toHaveBeenCalled();
    expect(wrapper.findAll('button')).toHaveLength(1);
    expect(wrapper.get('button').text()).toBe('Sign in with MAX\\MUS');
    expect(wrapper.findAll('input')).toHaveLength(0);
    expect(request).not.toHaveBeenCalled();
    wrapper.get('button').element.click();
    await flushPromises();
    const [url, options] = request.mock.calls[0];
    expect(url).toBe('/api/method/ury.www.mosaic.start_central_sso');
    expect(options.method).toBe('POST');
    expect(new URLSearchParams(options.body).get('redirect_to')).toBe(target);
    expect(location.assign).toHaveBeenCalledExactlyOnceWith('https://id.test/auth');
  }
);
