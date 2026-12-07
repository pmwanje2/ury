import { call, ownedSessionKey, getSessionUser, getOutletCacheGeneration } from '@ury/core';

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

interface OutletPayments {
  pos_profile: string | null;
  modes: PaymentModeConfig[];
}

export interface StartupPayments {
  source: OutletPayments;
  user: string | null;
  generation: number;
}

const paymentMethod = 'ury.ury_pos.api.getModeOfPayment';

// Start the till's payment read alongside profile discovery. The server identifies
// the source in the same response, so a later profile can validate the result.
export async function fetchStartupPayments(): Promise<StartupPayments | undefined> {
  const user = getSessionUser();
  const generation = getOutletCacheGeneration();
  try {
    const { message } = await call.get<{ message: OutletPayments }>(paymentMethod, { include_profile: 1 });
    if (message?.pos_profile && Array.isArray(message.modes)) return { source: message, user, generation };
  } catch {
    // The confirmed profile can still have scoped session or offline-worker tenders.
  }
}

function paymentCache(profile: string) {
  const names = ownedSessionKey('payment_modes');
  const details = ownedSessionKey('payment_mode_details');
  const outlet = ownedSessionKey('payment_modes_outlet');
  if (outlet && sessionStorage.getItem(outlet) !== profile) {
    for (const key of [names, details, outlet]) if (key) sessionStorage.removeItem(key);
  }
  return { names, details, outlet };
}

export async function getPaymentModeDetails(profile: string, startup?: StartupPayments): Promise<PaymentModeConfig[]> {
  const user = getSessionUser();
  const generation = getOutletCacheGeneration();
  const cache = paymentCache(profile);
  const cached = cache.details && sessionStorage.getItem(cache.details);
  if (cached) {
    try {
      const rows = JSON.parse(cached);
      if (Array.isArray(rows)) return rows;
    } catch { /* Revalidate an unreadable entry. */ }
  }

  const rows = startup && startup.user === user && startup.generation === generation && startup.source.pos_profile === profile
    ? startup.source.modes
    : (await call.get<PaymentModeResponse>(paymentMethod, { pos_profile: profile })).message;
  if (!Array.isArray(rows)) throw new Error('Invalid payment mode response');
  if (cache.names && cache.details && cache.outlet && user === getSessionUser() && generation === getOutletCacheGeneration()) {
    sessionStorage.setItem(cache.details, JSON.stringify(rows));
    sessionStorage.setItem(cache.names, JSON.stringify(rows.map(row => row.mode_of_payment)));
    sessionStorage.setItem(cache.outlet, profile);
  }
  return rows;
}

export async function getPaymentModes(profile: string): Promise<string[]> {
  const cache = paymentCache(profile);
  const cached = cache.names && sessionStorage.getItem(cache.names);
  if (cached) return JSON.parse(cached);
  return (await getPaymentModeDetails(profile)).map(row => row.mode_of_payment);
}

export const getPosFxRates = async (posProfile: string, postingDate?: string): Promise<PosFxRatesResponse> => {
  const res = await call.get<{ message: PosFxRatesResponse }>('ury.ury_pos.fx.get_pos_fx_rates', {
    pos_profile: posProfile,
    ...(postingDate ? { posting_date: postingDate } : {}),
  });
  return res.message;
};
