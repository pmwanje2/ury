import { useEffect, useState, type FC } from 'react';
import { createPortal } from 'react-dom';
import { Button, Dialog, DialogContent, DialogFooter, DialogHeader, DialogTitle, MenuItemCard, type AvailabilityActions } from '@ury/ui';
import { formatCurrency } from '@ury/core';
import { t } from '../i18n';
import { categoryAccentForCourse } from '../lib/category-accent';
import {
  getAvailabilityMessage,
  isUnavailable,
  type ItemAvailability,
} from '../lib/availability-api';

interface MenuCardProps {
  hasModifiers?: boolean;
  id: string;
  name: string;
  price: number;
  promoRate?: number | null;
  promoLabel?: string | null;
  unavailableDaypart?: boolean;
  daypartLabel?: string | null;
  item_image: string | null;
  course?: string;
  hideCourse?: boolean;
  manageAvailability?: boolean;
  item: string;
  onClick?: () => void;
  disabled?: boolean;
  availability?: ItemAvailability | null;
  /** The count could not be re-read (offline or a failed refresh). */
  availabilityStale?: boolean;
  availabilityActions?: AvailabilityActions;
  currency?: string;
}

const MenuCard: FC<MenuCardProps> = ({
  hasModifiers,
  name,
  price,
  promoRate,
  promoLabel,
  unavailableDaypart = false,
  daypartLabel,
  item_image,
  course, hideCourse, manageAvailability,
  onClick,
  disabled,
  availability,
  availabilityStale = false,
  availabilityActions,
  currency,
}) => {
  const unavailable = isUnavailable(availability);
  const unavailableMessage = unavailable
    ? getAvailabilityMessage(availability?.reason_code)
    : null;
  // Simphony shows "[N]?" while it cannot confirm a count; a sold-out item stays blocked.
  const qtyLeft = (qty: number) => t(availabilityStale ? 'menu.qty_left_unconfirmed' : 'menu.qty_left', { qty });

  // Determine badge variant and text for availability status
  const getAvailabilityTag = (): {
    variant: 'tagDestructive' | 'tagWarning' | 'tagSuccess';
    text: string;
    showDot: boolean;
  } | null => {
    if (!availability) return null;

    if (unavailable) {
      return {
        variant: 'tagDestructive',
        text: unavailableMessage || t('menu.unavailable'),
        showDot: false,
      };
    }

    if (availability.available_qty != null && availability.available_qty < 5) {
      return {
        variant: 'tagWarning',
        text: qtyLeft(availability.available_qty),
        showDot: false,
      };
    }

    if (availability.available_qty == null) {
      if (availability.stock_policy_mode === 'NATIVE' && availability.source === 'CATALOG') return null;
      return { variant: 'tagSuccess', text: t('menu.available_chip'), showDot: true };
    }

    return {
      variant: 'tagSuccess',
      text: qtyLeft(availability.available_qty),
      showDot: true,
    };
  };

  const availabilityTag = getAvailabilityTag();
  const hasPromo = promoRate != null && Number.isFinite(promoRate) && promoRate < price;
  const effectivePriceLabel = formatCurrency(hasPromo ? promoRate! : price, currency);
  const originalPriceLabel = hasPromo ? formatCurrency(price, currency) : null;
  const effectiveDaypartLabel = unavailableDaypart
    ? (daypartLabel || t('menu.daypart_available'))
    : null;

  const [updating, setUpdating] = useState(false);
  const [confirming, setConfirming] = useState(false);
  const managing = manageAvailability && !!availabilityActions;
  const manual = availability?.manual_status === 'Sold Out' || availability?.reason_code === 'SOLD_OUT_MANUAL';
  const canMarkSoldOut = managing && !disabled && !manual;
  useEffect(() => {
    if (!canMarkSoldOut) setConfirming(false);
  }, [canMarkSoldOut]);

  async function updateAvailability(status: 'Available' | 'Sold Out') {
    if (!managing || disabled || updating) return;
    if (status === 'Available' ? !manual || !availabilityActions.canRestore : manual) return;
    setConfirming(false);
    setUpdating(true);
    try {
      await availabilityActions.update({ status });
    } catch { /* The register displays the API error or approval prompt. */ }
    finally { setUpdating(false); }
  }
  function requestAvailabilityChange() {
    if (manual) void updateAvailability('Available');
    else setConfirming(true);
  }

  const tile = (
    <MenuItemCard
      modifierBadge={hasModifiers ? t('product_dialog.modifiers') : undefined}
      name={name}
      priceLabel={effectivePriceLabel}
      originalPriceLabel={originalPriceLabel}
      promoBadge={hasPromo ? (promoLabel || undefined) : undefined}
      daypartLabel={effectiveDaypartLabel}
      imageUrl={item_image}
      compactWhenNoImage
      categoryAccentClassName={categoryAccentForCourse(course)}
      course={hideCourse ? undefined : course}
      className={managing ? 'h-full border-2 border-amber-500' : undefined}
      onClick={managing ? requestAvailabilityChange : onClick}
      disabled={disabled || (managing ? updating || (manual && !availabilityActions.canRestore) : unavailable || unavailableDaypart)}
      availabilityTag={availabilityTag}
    />
  );

  if (!managing) return tile;
  return (
    <div className="flex flex-col rounded-lg bg-amber-100">
      <span aria-hidden="true" className="self-start px-2 text-xs font-bold text-amber-950">86</span>
      {tile}
      {confirming && canMarkSoldOut && createPortal(
        <Dialog open onOpenChange={setConfirming}>
          <DialogContent>
            <DialogHeader><DialogTitle>{t('menu.mark_sold_out')}</DialogTitle></DialogHeader>
            <p className="break-words py-3">{name}</p>
            <DialogFooter>
              <Button variant="outline" onClick={() => setConfirming(false)}>{t('common.cancel')}</Button>
              <Button onClick={() => void updateAvailability('Sold Out')}>{t('checks.confirm_sold_out')}</Button>
            </DialogFooter>
          </DialogContent>
        </Dialog>,
        document.body,
      )}
    </div>
  );
};

export default MenuCard;
