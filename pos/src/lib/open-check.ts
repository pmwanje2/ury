import { t } from '../i18n';
import { searchPosInvoice, type POSInvoice } from './invoice-api';

/** The open bill with exactly this number, in the shape Orders selects. */
export async function findOpenCheck(name: string): Promise<POSInvoice> {
  const { data } = await searchPosInvoice(name, 'Draft');
  const check = data.find((invoice) => invoice.name === name);
  if (!check) throw new Error(t('tables.no_active_order'));
  return check;
}
