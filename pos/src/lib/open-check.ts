import { useCallback, useEffect, useRef } from 'react';
import { useLocation, useNavigate } from 'react-router-dom';
import { call } from '@ury/core';
import { showToast } from '@ury/ui';
import { t } from '../i18n';
import { usePOSStore } from '../store/pos-store';
import { useRootStore } from '../store/root-store';
import { outstandingFields, type POSInvoice } from './invoice-api';

/** The open bill with exactly this number, in the shape Orders selects. Throws a message staff can read. */
export async function findOpenCheck(name: string): Promise<POSInvoice> {
  const response = await call.get<{ message?: POSInvoice[] }>('frappe.client.get_list', {
    doctype: 'POS Invoice', filters: { name, docstatus: 0 }, fields: [...outstandingFields, 'branch'], limit_page_length: 1,
  });
  const rows = response?.message;
  const check = Array.isArray(rows) ? rows.find((invoice) => invoice.name === name) : undefined;
  if (!check) throw new Error(t('floor.open_bill_missing', { name }));
  if (!check.branch || check.branch !== usePOSStore.getState().posProfile?.branch) throw new Error(t('checks.branch_notice'));
  return check;
}

/** Shows the bill a reopen left open, unless staff went on to something else before it was found. */
export function useShowReopenedCheck() {
  const navigate = useNavigate();
  const { key } = useLocation();
  const place = useRef<string>(undefined);
  useEffect(() => {
    place.current = key;
    return () => { place.current = undefined; };
  }, [key]);

  return useCallback(async (name: string) => {
    const selected = () => useRootStore.getState().selectedOrder?.name;
    const from = { place: place.current, selected: selected() };
    try {
      const check = await findOpenCheck(name);
      const movedOn = place.current !== from.place || selected() !== from.selected;
      if (!movedOn) navigate('/orders', { state: { openCheck: check } });
    } catch (error) {
      console.error('Failed to show the reopened bill:', error);
      if (from.place !== undefined && place.current === from.place) {
        showToast.error(t('floor.reopened_bill_not_shown', { name }));
      }
    }
  }, [navigate]);
}
