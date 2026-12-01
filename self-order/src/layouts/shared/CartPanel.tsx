import { formatCurrency } from '@ury/core'
import { t } from '../../i18n'
import type { CartEntry } from '../../hooks/useOrderingSession'
import type { CustomerOrder, MenuItem, OrderingContext, PaymentRequestResult } from '../../lib/api'
import { paymentNoticeFor } from '../../lib/payment-outcome'

interface CartPanelProps {
  context: OrderingContext | null
  order: CustomerOrder | null
  cartItems: CartEntry[]
  cartCount: number
  cartTotal: number
  submitting: boolean
  billRequested: boolean
  payingOnline: boolean
  paymentRequest?: PaymentRequestResult | null
  /** Called with the line's note so + adds to the same noted line. */
  onIncrement: (item: MenuItem, options?: { comment?: string; configuration?: CartEntry['configuration'] }) => void
  /** Called with the line's cart key (the item code for a plain line). */
  onDecrement: (lineKey: string) => void
  onSubmit: () => void
  onRequestBill: () => void
  onPayOnline: () => void
  className?: string
}

/**
 * Persistent order-summary + cart panel shared between TabletLayout and
 * LandscapeKioskLayout. Unlike MobileQRLayout's bottom sheet, this is always
 * visible — no toggle to open/close it.
 */
function CartPanel({
  context,
  order,
  cartItems,
  cartCount,
  cartTotal,
  submitting,
  billRequested,
  payingOnline,
  paymentRequest,
  onIncrement,
  onDecrement,
  onSubmit,
  onRequestBill,
  onPayOnline,
  className,
}: CartPanelProps) {
  const paymentNotice = paymentNoticeFor(paymentRequest)
  return (
    <aside className={className}>
      <div className="flex-1 overflow-y-auto">
        {order && order.items.length > 0 && (
          <section className="mb-4 rounded-lg border p-3">
            <h2 className="mb-2 text-sm font-medium text-muted-foreground">{t('order.so_far')}</h2>
            <ul className="space-y-1 text-sm">
              {order.items.map((row, idx) => (
                <li key={`${row.item_code}-${idx}`} className="flex justify-between">
                  <span>
                    {row.item_name} × {row.qty}
                  </span>
                  <span>{row.amount}</span>
                </li>
              ))}
            </ul>
            <div className="mt-2 flex justify-between border-t pt-2 text-sm font-semibold">
              <span>{t('order.total')}</span>
              <span>{order.grand_total}</span>
            </div>
          </section>
        )}

        <section>
          <h2 className="mb-2 text-sm font-medium text-muted-foreground">{t('cart.title')}</h2>
          {cartItems.length === 0 ? (
            <p className="text-sm text-muted-foreground">{t('cart.empty')}</p>
          ) : (
            <ul className="space-y-2 text-sm">
              {cartItems.map((entry) => (
                <li key={entry.key ?? entry.item.item} className="flex items-center justify-between gap-2">
                  <span className="flex-1">
                    {entry.item.item_name}{entry.configuration?.summary && <small className="block text-muted-foreground">{entry.configuration.summary}</small>}
                    {context?.capabilities.item_notes_enabled && entry.comment && (
                      <span className="block text-xs text-muted-foreground">{t('cart.note', { note: entry.comment })}</span>
                    )}
                  </span>
                  <span className="flex items-center gap-2">
                    <button
                      onClick={() => onDecrement(entry.key ?? entry.item.item)}
                      className="h-7 w-7 rounded-full border text-sm leading-none"
                      aria-label={t('cart.remove_one', { name: entry.item.item_name })}
                    >
                      −
                    </button>
                    <span className="w-4 text-center">{entry.qty}</span>
                    <button
                      onClick={() => onIncrement(entry.item, { comment: entry.comment, ...(entry.configuration ? { configuration: entry.configuration } : {}) })}
                      className="h-7 w-7 rounded-full border text-sm leading-none"
                      aria-label={t('cart.add_one', { name: entry.item.item_name })}
                    >
                      +
                    </button>
                  </span>
                </li>
              ))}
            </ul>
          )}
        </section>
      </div>

      <div className="border-t pt-3">
        <div className="mb-3 flex items-center justify-between text-sm font-semibold">
          <span>{t(cartCount === 1 ? 'cart.count_one' : 'cart.count_many', { count: cartCount })}</span>
          <span className="tabular-nums">{formatCurrency(cartTotal)}</span>
        </div>
        <button
          onClick={onSubmit}
          disabled={submitting || cartCount === 0}
          className="w-full rounded-md bg-primary py-3 font-medium text-primary-foreground disabled:opacity-50"
        >
          {submitting ? t('order.placing') : t('order.place')}
        </button>
        {context?.capabilities.customer_payment_enabled && order && !order.billed && (
          <button
            className="mt-2 w-full rounded-md bg-primary py-2 text-sm font-medium text-primary-foreground disabled:opacity-50"
            disabled={payingOnline}
            onClick={onPayOnline}
          >
            {payingOnline ? t('payment.starting') : t('payment.pay_online')}
          </button>
        )}
        {paymentNotice && (
          <p role="status" className="mt-2 text-xs text-muted-foreground">
            {paymentNotice}
          </p>
        )}
        {context?.capabilities.request_bill_enabled && order && !order.billed && (
          <button
            className="mt-2 w-full rounded-md border py-2 text-sm font-medium disabled:opacity-50"
            disabled={billRequested}
            onClick={onRequestBill}
          >
            {billRequested ? t('bill.requested') : t('bill.request')}
          </button>
        )}
      </div>
    </aside>
  )
}

export default CartPanel
