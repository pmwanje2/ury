import { Button, messageToPlainText } from '@ury/ui';
import { formatCurrency } from '@ury/core';
import { t } from '../i18n';
import type { ExistingTillClosing } from '../lib/till-controls-api';
import { parseCodedCloseError } from '../lib/pos-closing-tieout';
import MessageStrip from './MessageStrip';

export default function ExistingClosingPanel({closing, currency, onDiscard}: {
  closing: ExistingTillClosing;
  currency: string;
  onDiscard?: () => void;
}) {
  const failed = closing.status === 'Failed';
  const queued = closing.status === 'Queued';
  const state = closing.status.toLowerCase();
  const parsedError = failed && closing.error_message
    ? parseCodedCloseError(messageToPlainText(closing.error_message))
    : null;
  return <section data-testid="pos-closing-existing-closing" data-status={closing.status} className="space-y-3">
    <MessageStrip severity={failed ? 'error' : queued ? 'information' : 'success'} role={failed ? 'alert' : 'status'}
      title={t(`pos_closing.existing_${state}_title`)}>
      {failed ? (
        parsedError?.code ? (
          <div className="mt-1 space-y-1">
            <code
              data-testid="pos-closing-existing-error-code"
              className="inline-block rounded bg-red-100 px-1.5 py-0.5 font-mono text-xs font-semibold text-red-900"
            >
              [{parsedError.code}]
            </code>
            <p className="text-sm">{parsedError.detailText}</p>
          </div>
        ) : (
          parsedError?.plainText ?? null
        )
      ) : (
        queued && t('pos_closing.existing_queued_body')
      )}
    </MessageStrip>
    <div className="font-semibold">{closing.name}</div>
    <div>{t('pos_closing.existing_submitted_by', {owner: closing.owner_name || closing.owner, date: closing.creation.slice(0, 16)})}</div>
    <dl className="grid grid-cols-2 gap-2">
      <dt>{t('pos_closing.existing_status')}</dt><dd>{t(`pos_closing.existing_status_${state}`)}</dd>
      <dt>{t('pos_closing.existing_invoices')}</dt><dd>{closing.invoices_count}</dd>
      {failed && closing.counted != null && <>
        <dt>{t('pos_closing.existing_counted')}</dt>
        <dd>{closing.counted.map(row => <div key={row.mode_of_payment}>{row.mode_of_payment} · {formatCurrency(row.closing_amount, currency)}</div>)}</dd>
      </>}
      {failed && closing.grand_total != null && <>
        <dt>{t('pos_closing.existing_total')}</dt><dd>{formatCurrency(closing.grand_total, currency)}</dd>
      </>}
    </dl>
    {failed && <>
      <div>{t('pos_closing.existing_retry_note')}</div>
      {!closing.can_retry && <div>{t('pos_closing.retry_needs_manager')}</div>}
      {closing.can_reopen && onDiscard && <Button type="button" variant="outline"
        className="text-destructive border-destructive/40" onClick={onDiscard}>{t('pos_closing.discard_and_recount')}</Button>}
    </>}
  </section>;
}
