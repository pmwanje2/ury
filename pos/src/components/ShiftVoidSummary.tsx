import { useEffect, useState } from 'react';
import { call } from '@ury/core';
import { formatMoneyAmount } from '../lib/void-return-api';
import { label } from '../pages/closed-check-data';

type Totals = { count: number; value: number; manager_pin_count?: number };
type Group = Totals & { name: string };
type Summary = {
  error_corrects: Totals;
  item_voids: Totals;
  cancelled_checks: Totals;
  returns: Totals;
  top_reasons: Group[];
  by_approver?: Group[];
};
export default function ShiftVoidSummary({
  profile,
  opening,
  currency,
}: {
  profile: string;
  opening?: string | null;
  currency?: string;
}) {
  const [result, setResult] = useState<Summary | null>(null);
  useEffect(() => {
    let active = true;
    setResult(null);
    call
      .get<{ message: Summary }>('ury.ury_pos.void_events.shift_void_summary', {
        pos_profile: profile,
        pos_opening_entry: opening,
      })
      .then((reply) => {
        if (active && reply?.message?.item_voids) setResult(reply.message);
      })
      .catch(() => {});
    return () => {
      active = false;
    };
  }, [profile, opening]);
  if (!result) return null;
  return (
    <section className="my-3 rounded border p-3">
      <h3>{label('Voids & Adjustments')}</h3>
      <dl>
        {(
          [
            ['Error corrects', result.error_corrects],
            ['Item voids', result.item_voids],
            ['Cancelled checks', result.cancelled_checks],
            ['Returns', result.returns],
          ] as const
        ).map(([title, value]) => (
          <div key={title} className="flex justify-between">
            <dt>{label(title)}</dt>
            <dd>
              {value.count} · {formatMoneyAmount(value.value, currency || '')}
              {value.manager_pin_count != null && (
                <>
                  {' '}
                  · {label('Manager PIN')} {value.manager_pin_count}
                </>
              )}
            </dd>
          </div>
        ))}
      </dl>
      {(
        [
          ['Top reasons', result.top_reasons?.slice(0, 5)],
          ['Approved by', result.by_approver],
        ] as const
      ).map(([title, groups]) =>
        groups?.length ? (
          <div key={title}>
            <b>{label(title)}</b>
            {groups.map((g) => (
              <p key={g.name}>
                {g.name} · {g.count} · {formatMoneyAmount(g.value, currency || '')}
              </p>
            ))}
          </div>
        ) : null,
      )}
    </section>
  );
}
