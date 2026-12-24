import { useEffect } from 'react';
import { ConfirmDialog } from '@ury/ui';
import { answerDiscard, useDiscardQuestion } from '../offline/unsent-order';
import { t } from '../i18n';

/** The order in the cart may already be a bill, and something is about to empty the cart. */
export default function DiscardUnsentQuestion() {
  const asked = useDiscardQuestion();
  // Without the till's frame nobody can answer, so the order stays.
  useEffect(() => () => answerDiscard(false), []);
  if (!asked) return null;
  return (
    <ConfirmDialog open onOpenChange={() => answerDiscard(false)} title={t('floor.discard_unsent')}
      description={t('unsent_order.confirm_discard', { orders: t('footer.orders') })} cancelLabel={t('common.cancel')}
      confirmLabel={t('floor.discard_unsent')} confirmVariant="danger" onConfirm={() => answerDiscard(true)} />
  );
}
