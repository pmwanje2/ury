import { useState } from 'react';
import { parseFrappeError } from '@ury/core';
import { Button, Input, showToast } from '@ury/ui';
import { t } from '../i18n';
import { unpairFloorDevice } from '../lib/floor-session';

export default function UnpairDeviceButton({ user, disabled }: { user: string; disabled?: boolean }) {
  const [busy, setBusy] = useState(false);
  const [asking, setAsking] = useState(false);
  const [pin, setPin] = useState('');
  async function submit(managerPin?: string) {
    setBusy(true);
    setPin('');
    try { await unpairFloorDevice(user, managerPin); }
    catch (error) { showToast.error(parseFrappeError(error, t('errors.unpair_failed'))); }
    finally { setBusy(false); }
  }
  if (asking) return <form className="space-y-2" onSubmit={event => {
    event.preventDefault();
    if (!busy && !disabled && pin) void submit(pin);
  }}>
    <label htmlFor="manager_pin">{t('floor_pin.manager_pin')}</label>
    <Input id="manager_pin" name="manager_pin" type="password" inputMode="numeric" autoComplete="off"
      value={pin} onChange={event => setPin(event.target.value)} disabled={busy || disabled} required autoFocus />
    <Button type="submit" disabled={busy || disabled}>{t('header.unpair_browser')}</Button>
    <Button type="button" variant="link" disabled={busy} onClick={() => { setPin(''); setAsking(false); }}>{t('common.cancel')}</Button>
  </form>;
  return <Button type="button" variant="link" disabled={disabled || busy} onClick={() => {
    if (!window.confirm(t('floor_pin.confirm_unpair'))) return;
    if (user === 'Guest') setAsking(true);
    else void submit();
  }}>{t('header.unpair_browser')}</Button>;
}
