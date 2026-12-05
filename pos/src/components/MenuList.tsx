import { useEffect, useMemo } from 'react';
import { usePOSStore } from '../store/pos-store';
import { hasModifierGroups } from '../lib/condiment';
import MenuCard from './MenuCard';
import { Spinner, type AvailabilityActions } from '@ury/ui';
import { cn } from '@ury/ui';
import { t } from '../i18n';
import { sortMenuItemsByAvailability } from '../lib/use-menu-availability';
import type { MenuAvailability } from '../lib/availability-api';

const EMPTY_AVAILABILITY: MenuAvailability = {};

interface MenuListProps {
  manageAvailability?: boolean;
  pageItems?: string[];
  onItemClick: (item: any) => void;
  availabilityMap?: MenuAvailability;
  /** The counts in availabilityMap could not be re-read; cards mark them unconfirmed. */
  availabilityStale?: boolean;
  itemAvailabilityActions?: (item: string) => AvailabilityActions;
}

const MenuList: React.FC<MenuListProps> = ({ manageAvailability, pageItems, onItemClick, availabilityMap = EMPTY_AVAILABILITY, availabilityStale = false, itemAvailabilityActions }) => {
  const {
    menuItems,
    menuLoading,
    menuUnavailableOffline,
    error,
    selectedCategory,
    searchQuery,
    setSearchQuery,
    quickFilter,
    fetchMenuItems,
    isMenuInteractionDisabled,
    isOrderInteractionDisabled,
    posProfile,
    currency,
  } = usePOSStore();

  useEffect(() => {
    fetchMenuItems();
  }, [fetchMenuItems]);

  const query = searchQuery.trim();
  const filteredItems = useMemo(() => {
    const page = pageItems && new Set(pageItems);
    const searchTerm = query.toLowerCase();
    const filtered = menuItems.filter(item => {
      const matchesCategory = Boolean(query) || (page ? page.has(item.item) : !selectedCategory || item.course === selectedCategory);
      const matchesSearch = !query ||
        item.name.toLowerCase().includes(searchTerm) ||
        item.item.toLowerCase().includes(searchTerm);
      const matchesFilter = quickFilter === 'all' || 
        (quickFilter === 'special' && item.special_dish === 1);
      
      return matchesCategory && matchesSearch && matchesFilter;
    });

    return sortMenuItemsByAvailability(filtered, availabilityMap);
  }, [pageItems, menuItems, selectedCategory, query, quickFilter, availabilityMap]);

  const isInteractionDisabled = isMenuInteractionDisabled() || isOrderInteractionDisabled();

  return (
    <div className="flex-1 overflow-auto bg-muted [&::-webkit-scrollbar]:hidden [-ms-overflow-style:none] [scrollbar-width:none]">
      <div className="max-w-screen-xl mx-auto p-4 pb-40">
        {query && !menuLoading && !error && !menuUnavailableOffline && (
          <div className="mb-2 flex items-center justify-between gap-2 text-sm">
            <span role="status" className="min-w-0 truncate">
              {t(filteredItems.length === 1 ? 'menu.search_result' : 'menu.search_results', { count: filteredItems.length, query })}
            </span>
            <button type="button" className="shrink-0 rounded px-2 py-1 underline" onClick={() => setSearchQuery('')}>
              {t('common.clear')}
            </button>
          </div>
        )}
        {menuLoading ? (
          <div className="h-96">
            <Spinner message={t('common.loading_menu_items')} />
          </div>
        ) : error || menuUnavailableOffline ? (
          <div className="flex items-center justify-center h-96">
            <div className="text-red-600 text-center">
              <p className="text-lg font-medium">{t('common.error_loading_menu_items')}</p>
              {error && <p className="text-sm mt-2">{error}</p>}
            </div>
          </div>
        ) : filteredItems.length === 0 ? (
          <div className="flex items-center justify-center h-96">
            <div className="text-gray-500 text-center">
              <p className="text-lg font-medium">{t('common.no_items_found')}</p>
              <p className="text-sm mt-2">{t('common.try_adjusting_filters')}</p>
            </div>
          </div>
        ) : (
          <div className={cn(
            "grid grid-cols-[repeat(auto-fill,minmax(148px,1fr))] gap-3",
            query && "gap-2",
            isInteractionDisabled && "opacity-50 pointer-events-none"
          )}>
            {filteredItems.map((item) => (
              <MenuCard
                key={item.id}
                currency={posProfile?.currency || currency}
                id={item.id}
                hasModifiers={hasModifierGroups(item)}
                name={item.name}
                price={item.price}
                promoRate={item.promo_rate}
                promoLabel={item.promo_label}
                unavailableDaypart={item.unavailable_daypart}
                daypartLabel={item.daypart_label}
                item_image={item.image}
                manageAvailability={manageAvailability}
                hideCourse={Boolean(selectedCategory && !pageItems && !query)}
                course={item.course_label || item.course}
                item={item.item}
                onClick={() => onItemClick(item)}
                disabled={isInteractionDisabled}
                availability={availabilityMap[item.item]}
                availabilityStale={availabilityStale}
                availabilityActions={itemAvailabilityActions?.(item.item)}
              />
            ))}
          </div>
        )}
      </div>
    </div>
  );
};

export default MenuList;
