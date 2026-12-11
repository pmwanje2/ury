import { GuestUnpairDeviceButton } from './UnpairDeviceButton';
import { floorPinRefusal } from '../lib/floor-pin-errors';
import { FormEvent, useEffect, useRef, useState } from 'react';
import { auth, call, parseFrappeError } from '@ury/core';
import { Button, Input } from '@ury/ui';
import { t } from '../i18n';
import { FLOOR_TAB_LOCKED, revokeTabConfirmation } from '../lib/floor-tab';
import { withOutboxLogin } from '../offline/outbox';
import {
  confirmVerifiedLogin,
  finishIdpLogoutReturn,
  getFloorPad,
  hasIdpLogoutEndpoint,
  IDP_LOGOUT_FAILED,
  pendingIdpLogout,
  requestFloorLogin,
  startDeviceIdpLogout,
  startFloorSso,
} from '../lib/floor-session';

const DIGITS = ['1', '2', '3', '4', '5', '6', '7', '8', '9'];

interface Challenge {
  tmp_id: string;
  username: string;
  verification: { method?: string; prompt?: string | false; setup?: boolean; token_delivery?: boolean };
}

async function signedIn(expectedUser: string | undefined, recovery: boolean, generation: string, method: 'pin' | 'full' = 'full') {
  const user = await auth.getLoggedInUser();
  if (!user || user === 'Guest' || user !== expectedUser) {
    throw new Error(t('floor_pin.login_failed'));
  }
  await confirmVerifiedLogin(user, recovery, generation, method);
  window.location.replace('/pos');
}

export function LoginPolicyRetry() {
  return (
    <div className="flex min-h-screen flex-col items-center justify-center gap-4 p-4">
      <p role="status">{t('floor_pin.policy_unavailable')}</p>
      <Button size="lg" onClick={() => window.location.reload()}>{t('common.retry')}</Button>
    </div>
  );
}

export default function FloorPinPad({ offline = false, usernameOnly = false, recoveryOwner, guestSignIn = false }: { guestSignIn?: boolean; offline?: boolean; usernameOnly?: boolean; recoveryOwner?: string }) {
  const { central_login, policy_error, min_length: minLength = 4, max_length: maxLength = 4, social_logins = [], paired, till_open } = getFloorPad();
  const [logoutState, setLogoutState] = useState(pendingIdpLogout);
  useEffect(() => {
    let timer: ReturnType<typeof setTimeout>;
    const refresh = () => {
      clearTimeout(timer);
      const outcome = finishIdpLogoutReturn();
      if (outcome === 'failed') setError(t('floor_pin.idp_logout_failed'));
      else if (outcome === 'completed') setError('');
      const pending = pendingIdpLogout();
      setLogoutState(pending);
      if (pending) timer = setTimeout(refresh, Math.max(0, pending.expiresAt - Date.now()));
    };
    refresh();
    window.addEventListener('storage', refresh);
    window.addEventListener('pageshow', refresh);
    return () => {
      clearTimeout(timer);
      window.removeEventListener('storage', refresh);
      window.removeEventListener('pageshow', refresh);
    };
  }, []);
  const fixedLength = minLength === maxLength;
  const [pin, setPin] = useState('');
  const pinRef = useRef('');
  const [keypadRefused, setKeypadRefused] = useState<string | null>(null);
  const passwordOnly = usernameOnly || keypadRefused;
  const [challenge, setChallenge] = useState<Challenge | null>(null);
  const verification = challenge?.verification;
  const deliveryFailed = !!verification && (
    ('token_delivery' in verification && !verification.token_delivery) ||
    (verification.method !== 'OTP App' && verification.setup === false)
  );
  const setupMissing = verification?.method === 'OTP App' && verification.setup === false && !verification.prompt;
  const otpUnavailable = deliveryFailed || setupMissing;
  const [otp, setOtp] = useState('');
  const [usernameForm, setUsernameForm] = useState(false);
  const [username, setUsername] = useState('');
  const [password, setPassword] = useState('');
  const [busy, setBusy] = useState(false);
  const busyRef = useRef(false);
  const [error, setError] = useState('');

  const clearPin = () => {
    pinRef.current = '';
    setPin('');
  };

  const submitPin = async (value: string) => {
    try {
      await withOutboxLogin(recoveryOwner ?? null, async () => {
        try {
          const { result, generation } = await requestFloorLogin(() => call.post<{ message?: { user?: string; csrf_token?: string } }>(
            'ury.ury_pos.floor_pin.sign_in', recoveryOwner ? { pin: value, expected_user: recoveryOwner } : { pin: value },
          ));
          if (result?.message?.csrf_token) window.csrf_token = result.message.csrf_token;
          const user = result?.message?.user;
          if (recoveryOwner && user !== recoveryOwner) throw new Error(t('floor_pin.login_failed'));
          await signedIn(user, !!recoveryOwner, generation, 'pin');
        } catch (reason) {
          const message = parseFrappeError(reason, '');
          const refusal = floorPinRefusal(message);
          if (refusal?.[0] === 'URY_FLOOR_PIN_LOCKED' || refusal?.[0] === 'URY_FLOOR_TILL_CLOSED' || refusal?.[0] === 'URY_FLOOR_DEVICE_NOT_PAIRED') {
            setKeypadRefused(refusal[0]);
          }
          const refusalKey = central_login && refusal?.[0] === 'URY_FLOOR_TILL_CLOSED'
            ? 'floor_pin.central_till_closed_help'
            : central_login && refusal?.[0] === 'URY_FLOOR_DEVICE_NOT_PAIRED'
              ? 'floor_pin.central_device_not_paired'
              : refusal?.[1] ?? 'floor_pin.try_again';
          setError(t(refusalKey));
        }
      });
    } catch (reason) {
      setError(parseFrappeError(reason, t('floor_pin.owner_required')));
    } finally {
      clearPin();
      busyRef.current = false;
      setBusy(false);
    }
  };

  const confirmPin = (value: string) => {
    if (busyRef.current || value.length < minLength || value.length > maxLength) return;
    busyRef.current = true;
    setBusy(true);
    void submitPin(value);
  };

  const press = (digit: string) => {
    if (busyRef.current || pinRef.current.length >= maxLength) return;
    const next = `${pinRef.current}${digit}`;
    setError('');
    pinRef.current = next;
    setPin(next);
    if (fixedLength && next.length === maxLength) confirmPin(next);
  };

  const submitUsername = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (busyRef.current) return;
    busyRef.current = true;
    setBusy(true);
    setError('');
    try {
      if (otpUnavailable) return;
      const identity = challenge?.username ?? username.trim();
      await withOutboxLogin(identity, async (owner) => {
        // Keep the recovery gate across reloads, even if session verification loses connectivity.
        if (owner) sessionStorage.setItem('ury_floor_reconcile', 'pending');
        const { result, generation } = await requestFloorLogin(() => auth.loginWithUsernamePassword(
          challenge ? { tmp_id: challenge.tmp_id, otp } : { username: identity, password },
        ));
        if (result?.verification || result?.tmp_id) {
          if (!result.tmp_id || !result.verification) throw new Error(t('floor_pin.login_failed'));
          setChallenge({ tmp_id: result.tmp_id, username: identity, verification: result.verification });
        } else if (result?.message === 'Logged In' || result?.message === 'No App') {
          const user = 'authenticated_user' in result && typeof result.authenticated_user === 'string'
            ? result.authenticated_user : identity;
          if (owner && user !== owner) {
            revokeTabConfirmation();
            window.dispatchEvent(new Event(FLOOR_TAB_LOCKED));
            throw new Error(t('floor_pin.owner_required'));
          }
          await signedIn(user, !!owner, generation);
        } else {
          throw new Error(t('floor_pin.login_failed'));
        }
      }, true);
    } catch (reason) {
      setError(parseFrappeError(reason, t('floor_pin.login_failed')));
    } finally {
      setPassword('');
      setOtp('');
      busyRef.current = false;
      setBusy(false);
    }
  };

  const signInWithProvider = async (provider: string) => {
    if (busyRef.current) return;
    busyRef.current = true;
    setBusy(true);
    try {
      await startFloorSso(provider, recoveryOwner);
    } catch (reason) {
      if (reason instanceof Error && reason.message === IDP_LOGOUT_FAILED) {
        setError(t('floor_pin.idp_logout_failed'));
      } else {
        setError(central_login ? t('floor_pin.sso_failed') : parseFrappeError(reason, t('floor_pin.sso_failed')));
      }
    } finally {
      setLogoutState(pendingIdpLogout());
      busyRef.current = false;
      setBusy(false);
    }
  };

  const signOutOfIdp = () => {
    if (busyRef.current) return;
    busyRef.current = true;
    setBusy(true);
    setError('');
    const started = startDeviceIdpLogout();
    setLogoutState(pendingIdpLogout());
    if (!started) setError(t('floor_pin.idp_logout_failed'));
    busyRef.current = false;
    setBusy(false);
  };

  const retryPin = () => {
    if (!till_open || usernameOnly || keypadRefused === 'URY_FLOOR_DEVICE_NOT_PAIRED') window.location.reload();
    else { setKeypadRefused(null); setUsernameForm(false); setError(''); }
  };

  if (policy_error) return <LoginPolicyRetry />;

  if (central_login) {
    const available = Array.isArray(social_logins) && social_logins.some(provider => provider?.name === 'maximus');
    const canSignOutOfIdp = available && !offline && !logoutState && hasIdpLogoutEndpoint();
    const centralActionLabel = t(logoutState ? 'floor_pin.finish_logout' : 'floor_pin.provider', { name: 'MAX\\MUS' });

    if (paired && till_open && !passwordOnly) {
      return (
        <div className="flex min-h-screen flex-col items-center justify-center bg-gray-50 p-4">
          <div className="w-full max-w-md rounded-lg bg-white px-6 py-8 shadow-md">
            <div className="mb-8 flex justify-center">
              <img src="/assets/ury/Images/maximus-mark.svg" alt="Maximus POS" className="h-8 w-auto" />
            </div>
            {offline && <p role="status" className="mb-4 text-center">{t('floor_pin.offline_notice')}</p>}
            {recoveryOwner && <p role="status" className="mb-4 text-center">{t('floor_pin.owner_required')}</p>}
            <div className="space-y-6 text-center">
              <h1 className="text-2xl font-semibold text-gray-900">{t('floor_pin.title')}</h1>
              <p className="text-gray-600">
                {fixedLength && maxLength === 4 ? t('floor_pin.pin_prompt') : t('floor_pin.enter_staff_pin')}
              </p>
              <div aria-label={fixedLength && maxLength === 4 ? '4-digit PIN' : t('floor_pin.enter_staff_pin')} className="h-12 text-4xl tracking-widest text-gray-900">
                {'●'.repeat(pin.length)}
              </div>
              <div className="grid grid-cols-3 gap-3" dir="ltr">
                {DIGITS.map((digit) => (
                  <Button key={digit} type="button" variant="outline" size="lg" className="min-h-[64px] text-2xl" disabled={busy} onClick={() => press(digit)}>
                    {digit}
                  </Button>
                ))}
                <Button type="button" variant="ghost" size="lg" className="min-h-[64px]" disabled={busy} onClick={clearPin}>
                  {t('floor_pin.clear')}
                </Button>
                <Button type="button" variant="outline" size="lg" className="min-h-[64px] text-2xl" disabled={busy} onClick={() => press('0')}>
                  0
                </Button>
                <Button
                  type="button"
                  variant="ghost"
                  size="lg"
                  className="min-h-[64px]"
                  aria-label={t('floor_pin.delete')}
                  disabled={busy}
                  onClick={() => { pinRef.current = pinRef.current.slice(0, -1); setPin(pinRef.current); }}
                >
                  ⌫
                </Button>
              </div>
              {!fixedLength && (
                <Button type="button" disabled={busy || pin.length < minLength} onClick={() => confirmPin(pinRef.current)}>
                  {t('floor_pin.sign_in')}
                </Button>
              )}
              {error && <p role="alert" className="text-sm text-red-700">{error}</p>}
              {logoutState && <p role="status" className="text-sm text-amber-800">{t('floor_pin.finish_logout_notice')}</p>}
              {!available && !offline && <p role="status" className="text-sm text-gray-600">{t('floor_pin.provider_unavailable')}</p>}
              {!offline && (
                <div className="flex flex-col items-center gap-2 pt-2">
                  <Button
                    type="button"
                    variant={logoutState ? 'outline' : 'link'}
                    size="sm"
                    disabled={busy || !available}
                    onClick={() => signInWithProvider('maximus')}
                  >
                    {t(logoutState ? 'floor_pin.finish_logout' : 'floor_pin.manager_sso', { name: 'MAX\\MUS' })}
                  </Button>
                  {canSignOutOfIdp && (
                    <Button type="button" variant="link" size="sm" className="text-xs text-gray-500" disabled={busy} onClick={signOutOfIdp}>
                      {t('floor_pin.sign_out_idp', { name: 'MAX\\MUS' })}
                    </Button>
                  )}
                </div>
              )}
            </div>
          </div>
        </div>
      );
    }

    if (paired && !till_open) {
      return (
        <div className="flex min-h-screen flex-col items-center justify-center bg-gray-50 p-4">
          <div className="w-full max-w-md space-y-5 rounded-lg bg-white px-6 py-8 text-center shadow-md">
            <div className="mb-4 flex justify-center">
              <img src="/assets/ury/Images/maximus-mark.svg" alt="Maximus POS" className="h-8 w-auto" />
            </div>
            {offline && <p role="status">{t('floor_pin.offline_notice')}</p>}
            <h1 className="text-2xl font-semibold text-gray-900">{t('floor_pin.till_closed_title')}</h1>
            <p role="status">
              {!available
                ? t('floor_pin.provider_unavailable')
                : error || t(logoutState ? 'floor_pin.finish_logout_notice' : recoveryOwner ? 'floor_pin.owner_required' : 'floor_pin.central_till_closed_help')}
            </p>
            <Button type="button" size="lg" className="min-h-12 w-full" disabled={busy || !available}
              onClick={() => signInWithProvider('maximus')}>
              {centralActionLabel}
            </Button>
            <Button type="button" variant="outline" className="w-full" disabled={busy} onClick={retryPin}>
              {t('floor_pin.retry_pin')}
            </Button>
            {canSignOutOfIdp && (
              <Button type="button" variant="link" size="sm" className="text-xs text-gray-500" disabled={busy} onClick={signOutOfIdp}>
                {t('floor_pin.sign_out_idp', { name: 'MAX\\MUS' })}
              </Button>
            )}
          </div>
        </div>
      );
    }

    return (
      <div className="flex min-h-screen items-center justify-center bg-gray-50 p-4">
        <div className="w-full max-w-sm space-y-5 rounded-lg bg-white p-6 text-center shadow-md">
          {offline && <p role="status">{t('floor_pin.offline_notice')}</p>}
          <p role="status">
            {!available
              ? t('floor_pin.provider_unavailable')
              : error || t(logoutState ? 'floor_pin.finish_logout_notice' : recoveryOwner ? 'floor_pin.owner_required' : 'floor_pin.central_prompt')}
          </p>
          <Button type="button" size="lg" className="min-h-12 w-full" disabled={busy || !available}
            onClick={() => signInWithProvider('maximus')}>
            {centralActionLabel}
          </Button>
          {paired && (
            <Button type="button" variant="outline" className="w-full" disabled={busy} onClick={retryPin}>
              {t('floor_pin.retry_pin')}
            </Button>
          )}
          {canSignOutOfIdp && (
            <Button type="button" variant="link" size="sm" className="text-xs text-gray-500" disabled={busy} onClick={signOutOfIdp}>
              {t('floor_pin.sign_out_idp', { name: 'MAX\\MUS' })}
            </Button>
          )}
        </div>
      </div>
    );
  }

  const providers = !paired && !offline && social_logins.map(provider => (
    <Button key={provider.name} type="button" className="w-full" disabled={busy}
      onClick={() => signInWithProvider(provider.name)}>
      {t(provider.name === 'maximus' && logoutState ? 'floor_pin.finish_logout' : 'floor_pin.provider', { name: provider.provider_name })}
    </Button>
  ));
  return (
    <div className="flex min-h-screen flex-col items-center justify-center bg-gray-50 p-4">
      <div className="w-full max-w-md rounded-lg bg-white px-6 py-8 shadow-md">
        <div className="mb-8 flex justify-center">
          <img src="/assets/ury/Images/maximus-mark.svg" alt="Maximus POS" className="h-8 w-auto" />
        </div>
        {offline && <p role="status" className="mb-4 text-center">{t('floor_pin.offline_notice')}</p>}
        {!usernameForm && paired && !till_open && guestSignIn ? (
          <div className="space-y-6 text-center">
            <h1 className="text-2xl font-semibold text-gray-900">{t('floor_pin.till_closed_title')}</h1>
            <p>{t('floor_pin.till_closed_help')}</p>
            <Button className="w-full" onClick={() => window.location.reload()}>{t('floor_pin.retry_pin')}</Button>
            <Button variant="link" onClick={() => setUsernameForm(true)}>{t('floor_pin.username_fallback')}</Button>
          </div>
        ) : !usernameForm && !passwordOnly ? (
          <div className="space-y-6 text-center">
            <h1 className="text-2xl font-semibold text-gray-900">{t('floor_pin.title')}</h1>
            <p className="text-gray-600">
              {fixedLength && maxLength === 4 ? t('floor_pin.pin_prompt') : t('floor_pin.enter_staff_pin')}
            </p>
            <div aria-label={fixedLength && maxLength === 4 ? '4-digit PIN' : t('floor_pin.enter_staff_pin')} className="h-12 text-4xl tracking-widest text-gray-900">
              {'●'.repeat(pin.length)}
            </div>
            <div className="grid grid-cols-3 gap-3" dir="ltr">
              {DIGITS.map((digit) => (
                <Button key={digit} type="button" variant="outline" size="lg" className="min-h-[64px] text-2xl" disabled={busy} onClick={() => press(digit)}>
                  {digit}
                </Button>
              ))}
              <Button type="button" variant="ghost" size="lg" className="min-h-[64px]" disabled={busy} onClick={clearPin}>
                {t('floor_pin.clear')}
              </Button>
              <Button type="button" variant="outline" size="lg" className="min-h-[64px] text-2xl" disabled={busy} onClick={() => press('0')}>
                0
              </Button>
              <Button
                type="button"
                variant="ghost"
                size="lg"
                className="min-h-[64px]"
                aria-label={t('floor_pin.delete')}
                disabled={busy}
                onClick={() => { pinRef.current = pinRef.current.slice(0, -1); setPin(pinRef.current); }}
              >
                ⌫
              </Button>
            </div>
            {!fixedLength && (
              <Button type="button" disabled={busy || pin.length < minLength} onClick={() => confirmPin(pinRef.current)}>
                {t('floor_pin.sign_in')}
              </Button>
            )}
            {error && <p role="alert" className="text-sm text-red-700">{error}</p>}
            {providers}
            <Button type="button" variant={(!providers || !providers.length) && error === t('floor_pin.locked') ? 'default' : 'link'} onClick={() => { setUsernameForm(true); clearPin(); setError(''); }}>
              {t('floor_pin.username_fallback')}
            </Button>
          </div>
        ) : (
          <form className="space-y-6" onSubmit={submitUsername}>
            <h1 className="text-center text-2xl font-semibold text-gray-900">{t('floor_pin.title')}</h1>
            {providers}
            {paired && !challenge && <p className="text-sm text-gray-700">{t('floor_pin.paired_guidance')}</p>}
            {providers && providers.length > 0 && <p className="border-t pt-4 text-center text-sm">{t('floor_pin.local_password')}</p>}
            {challenge ? (
              <div>
                {typeof verification?.prompt === 'string' && <p>{verification.prompt}</p>}
                {verification?.method === 'OTP App' && verification.setup && !verification.prompt && <p>{t('floor_pin.app_code')}</p>}
                {deliveryFailed && <p role="alert">{t('floor_pin.delivery_failed')}</p>}
                {setupMissing && <p role="alert">{t('floor_pin.setup_missing')}</p>}
                {!otpUnavailable && <>
                  <label htmlFor="otp" className="mb-2 block text-sm font-medium text-gray-700">{t('floor_pin.otp')}</label>
                  <Input id="otp" name="otp" autoComplete="one-time-code" inputMode="numeric" autoFocus
                    required value={otp} onChange={(event) => setOtp(event.target.value)} />
                </>}
              </div>
            ) : (
              <>
                <div>
                  <label htmlFor="user_id" className="mb-2 block text-sm font-medium text-gray-700">{t('floor_pin.username_label')}</label>
                  <Input id="user_id" name="user_id" value={username} onChange={(event) => setUsername(event.target.value)} required autoComplete="username" />
                </div>
                <div>
                  <label htmlFor="currentPassword" className="mb-2 block text-sm font-medium text-gray-700">{t('floor_pin.password_label')}</label>
                  <Input id="currentPassword" name="currentPassword" type="password" value={password} onChange={(event) => setPassword(event.target.value)} required autoComplete="current-password" />
                </div>
              </>
            )}
            {error && <p role="alert" className="text-sm text-red-700">{error}</p>}
            {!otpUnavailable && <Button type="submit" className="w-full" disabled={busy}>{t('floor_pin.sign_in')}</Button>}
            {challenge && <Button type="button" variant="link" className="w-full" disabled={busy}
              onClick={() => { setChallenge(null); setOtp(''); setError(''); }}>
              {t('floor_pin.username_fallback')}
            </Button>}
            {!challenge && paired && (keypadRefused || !till_open || usernameOnly) && <>
              {!till_open && !error && <p role="status">{t('floor_pin.till_closed')}</p>}
              <Button type="button" variant="outline" disabled={busy} onClick={() => {
                if (!till_open || usernameOnly || keypadRefused === 'URY_FLOOR_DEVICE_NOT_PAIRED') window.location.reload();
                else { setKeypadRefused(null); setUsernameForm(false); setError(''); }
              }}>{t('floor_pin.retry_pin')}</Button>
            </>}
            {!challenge && !passwordOnly && <Button disabled={busy} type="button" variant="link" className="w-full" onClick={() => { setUsernameForm(false); setError(''); }}>
              {t('floor_pin.back_to_pin')}
            </Button>}
          </form>
        )}
        {(usernameForm || passwordOnly) && guestSignIn && paired && !challenge && !offline && <GuestUnpairDeviceButton disabled={busy} />}
      </div>
    </div>
  );
}
