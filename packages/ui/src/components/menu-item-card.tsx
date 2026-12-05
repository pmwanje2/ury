import { useEffect, useRef, useState, type PointerEvent as ReactPointerEvent } from 'react'
import { Minus, Plus } from 'lucide-react'
import { cn } from '../lib/cn'
import { Badge } from './badge'

const LONG_PRESS_MS = 500
const MOVE_SLOP_PX = 10
const DOUBLE_CLICK_MS = 400

export type MenuItemAvailabilityTag = {
  variant: 'tagDestructive' | 'tagWarning' | 'tagSuccess'
  text: string
  showDot?: boolean
}

export interface MenuItemCardProps {
  name: string
  priceLabel: string
  originalPriceLabel?: string | null
  modifierBadge?: string
  promoBadge?: string | null
  daypartLabel?: string | null
  imageUrl?: string | null
  compactWhenNoImage?: boolean
  categoryAccentClassName?: string
  hasTopEndAction?: boolean
  course?: string
  onClick?: () => void
  /** Opens item options (variants/add-ons). Wired to double-click, long-press, and keyboard. */
  onConfigure?: () => void
  disabled?: boolean
  unavailableMessage?: string | null
  /**
   * Optional stock/availability chip (POS-style Badge). Optional so callers
   * that only use `unavailableMessage` (e.g. serve) are unaffected.
   */
  availabilityTag?: MenuItemAvailabilityTag | null
  className?: string
  /** Total qty in the active order for this item (including loaded rows). */
  quantity?: number
  onIncrement?: () => void
  onDecrement?: () => void
  incrementDisabled?: boolean
  decrementDisabled?: boolean
}

function formatQty(quantity: number): string {
  return String(quantity)
}

export function MenuItemCard({
  name,
  priceLabel,
  originalPriceLabel,
  modifierBadge,
  promoBadge,
  daypartLabel,
  compactWhenNoImage,
  categoryAccentClassName,
  hasTopEndAction,
  imageUrl,
  course,
  onClick,
  onConfigure,
  disabled,
  unavailableMessage,
  availabilityTag,
  className,
  quantity,
  onIncrement,
  onDecrement,
  incrementDisabled,
  decrementDisabled,
}: MenuItemCardProps) {
  const [imageFailed, setImageFailed] = useState(false)
  const isDisabled = Boolean(disabled || unavailableMessage)
  const showImage = Boolean(imageUrl) && !imageFailed
  const compact = compactWhenNoImage && !showImage
  const reserveActionSpace = compact && hasTopEndAction
  const compactBadgeRow = compact && Boolean(promoBadge || unavailableMessage)
  const showQtyControls = typeof quantity === 'number' && quantity > 0
  // Cards that can show the stepper keep room for it under their content.
  const hasStepper = Boolean(onIncrement || onDecrement)
  const canIncrement = Boolean(onIncrement) && !isDisabled && !incrementDisabled
  const canDecrement = Boolean(onDecrement) && !isDisabled && !decrementDisabled

  const longPressTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null)
  const pointerOriginRef = useRef<{ x: number; y: number } | null>(null)
  const suppressClickRef = useRef(false)
  const lastQuickAddAtRef = useRef(0)

  useEffect(() => {
    setImageFailed(false)
  }, [imageUrl])

  useEffect(() => {
    return () => {
      if (longPressTimerRef.current) clearTimeout(longPressTimerRef.current)
    }
  }, [])

  const clearLongPress = () => {
    if (longPressTimerRef.current) {
      clearTimeout(longPressTimerRef.current)
      longPressTimerRef.current = null
    }
    pointerOriginRef.current = null
  }

  const handleQuickAdd = () => {
    if (isDisabled) return
    if (suppressClickRef.current) {
      suppressClickRef.current = false
      return
    }
    // Second click of a double-click must not quick-add again.
    if (onConfigure) {
      const now = Date.now()
      if (now - lastQuickAddAtRef.current < DOUBLE_CLICK_MS) {
        lastQuickAddAtRef.current = 0
        return
      }
      lastQuickAddAtRef.current = now
    }
    onClick?.()
  }

  const handleConfigure = () => {
    if (isDisabled || !onConfigure) return
    clearLongPress()
    onConfigure()
  }

  const handlePointerDown = (e: ReactPointerEvent<HTMLDivElement>) => {
    // Ignore non-primary mouse buttons; touch/pen usually report button 0.
    if (isDisabled || !onConfigure || (e.pointerType === 'mouse' && e.button !== 0)) return
    clearLongPress()
    pointerOriginRef.current = { x: e.clientX, y: e.clientY }
    longPressTimerRef.current = setTimeout(() => {
      longPressTimerRef.current = null
      pointerOriginRef.current = null
      suppressClickRef.current = true
      onConfigure()
      // Clear suppression if no click follows (e.g. pointer cancelled).
      setTimeout(() => {
        suppressClickRef.current = false
      }, 50)
    }, LONG_PRESS_MS)
  }

  const handlePointerMove = (e: ReactPointerEvent<HTMLDivElement>) => {
    if (!pointerOriginRef.current || !longPressTimerRef.current) return
    const dx = Math.abs(e.clientX - pointerOriginRef.current.x)
    const dy = Math.abs(e.clientY - pointerOriginRef.current.y)
    if (dx > MOVE_SLOP_PX || dy > MOVE_SLOP_PX) clearLongPress()
  }

  return (
    <div
      role="button"
      tabIndex={isDisabled ? -1 : 0}
      aria-label={onConfigure ? `${name}. Options available` : name}
      aria-description={modifierBadge}
      aria-keyshortcuts={onConfigure ? 'Shift+Enter' : undefined}
      className={cn(
        // min-h, not h: a wrapped stock chip grows the card instead of running under the stepper.
        'relative flex min-h-60 cursor-pointer flex-col overflow-hidden rounded-lg bg-white shadow-sm transition-shadow hover:shadow-md',
        compact && 'min-h-[88px] border-s-4',
        compact && categoryAccentClassName,
        isDisabled && 'pointer-events-none cursor-not-allowed opacity-50',
        className
      )}
      onClick={isDisabled ? undefined : handleQuickAdd}
      onDoubleClick={isDisabled || !onConfigure ? undefined : handleConfigure}
      onContextMenu={
        isDisabled || !onConfigure
          ? undefined
          : (e) => {
              e.preventDefault()
              handleConfigure()
            }
      }
      onPointerDown={onConfigure ? handlePointerDown : undefined}
      onPointerMove={onConfigure ? handlePointerMove : undefined}
      onPointerUp={onConfigure ? clearLongPress : undefined}
      onPointerCancel={onConfigure ? clearLongPress : undefined}
      onPointerLeave={onConfigure ? clearLongPress : undefined}
      onKeyDown={(e) => {
        if (isDisabled) return
        if (onConfigure && ((e.key === 'Enter' && e.shiftKey) || e.key === 'ContextMenu')) {
          e.preventDefault()
          handleConfigure()
          return
        }
        if (e.key === 'Enter' || e.key === ' ') {
          e.preventDefault()
          handleQuickAdd()
        }
      }}
      aria-disabled={isDisabled || undefined}
    >
      <div className={cn('relative h-24 shrink-0', compact && 'order-last h-0', compactBadgeRow && 'h-7')}>
        {showImage ? (
          <img
            src={imageUrl!}
            alt={name}
            className="h-full w-full object-cover"
            style={{ filter: 'saturate(0.7) brightness(0.95)' }}
            onError={() => setImageFailed(true)}
          />
        ) : compact ? null : (
          <div className="flex h-full w-full items-center justify-center bg-gray-200 text-2xl font-medium text-gray-400">
            {name.slice(0, 2).toUpperCase()}
          </div>
        )}
        {promoBadge && !unavailableMessage && (
          <span
            data-testid="menu-item-promo-badge"
            title={promoBadge}
            className="absolute bottom-1.5 start-1.5 max-w-[calc(100%-0.75rem)] truncate rounded bg-emerald-600/95 px-2 py-0.5 text-[10px] font-semibold text-white shadow-sm"
          >
            {promoBadge}
          </span>
        )}
        {unavailableMessage && (
          <span className="absolute end-1 top-1 rounded bg-gray-900/80 px-2 py-0.5 text-[10px] font-medium text-white">
            {unavailableMessage}
          </span>
        )}
      </div>
      <div className="flex flex-1 flex-col p-3">
        <h3 className={cn('line-clamp-2 text-sm font-medium leading-5 text-gray-900', reserveActionSpace && 'me-11')} title={name}>
          {name}
        </h3>
        {/* The course gets a row of its own so it is never squeezed against the
            price ("Bevera…"); the row is kept when there is no course so prices
            line up across the grid. Price and stock chip share the next row and
            end above the stepper zone: on a 2-column phone grid the card is
            ~166px wide and the stepper alone is ~112px, so neither may sit
            beside it. */}
        <p className={cn(
          'max-w-full truncate text-xs leading-4 text-gray-500',
          compactWhenNoImage && course && 'self-start rounded-full bg-gray-100 px-2',
          reserveActionSpace && 'me-11 whitespace-normal break-words'
        )} title={course}>
          {course || '\u00a0'}
        </p>
        <div className="mt-1 flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1">
          <span className="shrink-0 text-sm font-semibold tabular-nums text-gray-900">
            {priceLabel}
          </span>
          {originalPriceLabel ? (
            <span className="shrink-0 text-xs tabular-nums text-gray-400 line-through">
              {originalPriceLabel}
            </span>
          ) : null}
          {modifierBadge && <Badge size="sm">{modifierBadge}</Badge>}
          {availabilityTag ? (
            <Badge size="tag" variant={availabilityTag.variant}>
              {availabilityTag.showDot ? (
                <span className="h-[5px] w-[5px] flex-none rounded-full bg-current" />
              ) : null}
              {availabilityTag.text}
            </Badge>
          ) : null}
        </div>
        {daypartLabel ? (
          <p className="mt-1 truncate text-[11px] font-medium text-gray-500" title={daypartLabel}>
            {daypartLabel}
          </p>
        ) : null}
        {hasStepper ? <div className="mt-auto h-11 shrink-0" aria-hidden /> : null}
      </div>
      {showQtyControls && (
        <div
          role="group"
          aria-label={`${name} quantity ${formatQty(quantity)}`}
          className={cn(
            'absolute bottom-2 end-2 z-10 flex max-w-[calc(100%-1rem)] items-center rounded-md bg-white/95 shadow',
            compactBadgeRow && 'bottom-9'
          )}
          onClick={(e) => e.stopPropagation()}
          onDoubleClick={(e) => e.stopPropagation()}
          onPointerDown={(e) => e.stopPropagation()}
          onKeyDown={(e) => e.stopPropagation()}
        >
          <button
            type="button"
            aria-label={`Decrease ${name}`}
            disabled={!canDecrement}
            className={cn(
              'inline-flex h-11 w-11 shrink-0 items-center justify-center rounded-md text-gray-800',
              'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-blue-500',
              'disabled:pointer-events-none disabled:opacity-40'
            )}
            onClick={(e) => {
              e.stopPropagation()
              onDecrement?.()
            }}
          >
            <Minus className="h-4 w-4" aria-hidden />
          </button>
          <span
            className="min-w-6 shrink text-center text-sm font-semibold tabular-nums text-gray-900"
            aria-live="polite"
          >
            {formatQty(quantity)}
          </span>
          <button
            type="button"
            aria-label={`Increase ${name}`}
            disabled={!canIncrement}
            className={cn(
              'inline-flex h-11 w-11 shrink-0 items-center justify-center rounded-md text-gray-800',
              'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-blue-500',
              'disabled:pointer-events-none disabled:opacity-40'
            )}
            onClick={(e) => {
              e.stopPropagation()
              onIncrement?.()
            }}
          >
            <Plus className="h-4 w-4" aria-hidden />
          </button>
        </div>
      )}
    </div>
  )
}
