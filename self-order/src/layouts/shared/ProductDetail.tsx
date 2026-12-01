import { useMenuModifiers, type ModifierConfiguration } from '@ury/ui'
import { useEffect, useState } from 'react'
import { MAX_NOTE_LENGTH } from '../../hooks/useOrderingSession'
import { getCustomerProduct, type MenuItem, type ProductDetail as ProductDetailData, type ProductOption } from '../../lib/api'
import { t } from '../../i18n'
import { useGuestLanguage } from '../../components/LanguageSwitcher'

export interface ProductDetailProps {
  /** Session token for the `get_customer_product` lookup. */
  session: string
  /** Item code to fetch detail for. */
  itemCode: string
  /**
   * Base menu item this detail screen was opened from — used for its
   * `rate`/`item_image` fallback and as the `item` passed to `onAddToCart`,
   * since `addToCart(item, options)` expects a full `MenuItem`, not the
   * narrower `ProductDetail` shape `get_customer_product` returns.
   */
  menuItem: MenuItem
  /** Called with the same options shape `useOrderingSession`'s `addToCart` accepts. */
  onAddToCart: (item: MenuItem, options: { configuration?: ModifierConfiguration; comment?: string; variant?: string; addons?: string[] }) => void
  onBack: () => void
  /**
   * The guest menu. When given, an add-on is offered only if it is an
   * enabled menu item, at the menu price billing will charge; an add-on
   * without a known price cannot be selected.
   */
  menu?: MenuItem[]
  /** Profile `item_notes_enabled`: offer a kitchen note for this line. */
  itemNotesEnabled?: boolean
}

/**
 * Product detail screen/sheet: fetches richer detail for a single item
 * (description, larger image, variants, add-ons) via `get_customer_product`,
 * and lets the customer pick a variant/add-ons and quantity before adding
 * to cart. Purely presentational about navigation — callers wire `onBack`/
 * `onAddToCart` to whatever the hosting layout's navigation is.
 */
function ProductDetail({
  session,
  itemCode,
  menuItem,
  onAddToCart,
  onBack,
  menu,
  itemNotesEnabled = false,
}: ProductDetailProps) {
  useGuestLanguage()
  const [loading, setLoading] = useState(true)
  // null with failed=true shows the catalog sentence, translated each render.
  const [error, setError] = useState<string | null>(null)
  const [failed, setFailed] = useState(false)
  const [detail, setDetail] = useState<ProductDetailData | null>(null)
  const [qty, setQty] = useState(1)
  const [selectedVariant, setSelectedVariant] = useState<string | null>(null)
  const [selectedAddons, setSelectedAddons] = useState<string[]>([])
  const [note, setNote] = useState('')
  const modifiers = useMenuModifiers(detail?.modifier_groups ?? menuItem.modifier_groups)
  const [attempt, setAttempt] = useState(0)

  useEffect(() => {
    let cancelled = false
    setLoading(true)
    setError(null)
    setFailed(false)
    setDetail(null)
    modifiers.reset()
    setQty(1)
    setSelectedVariant(null)
    setSelectedAddons([])

    getCustomerProduct(session, itemCode)
      .then((data) => {
        if (!cancelled) setDetail(data)
      })
      .catch((err) => {
        if (!cancelled) {
          setFailed(true)
          setError(err instanceof Error ? err.message : null)
        }
      })
      .finally(() => {
        if (!cancelled) setLoading(false)
      })

    return () => {
      cancelled = true
    }
  }, [session, itemCode, attempt])

  function toggleAddon(addonCode: string) {
    setSelectedAddons((prev) =>
      prev.includes(addonCode) ? prev.filter((code) => code !== addonCode) : [...prev, addonCode],
    )
  }

  function handleAddToCart() {
    const comment = itemNotesEnabled ? note.trim().slice(0, MAX_NOTE_LENGTH) : ''
    for (let i = 0; i < qty; i += 1) {
      onAddToCart(menuItem, {
        ...(modifiers.views.length ? { configuration: modifiers.configuration } : {}),
        variant: selectedVariant ?? undefined,
        addons: selectedAddons.length > 0 ? selectedAddons : undefined,
        ...(comment ? { comment } : {}),
      })
    }
    onBack()
  }

  if (loading) {
    return (
      <div className="flex h-full flex-col items-center justify-center gap-4 p-6">
        <div className="text-muted-foreground">{t('item.loading')}</div>
        <button onClick={onBack} className="text-sm underline">
          {t('nav.back')}
        </button>
      </div>
    )
  }

  if (error || !detail) {
    return (
      <div className="flex h-full flex-col items-center justify-center gap-4 p-6 text-center">
        <div className="text-destructive">{error ?? (failed ? t('item.load_error') : t('item.not_found'))}</div>
        {failed && (
          <button onClick={() => setAttempt((n) => n + 1)} className="rounded-full border px-4 py-2 text-sm font-medium">
            {t('feedback.retry')}
          </button>
        )}
        <button onClick={onBack} className="rounded-full border px-4 py-2 text-sm font-medium">
          {t('nav.back_to_menu')}
        </button>
      </div>
    )
  }

  const image = detail.image ?? menuItem.item_image
  const addons = menu ? guestAddons(detail.addons, menu) : detail.addons

  return (
    <div className="flex h-full flex-col overflow-y-auto">
      <div className="flex items-center gap-2 p-4">
        <button onClick={onBack} className="text-sm underline">
          {t('nav.back')}
        </button>
      </div>

      {image && <img src={image} alt={detail.item_name} className="w-full object-cover" />}

      <div className="flex flex-col gap-4 p-6">
        <div>
          <h1 className="text-xl font-semibold">{detail.item_name}</h1>
          {detail.description && <p className="mt-1 text-muted-foreground">{detail.description}</p>}
        </div>

        <div className="text-lg font-medium">{menuItem.rate}</div>

        {modifiers.views.map(group => (
          <fieldset key={group.name} className="space-y-2">
            <legend>{group.displayTitle}</legend>
            {group.allowedPrefixes.map(prefix => <button key={prefix} type="button" aria-pressed={group.activePrefix === prefix}
              className="me-2 rounded border p-2" onClick={() => modifiers.prefix(group.name, group.activePrefix === prefix ? null : prefix)}>{prefix}</button>)}
            {group.options.map(option => <button key={option.optionCode} type="button" disabled={!option.available}
              aria-pressed={option.selected} className="me-2 rounded border p-3 aria-pressed:bg-primary/10"
              onClick={() => modifiers.toggle(group.name, option.optionCode)}>{option.prefix} {option.label} {option.priceLabel}</button>)}
          </fieldset>
        ))}
        {detail.variants.length > 0 && (
          <div className="flex flex-col gap-2">
            <div className="text-sm font-semibold">{t('item.variants')}</div>
            <div className="flex flex-col gap-2">
              {detail.variants.map((variant) => (
                <OptionRow
                  key={variant.item_code}
                  option={variant}
                  selected={selectedVariant === variant.item_code}
                  onSelect={() =>
                    setSelectedVariant((prev) => (prev === variant.item_code ? null : variant.item_code))
                  }
                />
              ))}
            </div>
          </div>
        )}

        {addons.length > 0 && (
          <div className="flex flex-col gap-2">
            <div className="text-sm font-semibold">{t('item.addons')}</div>
            <div className="flex flex-col gap-2">
              {addons.map((addon) => (
                <OptionRow
                  key={addon.item_code}
                  option={addon}
                  selected={selectedAddons.includes(addon.item_code)}
                  disabled={addon.rate === null}
                  onSelect={() => toggleAddon(addon.item_code)}
                />
              ))}
            </div>
          </div>
        )}

        {itemNotesEnabled && (
          <div className="flex flex-col gap-1">
            <label htmlFor="guest-item-note" className="text-sm font-semibold">
              {t('item.note_label')}
            </label>
            <textarea
              id="guest-item-note"
              maxLength={MAX_NOTE_LENGTH}
              value={note}
              onChange={(event) => setNote(event.target.value.slice(0, MAX_NOTE_LENGTH))}
              placeholder={t('item.note_placeholder')}
              className="min-h-20 w-full rounded-md border bg-background p-3 text-base"
            />
            <p className="text-right text-xs text-muted-foreground">
              {note.length}/{MAX_NOTE_LENGTH}
            </p>
          </div>
        )}

        <div className="flex items-center gap-4">
          <button
            onClick={() => setQty((q) => Math.max(1, q - 1))}
            className="h-9 w-9 rounded-full border font-semibold"
            aria-label={t('item.decrease')}
          >
            -
          </button>
          <div className="w-6 text-center font-medium">{qty}</div>
          <button
            onClick={() => setQty((q) => q + 1)}
            className="h-9 w-9 rounded-full border font-semibold"
            aria-label={t('item.increase')}
          >
            +
          </button>
        </div>

        <button
          disabled={modifiers.incomplete}
          onClick={handleAddToCart}
          className="mt-2 rounded-full bg-primary px-4 py-3 font-semibold text-primary-foreground"
        >
          {t('item.add_to_cart')}
        </button>
      </div>
    </div>
  )
}

/**
 * Add-ons as the guest menu prices them: off-menu or disabled add-ons are
 * dropped, and the rate is the menu rate billing charges (null = unknown).
 */
function guestAddons(addons: ProductOption[], menu: MenuItem[]): ProductOption[] {
  const byCode = new Map(menu.map((entry) => [entry.item, entry]))
  const offered: ProductOption[] = []
  for (const addon of addons) {
    const entry = byCode.get(addon.item_code)
    if (!entry || entry.disabled) continue
    const known = typeof entry.rate === 'number' && Number.isFinite(entry.rate) && entry.rate >= 0
    offered.push({ ...addon, rate: known ? entry.rate : null })
  }
  return offered
}

interface OptionRowProps {
  option: ProductOption
  selected: boolean
  onSelect: () => void
  disabled?: boolean
}

/** A single variant/add-on row. `rate` renders a fallback dash when null (see `ProductOption`). */
function OptionRow({ option, selected, onSelect, disabled = false }: OptionRowProps) {
  return (
    <button
      onClick={disabled ? undefined : onSelect}
      disabled={disabled}
      className={`flex items-center justify-between rounded-lg border px-4 py-3 text-left disabled:opacity-60 ${
        selected ? 'border-primary bg-primary/10' : 'border-border'
      }`}
    >
      <span>{option.item_name}</span>
      <span className="text-muted-foreground">{option.rate ?? (disabled ? t('item.price_unavailable') : '—')}</span>
    </button>
  )
}

export default ProductDetail
