import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi, beforeEach, afterEach } from 'vitest';
import LoginScreen from './LoginScreen';
import en from '../i18n/locales/en.json';
import fr from '../i18n/locales/fr.json';
import es from '../i18n/locales/es.json';
import ar from '../i18n/locales/ar.json';

const mockLoginWithCredentials = vi.fn();
const mockCallPost = vi.hoisted(() => vi.fn());

vi.mock('@ury/core', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@ury/core')>();
  return {
    ...actual,
    call: {
      ...actual.call,
      post: mockCallPost,
    },
  };
});

vi.mock('../store/root-store', () => ({
  useRootStore: () => ({
    loginWithCredentials: mockLoginWithCredentials,
  }),
}));

vi.mock('../i18n', () => ({
  t: (key: string, params?: Record<string, string | number>) =>
    params?.name ? `${key}:${params.name}` : key,
}));

function stubLocation(pathname = '/ury/serve', search = '', hash = '') {
  const assign = vi.fn();
  const replace = vi.fn();
  const reload = vi.fn();
  const browserWindow = window;
  vi.stubGlobal(
    'window',
    new Proxy(browserWindow, {
      get(target, key) {
        if (key === 'location') {
          return {
            pathname,
            search,
            hash,
            origin: target.location.origin,
            href: `${target.location.origin}${pathname}${search}${hash}`,
            assign,
            replace,
            reload,
          };
        }
        return Reflect.get(target, key, target);
      },
    }),
  );
  return { assign, replace, reload };
}

describe('LoginScreen', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.stubGlobal('frappe', { boot: { central_login: false } });
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('renders login form elements with mobile-friendly attributes', () => {
    render(<LoginScreen />);

    const usernameInput = screen.getByLabelText('login.username');
    const passwordInput = screen.getByLabelText('login.password');
    const submitBtn = screen.getByRole('button', { name: 'login.login' });

    expect(usernameInput).toBeInTheDocument();
    expect(passwordInput).toBeInTheDocument();
    expect(submitBtn).toBeInTheDocument();

    // Tap target & font size classes for mobile
    expect(usernameInput.className).toContain('text-base');
    expect(usernameInput.className).toContain('h-11');
    expect(passwordInput.className).toContain('text-base');
    expect(passwordInput.className).toContain('h-11');
    expect(submitBtn.className).toContain('h-11');
  });

  it('validates empty inputs and shows error banner', async () => {
    render(<LoginScreen />);
    const form = screen.getByRole('button', { name: 'login.login' }).closest('form');
    fireEvent.submit(form!);

    await waitFor(() => {
      const alert = screen.getByRole('alert');
      expect(alert).toHaveTextContent('login.error_empty');
    });
    expect(mockLoginWithCredentials).not.toHaveBeenCalled();
  });

  it('calls loginWithCredentials with entered username and password', async () => {
    mockLoginWithCredentials.mockResolvedValueOnce(undefined);
    const user = userEvent.setup();
    render(<LoginScreen />);

    const usernameInput = screen.getByLabelText('login.username');
    const passwordInput = screen.getByLabelText('login.password');
    const submitBtn = screen.getByRole('button', { name: 'login.login' });

    await user.type(usernameInput, 'waiter@ury.com');
    await user.type(passwordInput, 'secret123');
    await user.click(submitBtn);

    expect(mockLoginWithCredentials).toHaveBeenCalledWith('waiter@ury.com', 'secret123');
  });

  it('displays error message when login fails', async () => {
    mockLoginWithCredentials.mockRejectedValueOnce(new Error('Invalid password'));
    const user = userEvent.setup();
    render(<LoginScreen />);

    const usernameInput = screen.getByLabelText('login.username');
    const passwordInput = screen.getByLabelText('login.password');
    const submitBtn = screen.getByRole('button', { name: 'login.login' });

    await user.type(usernameInput, 'waiter@ury.com');
    await user.type(passwordInput, 'wrongpass');
    await user.click(submitBtn);

    await waitFor(() => {
      const alert = screen.getByRole('alert');
      expect(alert).toHaveTextContent('Invalid password');
    });
  });

  it('toggles password visibility when clicking eye button', async () => {
    const user = userEvent.setup();
    render(<LoginScreen />);

    const passwordInput = screen.getByLabelText('login.password');
    expect(passwordInput).toHaveAttribute('type', 'password');

    const toggleBtn = screen.getByRole('button', { name: /show password/i });
    await user.click(toggleBtn);
    expect(passwordInput).toHaveAttribute('type', 'text');

    const hideBtn = screen.getByRole('button', { name: /hide password/i });
    await user.click(hideBtn);
    expect(passwordInput).toHaveAttribute('type', 'password');
  });
});

it('names the configured site on the staff sign-in screen', () => {
  vi.stubGlobal('frappe', { boot: { ury_brand: { name: 'Sample site', logo: '/files/sample.png' } } });
  try {
    render(<LoginScreen />);
    expect(screen.getByRole('heading')).toHaveTextContent('Sample site');
    expect(document.querySelector('img')).toHaveAttribute('src', '/files/sample.png');
  } finally {
    vi.unstubAllGlobals();
  }
});

describe('URY-4: /ury/serve MAX\\MUS sign-in (P2-6, S01)', () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it.each([
    ['/ury/serve', '', '/ury/serve'],
    ['/ury/serve/table/T4', '?room=Main', '/ury/serve/table/T4?room=Main'],
    ['/outside', '', '/ury/serve'],
  ] as const)(
    'shows only Sign in with MAX\\MUS (hiding password form) under central_login=true and posts start_central_sso for %s',
    async (pathname, search, expectedRedirect) => {
      const { assign, replace } = stubLocation(pathname, search);
      vi.stubGlobal('frappe', {
        boot: {
          central_login: true,
          disable_user_pass_login: 1,
          social_logins: [{ name: 'maximus', provider_name: 'MAX\\MUS' }],
        },
      });
      mockCallPost.mockResolvedValueOnce({
        message: { auth_url: 'https://auth.example.test/authorize?prompt=login&state=serve-1' },
      });

      const { container } = render(<LoginScreen />);

      expect(container.querySelectorAll('input, form')).toHaveLength(0);
      const ssoButton = screen.getByRole('button', { name: 'login.provider:MAX\\MUS' });
      expect(ssoButton).toBeEnabled();
      expect(screen.getByRole('button', { name: 'login.sign_out_idp:MAX\\MUS' })).toBeEnabled();

      fireEvent.click(ssoButton);
      await waitFor(() => {
        expect(mockCallPost).toHaveBeenCalledExactlyOnceWith('ury.www.serve.start_central_sso', {
          redirect_to: expectedRedirect,
        });
        expect(assign).toHaveBeenCalledExactlyOnceWith(
          'https://auth.example.test/authorize?prompt=login&state=serve-1',
        );
      });
      expect(replace).not.toHaveBeenCalled();
    },
  );

  it('posts ury.www.serve.start_device_idp_logout and navigates to the validated https:// IdP logout URL on walk-away recovery', async () => {
    const idpLogoutUrl =
      'https://auth.example.test/realms/maximus/protocol/openid-connect/logout?client_id=pos-client&post_logout_redirect_uri=https%3A%2F%2Fserve.example.test%2Flogin';
    const { assign, replace } = stubLocation('/ury/serve');
    vi.stubGlobal('frappe', {
      boot: {
        central_login: true,
        disable_user_pass_login: 1,
        social_logins: [{ name: 'maximus', provider_name: 'MAX\\MUS' }],
      },
    });
    mockCallPost.mockResolvedValueOnce({ message: { logout_url: idpLogoutUrl } });

    render(<LoginScreen />);
    const deviceSignOut = screen.getByRole('button', { name: 'login.sign_out_idp:MAX\\MUS' });
    fireEvent.click(deviceSignOut);

    await waitFor(() => {
      expect(mockCallPost).toHaveBeenCalledExactlyOnceWith('ury.www.serve.start_device_idp_logout');
      expect(assign).toHaveBeenCalledExactlyOnceWith(idpLogoutUrl);
    });
    expect(replace).not.toHaveBeenCalled();
  });

  it.each([
    ['POST fails', () => mockCallPost.mockRejectedValueOnce(new Error('Provider error'))],
    ['logout_url is null', () => mockCallPost.mockResolvedValueOnce({ message: { logout_url: null } })],
    ['logout_url is empty', () => mockCallPost.mockResolvedValueOnce({ message: { logout_url: '' } })],
    ['logout_url is non-https', () => mockCallPost.mockResolvedValueOnce({ message: { logout_url: 'http://auth.example.test/logout' } })],
    ['logout_url is relative', () => mockCallPost.mockResolvedValueOnce({ message: { logout_url: '/login' } })],
  ] as const)(
    'shows localized error alert without navigating when start_device_idp_logout hits %s',
    async (_label, arrange) => {
      const { assign, replace } = stubLocation('/ury/serve');
      vi.stubGlobal('frappe', {
        boot: {
          central_login: true,
          disable_user_pass_login: 1,
          social_logins: [{ name: 'maximus', provider_name: 'MAX\\MUS' }],
        },
      });
      arrange();

      render(<LoginScreen />);
      const ssoButton = screen.getByRole('button', { name: 'login.provider:MAX\\MUS' });
      const deviceSignOut = screen.getByRole('button', { name: 'login.sign_out_idp:MAX\\MUS' });
      fireEvent.click(deviceSignOut);

      await waitFor(() => {
        expect(screen.getByRole('alert')).toHaveTextContent('login.idp_logout_failed');
        expect(ssoButton).toBeEnabled();
        expect(deviceSignOut).toBeEnabled();
      });
      expect(assign).not.toHaveBeenCalled();
      expect(replace).not.toHaveBeenCalled();
    },
  );

  it('disables Sign in with MAX\\MUS and hides password form when central_login=true but maximus provider is unavailable', () => {
    vi.stubGlobal('frappe', {
      boot: {
        central_login: true,
        disable_user_pass_login: 1,
        social_logins: [],
      },
    });

    const { container } = render(<LoginScreen />);
    expect(container.querySelectorAll('input, form')).toHaveLength(0);
    const ssoButton = screen.getByRole('button', { name: 'login.provider:MAX\\MUS' });
    expect(ssoButton).toBeDisabled();
    expect(screen.getByRole('status')).toHaveTextContent('login.provider_unavailable');
    expect(screen.queryByRole('button', { name: 'login.sign_out_idp:MAX\\MUS' })).toBeNull();
  });

  it('shows Sign in with MAX\\MUS alongside the username/password form when central_login=false and maximus is enabled', async () => {
    const { assign } = stubLocation('/ury/serve');
    vi.stubGlobal('frappe', {
      boot: {
        central_login: false,
        disable_user_pass_login: 0,
        social_logins: [{ name: 'maximus', provider_name: 'MAX\\MUS' }],
      },
    });
    mockCallPost.mockResolvedValueOnce({
      message: { auth_url: 'https://auth.example.test/authorize?prompt=login&state=serve-mixed' },
    });

    render(<LoginScreen />);

    const ssoButton = screen.getByRole('button', { name: 'login.provider:MAX\\MUS' });
    expect(ssoButton).toBeEnabled();
    expect(screen.getByLabelText('login.username')).toBeInTheDocument();
    expect(screen.getByLabelText('login.password')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'login.login' })).toBeInTheDocument();

    fireEvent.click(ssoButton);
    await waitFor(() => {
      expect(mockCallPost).toHaveBeenCalledExactlyOnceWith('ury.www.serve.start_central_sso', {
        redirect_to: '/ury/serve',
      });
      expect(assign).toHaveBeenCalledExactlyOnceWith(
        'https://auth.example.test/authorize?prompt=login&state=serve-mixed',
      );
    });
  });

  it('keeps username/password login unchanged without MAX\\MUS button when central_login=false and maximus is disabled', () => {
    vi.stubGlobal('frappe', {
      boot: {
        central_login: false,
        disable_user_pass_login: 0,
        social_logins: [],
      },
    });

    render(<LoginScreen />);
    expect(screen.queryByRole('button', { name: /login\.provider/ })).toBeNull();
    expect(screen.getByLabelText('login.username')).toBeInTheDocument();
    expect(screen.getByLabelText('login.password')).toBeInTheDocument();
  });

  it('shows an error alert and re-enables MAX\\MUS sign-in when start_central_sso fails', async () => {
    vi.stubGlobal('frappe', {
      boot: {
        central_login: true,
        social_logins: [{ name: 'maximus', provider_name: 'MAX\\MUS' }],
      },
    });
    mockCallPost.mockRejectedValueOnce(new Error('Provider error'));

    render(<LoginScreen />);
    const ssoButton = screen.getByRole('button', { name: 'login.provider:MAX\\MUS' });
    fireEvent.click(ssoButton);

    await waitFor(() => {
      expect(screen.getByRole('alert')).toHaveTextContent('login.sso_failed');
      expect(ssoButton).toBeEnabled();
    });
  });

  it.each([
    ['central_login=null', { boot: { central_login: null, disable_user_pass_login: null, social_logins: [] } }],
    ['empty boot omitting policy keys', { boot: {} }],
    ['missing frappe global', undefined],
  ] as const)(
    'fails closed with Retry and zero password inputs when %s',
    (_label, frappeGlobal) => {
      const { reload } = stubLocation('/ury/serve');
      vi.stubGlobal('frappe', frappeGlobal);

      const { container } = render(<LoginScreen />);
      expect(container.querySelectorAll('input, form')).toHaveLength(0);
      expect(screen.getByRole('status')).toHaveTextContent('login.policy_unavailable');
      const retryBtn = screen.getByRole('button', { name: 'login.retry' });
      fireEvent.click(retryBtn);
      expect(reload).toHaveBeenCalledOnce();
    },
  );

  it.each([
    ['en', en],
    ['fr', fr],
    ['es', es],
    ['ar', ar],
  ] as const)(
    'defines all new Serve login SSO i18n keys cleanly without vendor jargon in %s',
    (locale, catalog) => {
      const requiredKeys = [
        'provider',
        'central_prompt',
        'provider_unavailable',
        'policy_unavailable',
        'retry',
        'local_password',
        'sso_failed',
        'sign_out_idp',
        'idp_logout_failed',
        'logout_failed',
      ] as const;
      const placeholders = (text: string) => (text.match(/\{\{\w+\}\}/g) ?? []).sort().join(',');
      const enLogin = en.login as Record<string, string>;
      const locLogin = catalog.login as Record<string, string>;
      for (const key of requiredKeys) {
        const value = locLogin[key];
        expect(typeof value, `${locale}.login.${key}`).toBe('string');
        expect(value?.trim(), `${locale}.login.${key} non-empty`).toBeTruthy();
        expect(placeholders(value ?? '')).toBe(placeholders(enLogin[key] ?? ''));
        expect(value).not.toMatch(/POS Profile|\bDesk\b|Keycloak|Frappe|ERPNext|\bURY\b/i);
      }
    },
  );
});
