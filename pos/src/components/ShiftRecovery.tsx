import { useState } from 'react';
import { call, parseFrappeError } from '@ury/core';
import { showToast } from '@ury/ui';
import { t } from '../i18n';
import type { BusinessDateSnapshot } from '../lib/pos-profile-api';

export function tillCloseBlocked(outbox: {offline: boolean; replaying: boolean; rows: readonly unknown[]}) {
  return !navigator.onLine || outbox.offline || outbox.replaying || outbox.rows.length > 0;
}

export function ShiftRecovery({data, expired, closeBlocked, close, onRolled}: {
  data?: BusinessDateSnapshot | null; expired: boolean; closeBlocked: boolean; close: () => void; onRolled?: () => void;
}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  async function roll() {
    setBusy(true);
    setError('');
    try {
      await call.post('ury.ury_pos.business_date.roll_forward_unposted_shift', {pos_opening_entry: data?.active_opening_entry});
      window.dispatchEvent(new Event('ury-business-date-refresh'));
      showToast.success(t('floor.rolled'));
      onRolled?.();
    } catch (e) {
      setError(parseFrappeError(e, t('floor.roll_failed')));
    } finally { setBusy(false); }
  }
  const auditClosed = data?.shift_end_reason === 'night_audit' || data?.business_date_closed_by;
  const heading = expired ? 'floor.expired' : auditClosed ? 'floor.closed' : 'floor.date_closed';
  return <div role="alert" className="rounded bg-red-100 p-2 text-red-900">
    <strong>{t(heading)}</strong>{' '}
    {expired && data?.shift_end_reason === 'business_day_end' && t('floor.day_end')}
    {expired && data?.shift_end_reason === 'max_duration' && t('floor.max_duration')}
    {!expired && data?.shift_has_postings === false && data.shift_end_reason === 'night_audit' &&
      data.active_opening_entry && data.expected_business_date &&
      <button disabled={busy} onClick={roll} className="mx-2 underline">{t('floor.continue_date', {date: data.expected_business_date})}</button>}
    <button disabled={busy || closeBlocked} onClick={close} className="underline">{t('floor.close_carry')}</button>
    {closeBlocked && <p>{t('floor.close_outbox')}</p>}
    {error && <p>{error}</p>}
  </div>;
}
