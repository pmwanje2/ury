import { useEffect, useState } from 'react';
import { call, parseFrappeError } from '@ury/core';
import { Button } from '@ury/ui';
import { t } from '../i18n';
import { assertOfflineActionAllowed } from '../offline/cashier';
import { extractAuthErrorCode } from '../lib/override-api';
import type { DiscountPreviewResponse } from '../lib/discount-api';
import ManagerApproval, { type ManagerApprovalResult } from './ManagerApproval';

const api = 'ury.ury_pos.staff_discount.';
interface Employee { employee: string; employee_name: string }
interface Preview {
  policy: string; policy_name: string; proposed_discount: number; eligible: boolean; refusal_message: string | null;
  currency: string; period: string; remaining_cap: number | null; per_transaction_cap: number;
  requires_self_pin: boolean;
  lines: Array<{ row: string; item_name: string; item_group: string; percentage: number; kept_better_offer: boolean; excluded: boolean }>;
}
interface Props {
  invoice: string;
  posProfile: string;
  onSaved: (result: DiscountPreviewResponse) => Promise<void>;
}
export default function StaffDiscount({ invoice, posProfile, onSaved }: Props) {
  const [query, setQuery] = useState('');
  const [employees, setEmployees] = useState<Employee[]>([]);
  const [employee, select] = useState('');
  const [preview, setPreview] = useState<Preview | null>(null);
  const [error, setError] = useState('');
  const [approval, setApproval] = useState('');
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    if (query.trim().length < 2) return;
    let current = true;
    const timer = setTimeout(async () => {
      try {
        const { message } = await call.get<{message: Employee[]}>(api + 'search_staff_beneficiaries',
          { pos_profile: posProfile, query });
        if (current) setEmployees(message ?? []);
      } catch (err) {
        if (current) setError(parseFrappeError(err));
      }
    }, 250);
    return () => { current = false; clearTimeout(timer); };
  }, [posProfile, query]);

  useEffect(() => {
    if (!employee) return;
    let current = true;
    void call.get<{message: Preview}>(api + 'preview_staff_discount',
      { invoice, employee, pos_profile: posProfile }).then(({ message }) => {
        if (current) setPreview(message);
      }).catch(err => { if (current) setError(parseFrappeError(err)); });
    return () => { current = false; };
  }, [employee, invoice, posProfile]);

  async function apply(approved?: ManagerApprovalResult) {
    if (!preview?.eligible || saving) return;
    setError('');
    if (preview.requires_self_pin && !approved) {
      setApproval('staff_discount_self');
      return;
    }
    setSaving(true);
    setApproval('');
    try {
      await assertOfflineActionAllowed('discount');
      const { message } = await call.post<{message: DiscountPreviewResponse}>(api + 'apply_staff_discount', {
        invoice, employee, approval_token: approved?.token, reason: approved?.reason,
      });
      await onSaved(message);
    } catch (err) {
      if (!approved && extractAuthErrorCode(err) === 'POS-AUTH-REQUIRED') setApproval('staff_discount');
      else setError(parseFrappeError(err));
    } finally { setSaving(false); }
  }

  return <section role="tabpanel" aria-label={t('discount.tab_staff')} className="space-y-3">
    <label className="block">{t('discount.staff_search')}
      <input type="search" className="block w-full rounded border p-3" value={query} disabled={saving}
        onChange={event => {
          setQuery(event.target.value); setEmployees([]); select(''); setPreview(null); setError('');
        }} />
    </label>
    {employees.map(person => <button type="button" className="block min-h-11 w-full text-start"
      key={person.employee} aria-pressed={employee === person.employee} disabled={saving}
      onClick={() => {
        if (person.employee !== employee) { setPreview(null); select(person.employee); setError(''); }
      }}>{person.employee_name} · {person.employee}</button>)}
    {error && <p role="alert">{error}</p>}
    {preview && <>
      <strong>{preview.policy_name || preview.policy}</strong>
      <p>{t('discount.staff_transaction')} · {preview.per_transaction_cap || '∞'} {preview.currency}</p>
      <p>{t('discount.staff_remaining')} · {preview.remaining_cap ?? '∞'} {preview.currency}</p>
      <ul>{preview.lines.map(line => <li key={line.row}>
        {line.item_name} · {line.item_group} · {[
          line.excluded && t('discount.staff_excluded'),
          line.kept_better_offer && t('discount.staff_offer_kept'),
          !line.excluded && !line.kept_better_offer && '−' + line.percentage + '%',
        ].filter(Boolean).join(' · ')}
      </li>)}</ul>
      {preview.refusal_message && <p role="alert">{preview.refusal_message}</p>}
      <Button disabled={!preview.eligible || saving} onClick={() => void apply()}>
        {t('discount.apply')} · {preview.proposed_discount} {preview.currency}</Button>
      <ManagerApproval open={Boolean(approval)} posProfile={posProfile} privilege={approval}
        summaryLines={[employee, preview.policy_name || preview.policy]} reference={{ doctype: 'POS Invoice', name: invoice }}
        claim={{ action: approval, pos_profile: posProfile, invoice, employee, policy: preview.policy,
          discount_amount: preview.proposed_discount }} onApproved={result => void apply(result)}
        onCancel={() => setApproval('')} />
    </>}
  </section>;
}
