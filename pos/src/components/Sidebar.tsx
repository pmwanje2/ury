import { Grid3X3 } from 'lucide-react';
import { CategoryIcon } from '../lib/category-icons';
import { usePOSStore } from '../store/pos-store';
import { SidebarContainer, SidebarCard, SidebarActiveIndicator, sidebarItemVariants, Button, Badge } from '@ury/ui';
import CommentDialog from './CommentDialog';
import { useEffect, useMemo, useState } from 'react';
import { t, tData } from '../i18n';

interface SidebarProps {
  disabled?: boolean;
}

const Sidebar = ({ disabled }: SidebarProps) => {
  const { selectedCategory, setSelectedCategory, menuItems, menuLoading, menuUnavailableOffline, error, categories, orderComment, setOrderComment } = usePOSStore();
  const [showCommentDialog, setShowCommentDialog] = useState(false);

  const counts = useMemo(() => {
    const byCourse = new Map<string, number>();
    for (const item of menuItems) {
      byCourse.set(item.course, (byCourse.get(item.course) ?? 0) + 1);
    }
    return byCourse;
  }, [menuItems]);

  useEffect(() => {
    if (selectedCategory && !menuLoading && !menuUnavailableOffline && !error && !counts.has(selectedCategory)) {
      setSelectedCategory('');
    }
  }, [counts, selectedCategory, menuLoading, menuUnavailableOffline, error, setSelectedCategory]);

  const handleCommentSave = (comment: string) => {
    setOrderComment(comment);
  };

  return (
    <SidebarContainer className="w-48" disabled={disabled}>
      {/* Categories List */}
      <nav className="flex-1 p-3 overflow-y-auto">
        <SidebarCard className="p-3">
          {/* Section Title */}
          <h2 className="text-xs font-medium text-gray-500 uppercase tracking-wide mb-3 px-1">
            {t('pos_sidebar.categories')}
          </h2>
          
          {/* All Items */}
          <Button
            onClick={() => setSelectedCategory('')}
            variant="ghost"
            className={sidebarItemVariants({ active: selectedCategory === '' }) + ' mb-1'}
            disabled={disabled}
          >
            {/* Active indicator bar */}
            {selectedCategory === '' && <SidebarActiveIndicator />}
            
            <div className="flex min-w-0 flex-1 items-center gap-3 ms-1">
              <Grid3X3 className="w-4 h-4 text-gray-500" />
              <span className="min-w-0 flex-1 truncate" title={t('pos_sidebar.all_items')}>{t('pos_sidebar.all_items')}</span>
            </div>
            
            <Badge variant="secondary" size="sm" className="shrink-0 text-xs text-gray-500 bg-gray-100 min-w-[24px] text-center">
              {menuItems.length}
            </Badge>
          </Button>

          {/* Divider */}
          <div className="h-px bg-gray-200 my-3 mx-1" />

          {/* Category Items */}
          <div className="space-y-1">
            {categories.map((category) => {
              const count = counts.get(category.name) ?? 0;
              const isActive = selectedCategory === category.name;
              if (count === 0) return null;
              return (
                <Button
                  key={category.name}
                  onClick={() => setSelectedCategory(category.name)}
                  variant="ghost"
                  className={sidebarItemVariants({ active: isActive })}
                  disabled={disabled}
                >
                  {/* Active indicator bar */}
                  {isActive && <SidebarActiveIndicator />}
                  <div className="flex min-w-0 flex-1 items-center gap-3 ms-1">
                    <CategoryIcon
                      name={category.icon}
                      courseName={category.name}
                      className="w-4 h-4 text-gray-500 flex-shrink-0"
                    />
                    <span className="min-w-0 flex-1 truncate text-start" title={tData(category.label)}>{tData(category.label)}</span>
                  </div>
                  <Badge variant="secondary" size="sm" className="shrink-0 text-xs text-gray-500 bg-gray-100 min-w-[24px] text-center">
                    {count}
                  </Badge>
                </Button>
              );
            })}
          </div>
        </SidebarCard>
      </nav>

      {/* Comment Dialog is rendered from sidebar but triggered from order panel, to not mount it on every order panel render */}
      <CommentDialog
        isOpen={showCommentDialog}
        onClose={() => setShowCommentDialog(false)}
        onSave={handleCommentSave}
        initialComment={orderComment}
      />
    </SidebarContainer>
  );
};

export default Sidebar; 