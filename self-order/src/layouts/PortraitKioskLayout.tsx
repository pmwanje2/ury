import { useMemo, useRef, useState } from 'react'
import { formatCurrency } from '@ury/core'
import { Dialog, DialogContent, DialogFooter, DialogHeader, DialogTitle } from '@ury/ui'
import { useIdleReset } from '../hooks/useIdleReset'
import { useOrderingSession } from '../hooks/useOrderingSession'
import type { MenuItem, OrderingContext } from '../lib/api'
import { menuCategories } from '../lib/menu-categories'
import { t } from '../i18n'
import { locationLabel } from '../i18n/location-label'
import LanguageSwitcher, { useGuestLanguage } from '../components/LanguageSwitcher'
import SearchBar from './shared/SearchBar'
import MenuGrid from './shared/MenuGrid'
import ProductDetail from './shared/ProductDetail'
import CartPage from './shared/CartPage'
import CheckoutScreen from './shared/CheckoutScreen'
import OrderStatusScreen from './shared/OrderStatusScreen'

const IDLE_RESET_GRACE_MS = 15000
const OTHER = '__other__'

const ALL_CATEGORY = '__all__'

interface LayoutProps {
  initialContext?: OrderingContext
}

/**
 * Large vertically-oriented self-service kiosk (McDonald's/Burger King
 * format): a standing customer facing a tall public screen.
 *
 * Layout: a left category rail for quick filtering, a large tap-to-add
 * product grid in the main area, and a bottom cart bar.
 *
 * Cart design choice: the cart bar starts collapsed (just count/total) and
 * expands to the full item list + place-order button when tapped, rather
 * than being always-expanded. On a tall portrait screen an always-expanded
 * cart would either eat a large fixed chunk of the browsing area or force
 * the product grid to reflow awkwardly as items are added; a collapsed bar
 * keeps the maximum screen real estate for browsing (the primary activity)
 * while staying persistent and within a standing customer's thumb reach at
 * the bottom of the screen.
 */
function PortraitKioskLayout({ initialContext }: LayoutProps) {
  useGuestLanguage()
  const {
    context,
    menu,
    availability,
    order,
    orderStatus,
    cart,
    loading,
    submitting,
    error,
    billRequested,
    payingOnline,
    paymentRequest,
    addToCart,
    decrementCart,
    submitCart,
    handleRequestBill,
    payOnline,
    resetSession,
    cartItems,
    cartCount,
    cartTotal,
    screen,
    detailItemCode,
    goToMenu,
    goToDetail,
    goToCheckout,
    goToStatus,
  } = useOrderingSession(initialContext)

  const [selectedCategory, setSelectedCategory] = useState<string>(ALL_CATEGORY)
  const [cartExpanded, setCartExpanded] = useState(false)
  const [showIdleWarning, setShowIdleWarning] = useState(false)
  const idleResetTimerRef = useRef<ReturnType<typeof setTimeout> | undefined>(undefined)
  const idleWarnMs = (context?.session_idle_timeout_minutes ?? 30) * 60000
  const [searchQuery, setSearchQuery] = useState('')

  function handleReset() {
    if (window.confirm(t('confirm.new_order'))) {
      resetSession()
    }
  }

  // Unattended-kiosk protection: warn after idleWarnMs of no interaction,
  // then reset after an additional IDLE_RESET_GRACE_MS if the guest doesn't
  // respond. Never fires mid-checkout — submitting/payingOnline gate both
  // the warning and the reset itself.
  useIdleReset(() => {
    if (submitting || payingOnline) return
    setShowIdleWarning(true)
    idleResetTimerRef.current = setTimeout(() => {
      setShowIdleWarning(false)
      if (!submitting && !payingOnline) {
        resetSession()
      }
    }, IDLE_RESET_GRACE_MS)
  }, idleWarnMs)

  function handleStillHere() {
    clearTimeout(idleResetTimerRef.current)
    setShowIdleWarning(false)
  }

  // Categories in the menu's configured order (#98); "Other" is translated per render.
  const groups = useMemo(() => menuCategories(menu), [menu])
  const categories = groups.map((group) => ({ course: group.course ?? OTHER, label: group.label ?? t('menu.other') }))

  const visibleMenu = useMemo(() => {
    let filtered = groups.flatMap((group) => group.items)

    // Apply category filter
    if (selectedCategory !== ALL_CATEGORY) {
      filtered = groups.find((group) => (group.course ?? OTHER) === selectedCategory)?.items ?? []
    }

    // Apply search filter
    if (searchQuery.trim()) {
      const query = searchQuery.toLowerCase()
      filtered = filtered.filter(
        (item) =>
          item.item_name.toLowerCase().includes(query) ||
          item.item?.toLowerCase().includes(query),
      )
    }

    return filtered
  }, [groups, selectedCategory, searchQuery])

  if (loading) {
    return (
      <div className="flex min-h-screen flex-col items-center justify-center gap-4 text-muted-foreground">
        <LanguageSwitcher />
        {t('status.loading_menu')}
      </div>
    )
  }

  if (error && !context) {
    return (
      <div className="flex min-h-screen flex-col items-center justify-center gap-4 p-6 text-center">
        <LanguageSwitcher />
        <p className="text-destructive">{error}</p>
      </div>
    )
  }

  // Get the detail item if we're on the detail screen
  const detailItem = detailItemCode
    ? menu.find((item) => item.item === detailItemCode)
    : null

  // Determine if product detail is enabled
  const productDetailEnabled = context?.capabilities.product_detail_enabled ?? false

  // Handle product tap: either go to detail or add directly to cart
  function handleProductTap(item: MenuItem) {
    if (productDetailEnabled) {
      goToDetail(item.item)
    } else {
      addToCart(item)
    }
  }

  // Render different screens based on state
  if (screen === 'detail' && detailItem) {
    return (
      <div className="flex min-h-screen flex-col">
        <header className="sticky top-0 z-10 flex items-center justify-between border-b bg-background/95 px-6 py-4 backdrop-blur">
          <h1 className="text-2xl font-semibold">
            {context?.table ? locationLabel(context.table, context.area) : t('header.pickup')}
          </h1>
          <button
            onClick={handleReset}
            className="rounded-md border px-3 py-2 text-sm font-medium text-muted-foreground"
          >
            {t('actions.new_order')}
          </button>
        </header>

        <ProductDetail
          session={context!.session}
          itemCode={detailItemCode!}
          menuItem={detailItem}
          onAddToCart={addToCart}
          onBack={goToMenu}
          menu={menu}
          itemNotesEnabled={context?.capabilities.item_notes_enabled ?? false}
        />
      </div>
    )
  }

  if (screen === 'cart') {
    return (
      <div className="flex min-h-screen flex-col">
        <header className="sticky top-0 z-10 flex items-center justify-between border-b bg-background/95 px-6 py-4 backdrop-blur">
          <h1 className="text-2xl font-semibold">
            {context?.table ? locationLabel(context.table, context.area) : t('header.pickup')}
          </h1>
          <button
            onClick={handleReset}
            className="rounded-md border px-3 py-2 text-sm font-medium text-muted-foreground"
          >
            {t('actions.new_order')}
          </button>
        </header>

        <CartPage
          cartItems={cartItems}
          cartCount={cartCount}
          cartTotal={cartTotal}
          itemNotesEnabled={context?.capabilities.item_notes_enabled ?? false}
          onIncrement={addToCart}
          onDecrement={decrementCart}
          onBack={goToMenu}
          onCheckout={goToCheckout}
          className="flex-1"
        />
      </div>
    )
  }

  if (screen === 'checkout') {
    return (
      <div className="flex min-h-screen flex-col">
        <header className="sticky top-0 z-10 flex items-center justify-between border-b bg-background/95 px-6 py-4 backdrop-blur">
          <h1 className="text-2xl font-semibold">
            {context?.table ? locationLabel(context.table, context.area) : t('header.pickup')}
          </h1>
          <button
            onClick={handleReset}
            className="rounded-md border px-3 py-2 text-sm font-medium text-muted-foreground"
          >
            {t('actions.new_order')}
          </button>
        </header>

        <div className="flex flex-1 flex-col overflow-y-auto">
          <CheckoutScreen
            capabilities={{
              tip_prompt: context?.capabilities.tip_prompt,
              customer_payment_enabled: context?.capabilities.customer_payment_enabled ?? false,
              pay_at_counter_enabled: context?.capabilities.pay_at_counter_enabled ?? false,
              request_bill_enabled: context?.capabilities.request_bill_enabled ?? false,
            }}
            cartItems={cartItems}
            cartCount={cartCount}
            cartTotal={cartTotal}
            submitting={submitting}
            payingOnline={payingOnline}
            billRequested={billRequested}
            paymentRequest={paymentRequest}
            onSubmitCart={(tip) => {
              submitCart(tip).then((success) => {
                if (success) goToStatus()
              })
            }}
            onPayOnline={async (tip) => {
              if (cartItems.length > 0 && !(await submitCart(tip))) return
              payOnline()
            }}
            onRequestBill={handleRequestBill}
          />
        </div>
      </div>
    )
  }

  if (screen === 'status') {
    return (
      <div className="flex min-h-screen flex-col bg-background">
        <header className="sticky top-0 z-10 flex items-center justify-between border-b bg-background/95 px-6 py-4 backdrop-blur">
          <h1 className="text-2xl font-semibold">
            {context?.table ? locationLabel(context.table, context.area) : t('header.pickup')}
          </h1>
          <button
            onClick={handleReset}
            className="rounded-md border px-3 py-2 text-sm font-medium text-muted-foreground"
          >
            {t('actions.new_order')}
          </button>
        </header>

        <OrderStatusScreen
          status={orderStatus}
          isPickup={!context?.table}
          pickupCode={order?.pickup_code}
          canAddMore={context?.capabilities.add_to_running_table_enabled ?? false}
          onAddMore={goToMenu}
          onDone={handleReset}
        />
      </div>
    )
  }

  // Default: menu screen
  return (
    <div className="flex min-h-screen flex-col pb-24">
      <header className="sticky top-0 z-10 flex items-center justify-between border-b bg-background/95 px-6 py-4 backdrop-blur">
        <h1 className="text-2xl font-semibold">
          {context?.table ? locationLabel(context.table, context.area) : t('header.pickup')}
        </h1>
        <LanguageSwitcher />
        <button
          onClick={handleReset}
          className="rounded-md border px-3 py-2 text-sm font-medium text-muted-foreground"
        >
          {t('actions.new_order')}
        </button>
      </header>

      {error && (
        <div className="mx-6 mt-3 rounded-md bg-destructive/10 p-3 text-sm text-destructive">{error}</div>
      )}

      {order && order.items.length > 0 && (
        <section className="mx-6 mt-4 rounded-lg border p-4">
          <h2 className="mb-2 text-sm font-medium text-muted-foreground">{t('order.so_far')}</h2>
          <ul className="space-y-1 text-base">
            {order.items.map((row, idx) => (
              <li key={`${row.item_code}-${idx}`} className="flex justify-between">
                <span>{row.item_name} × {row.qty}</span>
                <span>{row.amount}</span>
              </li>
            ))}
          </ul>
          <div className="mt-2 flex justify-between border-t pt-2 text-base font-semibold">
            <span>{t('order.total')}</span>
            <span>{order.grand_total}</span>
          </div>
        </section>
      )}

      <div className="flex flex-1 flex-col gap-4 px-6 pt-4">
        {/* Search bar and category rail */}
        <div className="flex gap-4">
          <div className="w-40 shrink-0">
            <SearchBar value={searchQuery} onChange={setSearchQuery} placeholder={t('search.placeholder_short')} />
          </div>
          <nav
            aria-label={t('menu.categories')}
            className="flex flex-1 gap-2 self-start overflow-x-auto rounded-lg border p-2"
          >
            <button
              onClick={() => setSelectedCategory(ALL_CATEGORY)}
              className={`shrink-0 rounded-md px-3 py-3 text-left text-sm font-medium transition ${
                selectedCategory === ALL_CATEGORY
                  ? 'bg-primary text-primary-foreground'
                  : 'text-foreground hover:bg-muted'
              }`}
            >
              {t('menu.all_items')}
            </button>
            {categories.map((category) => (
              <button
                key={category.course}
                onClick={() => setSelectedCategory(category.course)}
                className={`shrink-0 rounded-md px-3 py-3 text-left text-sm font-medium transition ${
                  selectedCategory === category.course
                    ? 'bg-primary text-primary-foreground'
                    : 'text-foreground hover:bg-muted'
                }`}
              >
                {category.label}
              </button>
            ))}
          </nav>
        </div>

        {/* Product grid — MenuGrid layers V3-44 availability gating (sold-out
            badge/disabled state) on top of the shared ProductCard, same
            pattern as Tablet/Landscape Kiosk/Mobile layouts. */}
        <MenuGrid
          menu={visibleMenu}
          cart={cart}
          showImage={context?.capabilities.show_item_images ?? false}
          onItemClick={handleProductTap}
          gridClassName="grid flex-1 grid-cols-2 gap-4 self-start"
          cardClassName="flex flex-col overflow-hidden rounded-xl border text-left transition active:scale-[0.98]"
          imageClassName="h-48 w-full object-cover"
          availability={availability}
        />
      </div>

      {cartCount > 0 && (
        <div className="fixed inset-x-0 bottom-0 z-20 border-t bg-background shadow-lg">
          {cartExpanded && (
            <div className="max-h-[50vh] overflow-y-auto border-b p-4">
              <ul className="space-y-2 text-base">
                {cartItems.map((entry) => (
                  <li key={entry.key ?? entry.item.item} className="flex items-center justify-between">
                    <span>{entry.item.item_name}{entry.configuration?.summary && <small className="block text-muted-foreground">{entry.configuration.summary}</small>}</span>
                    <span className="flex items-center gap-3">
                      <button
                        onClick={() => decrementCart(entry.key ?? entry.item.item)}
                        className="h-8 w-8 rounded-full border text-base leading-none"
                        aria-label={t('cart.remove_one', { name: entry.item.item_name })}
                      >
                        −
                      </button>
                      {entry.qty}
                      <button
                        onClick={() => addToCart(entry.item, { comment: entry.comment, ...(entry.configuration ? { configuration: entry.configuration } : {}) })}
                        className="h-8 w-8 rounded-full border text-base leading-none"
                        aria-label={t('cart.add_one', { name: entry.item.item_name })}
                      >
                        +
                      </button>
                    </span>
                  </li>
                ))}
              </ul>
            </div>
          )}

          <div className="flex items-center gap-3 p-4">
            <button
              onClick={() => setCartExpanded((prev) => !prev)}
              className="flex flex-1 items-center justify-between rounded-md border px-4 py-3 text-left"
              aria-expanded={cartExpanded}
            >
              <span className="text-base font-semibold">
                {t(cartCount === 1 ? 'cart.count_one' : 'cart.count_many', { count: cartCount })}
              </span>
              <span className="text-base font-semibold tabular-nums">{formatCurrency(cartTotal)}</span>
            </button>
            <button
              onClick={goToCheckout}
              disabled={cartCount === 0}
              className="rounded-md bg-primary px-6 py-3 text-base font-medium text-primary-foreground disabled:opacity-50"
            >
              {t('checkout.title')}
            </button>
          </div>
        </div>
      )}

      <Dialog open={showIdleWarning} onOpenChange={(open) => !open && handleStillHere()}>
        <DialogContent onClose={handleStillHere} closeLabel={t('dialog.close')}>
          <DialogHeader>
            <DialogTitle>{t('cart.still_there')}</DialogTitle>
          </DialogHeader>
          <DialogFooter>
            <button
              onClick={handleStillHere}
              className="w-full rounded-md bg-primary py-3 text-base font-medium text-primary-foreground"
            >
              {t('cart.still_here')}
            </button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  )
}

export default PortraitKioskLayout
