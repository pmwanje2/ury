import { call } from '@ury/core';

export interface ConsolidationIssue {
  code: string;
  severity: 'error' | 'warning';
  message: string;
  remediation?: string;
}

export interface TillClosePreview {
  pos_profile: string;
  pos_opening_entry: string;
  opening_user?: string;
  blind_close: boolean;
  payment_rows?: Array<{
    mode_of_payment: string;
    is_cash: boolean;
    is_fx?: boolean;
    opening_amount: number;
    expected_amount: number | null;
  }>;
  consolidation_issues?: ConsolidationIssue[];
}

export async function getTillClosePreview(
  posProfile: string,
  posOpeningEntry?: string,
): Promise<TillClosePreview | null> {
  try {
    const query: Record<string, unknown> = { pos_profile: posProfile };
    if (posOpeningEntry) query.pos_opening_entry = posOpeningEntry;
    const res = await call.get<{ message?: Partial<TillClosePreview> }>(
      'ury.ury_pos.till_controls.get_till_close_preview',
      query,
    );
    const msg = res?.message;
    if (!msg || typeof msg !== 'object' || typeof msg.pos_opening_entry !== 'string') {
      return null;
    }
    return msg as TillClosePreview;
  } catch {
    return null;
  }
}
