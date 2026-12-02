import { useState } from 'react';
import { parseFrappeError } from '@ury/core';
import { Button, showToast } from '@ury/ui';
import { t } from '../i18n';
import { unpairFloorDevice } from '../lib/floor-session';

export default function UnpairDeviceButton({ user, disabled }: { user: string; disabled?: boolean }) {
  const [busy, setBusy] = useState(false);
  return <Button type="button" variant="link" disabled={disabled || busy} onClick={async () => {
    if (!window.confirm(t('floor_pin.confirm_unpair'))) return;
    setBusy(true);
    try { await unpairFloorDevice(user); }
    catch (error) { showToast.error(parseFrappeError(error, t('errors.unpair_failed'))); }
    finally { setBusy(false); }
  }}>{t('header.unpair_browser')}</Button>;
}
