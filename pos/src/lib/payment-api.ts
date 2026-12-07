import { call, ownedSessionKey, getSessionUser } from '@ury/core';
import { offlineShellActive } from '../pwa/register-offline';

export interface PaymentModeConfig {
  mode_of_payment: string;
  opening_amount?: number;
  type?: string;
  custom_reference_mode?: 'Hidden' | 'Optional' | 'Required' | string;
  custom_reference_label?: string;
  custom_reference_placeholder?: string;
  custom_reference_pattern?: string;
  custom_reference_date_required?: number | boolean;
  custom_tender_currency?: string;
  custom_fx_rate_type?: 'Buying' | 'Mid/Selling' | string;
  default_account?: string | null;
  custom_fx_vault_account?: string | null;
  tender_precision?: number;
  exchange_rate?: number | null;
  exchange_rate_date?: string | null;
  fx_rate_status?: 'fresh' | 'stale' | string;
  fx_rate_error?: string;
}

interface PaymentModeResponse {
  message: PaymentModeConfig[];
}

export interface PosFxRateInfo {
  status: 'fresh' | 'stale';
  tender_currency: string;
  home_currency: string;
  rate: number | null;
  rate_date: string | null;
  rate_type: string;
  precision: number;
  error?: string;
}

export interface PosFxRatesResponse {
  home_currency: string;
  allow_fx_rate_override: number;
  max_fx_variance_pct: number;
  rates: Record<string, PosFxRateInfo>;
}

// A response started on the previous outlet must not repopulate either cache.
let paymentGeneration = 0;

export function clearOutletPaymentModes(): void {
  ++paymentGeneration;
  for (const field of ['payment_modes', 'payment_mode_details']) {
    const key = ownedSessionKey(field);
    if (key) sessionStorage.removeItem(key);
  }
}

export const getPaymentModeDetails = async (forceRefresh = false): Promise<PaymentModeConfig[]> => {
  const owner = getSessionUser();
  const generation = paymentGeneration;
  const detailsKey = ownedSessionKey('payment_mode_details');
  const namesKey = ownedSessionKey('payment_modes');
  if (!forceRefresh && detailsKey) {
    const cached = sessionStorage.getItem(detailsKey);
    if (cached) {
      try {
        return JSON.parse(cached) as PaymentModeConfig[];
      } catch {
        // Fall through and refetch.
      }
    }
  }

  // The worker's cached GET has no outlet in its key. After a switch, a cache miss
  // must read live tenders before populating the new outlet's session entries.
  const read = generation > 0 && offlineShellActive() ? call.post : call.get;
  const response = await read<PaymentModeResponse>('ury.ury_pos.api.getModeOfPayment');
  const rows = Array.isArray(response?.message) ? response.message : [];
  if (generation === paymentGeneration && owner === getSessionUser()) {
    if (detailsKey) sessionStorage.setItem(detailsKey, JSON.stringify(rows));
    if (namesKey) sessionStorage.setItem(namesKey, JSON.stringify(rows.map((m) => m.mode_of_payment)));
  }
  return rows;
};

export const getPaymentModes = async (): Promise<string[]> => {
  const key = ownedSessionKey('payment_modes');
  const cached = key && sessionStorage.getItem(key);
  if (cached) {
    return JSON.parse(cached);
  }

  try {
    const rows = await getPaymentModeDetails(true);
    return rows.map((mode) => mode.mode_of_payment);
  } catch (error) {
    console.error('Failed to fetch payment modes:', error);
    throw error;
  }
};

export const getPosFxRates = async (posProfile: string, postingDate?: string): Promise<PosFxRatesResponse> => {
  const res = await call.get<{ message: PosFxRatesResponse }>('ury.ury_pos.fx.get_pos_fx_rates', {
    pos_profile: posProfile,
    ...(postingDate ? { posting_date: postingDate } : {}),
  });
  return res.message;
};
