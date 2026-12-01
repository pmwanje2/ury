import { useEffect, useRef, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { Bell } from 'lucide-react';
import { call } from '@ury/core';
import { showToast } from '@ury/ui';
import { t } from '../i18n';
import Notifications from './Notifications';
import { useRootStore } from '../store/root-store';
import type { POSInvoice } from '../lib/invoice-api';

export default function FloorAlertsBell() {
  const [open, setOpen] = useState(false);
  const trigger = useRef<HTMLButtonElement>(null);
  const drawer = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!open) return;
    drawer.current?.querySelector<HTMLButtonElement>("aside button")?.focus();
    const escape = (event: KeyboardEvent) => {
      if (event.key === 'Escape') setOpen(false);
      if (event.key === 'Tab') {
        const controls = drawer.current?.querySelectorAll<HTMLElement>('aside button:not(:disabled), aside summary');
        if (!controls?.length) return;
        const first = controls[0], last = controls[controls.length - 1];
        if (document.activeElement === (event.shiftKey ? first : last)) {
          event.preventDefault();
          (event.shiftKey ? last : first).focus();
        }
      }
    };
    document.addEventListener('keydown', escape);
    return () => {
      document.removeEventListener('keydown', escape);
      trigger.current?.focus();
    };
  }, [open]);
  const [unread, setUnread] = useState(0);
  const navigate = useNavigate();
  const { selectOrder } = useRootStore();
  async function openNotificationCheck(kotName: string, isCurrentSession: () => boolean) {
    const kot = await call.get<{ message: { invoice?: string } }>('frappe.client.get', { doctype: 'URY KOT', name: kotName });
    if (!isCurrentSession() || !kot.message?.invoice) return false;
    const response = await call.get<{ message: POSInvoice & { branch: string } }>('frappe.client.get', {
      doctype: 'POS Invoice', name: kot.message.invoice,
    });
    if (!isCurrentSession()) return false;
    const till = await call.get<{ message: string }>('ury.ury_pos.api.getBranch');
    if (!isCurrentSession() || !till.message || response.message?.branch !== till.message || response.message.name !== kot.message.invoice) return false;
    const opened = await selectOrder(response.message);
    if (!opened || !isCurrentSession()) return false;
    navigate('/orders');
    setOpen(false);
    return true;
  }

  return <>
    <button ref={trigger} aria-expanded={open} type="button" className="relative min-h-11 px-2" aria-label={t('floor.unread', { count: unread })} onClick={() => setOpen(true)}>
      <Bell size={18} />{unread > 0 && <span className="absolute right-0 top-0 rounded-full bg-red-700 px-1 text-xs text-white">{unread}</span>}
    </button>
    <div ref={drawer} role="dialog" aria-modal="true" hidden={!open} aria-label={t('floor.alerts')} className="fixed z-50 inset-0 m-0 h-full max-h-none w-full max-w-none bg-black/30 p-0">
      <button type="button" tabIndex={-1} aria-label={t('floor.dismiss')} className="absolute inset-0" onClick={() => setOpen(false)} />
      <aside className="absolute inset-y-0 right-0 w-96 max-w-full overflow-auto bg-white p-3">
        <button type="button" className="min-h-11" onClick={() => setOpen(false)}>{t('staff_pins.close')}</button>
        <Notifications floorOnly title={t('floor.alerts')} onCount={setUnread} onOpenCheck={openNotificationCheck} onNewUnread={() => showToast.info(t('floor.new_alert'))} />
      </aside>
    </div>
  </>;
}
