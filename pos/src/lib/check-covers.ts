import { normalizeCovers } from '@ury/core/covers';
import type { POSInvoice } from './order-api';

export function checkCovers(order?: Pick<POSInvoice, 'no_of_pax' | 'custom_split_group' | 'custom_split_from'> | null) {
  const covers = order?.no_of_pax;
  if ((order?.custom_split_group || order?.custom_split_from) && (covers === 0 || String(covers) === '0')) {
    return 0;
  }
  return normalizeCovers(covers);
}
