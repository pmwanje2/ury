import { Grid3X3 } from 'lucide-react';
import { CategoryIcon } from '../lib/category-icons';
import { usePOSStore } from '../store/pos-store';
import { SidePane, SidePaneItem } from '@ury/ui';
import { getSessionUser } from '@ury/core';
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
    <SidePane id="pos-categories" title={t('pos_sidebar.categories')} user={getSessionUser()} disabled={disabled}
      labels={{collapse:t('side_pane.collapse'), expand:t('side_pane.expand'), resize:t('side_pane.resize')}}>
      <SidePaneItem icon={<Grid3X3 size={16} />} label={t('pos_sidebar.all_items')} count={menuItems.length}
        active={!selectedCategory} onClick={() => setSelectedCategory('')} />
      {categories.map(category => {
        const count = counts.get(category.name);
        if (!count) return null;
        const label = tData(category.label);
        return <SidePaneItem key={category.name} label={label} count={count} active={selectedCategory === category.name}
          onClick={() => setSelectedCategory(category.name)}
          icon={<CategoryIcon name={category.icon} courseName={category.name} className="size-4"
            fallback={<span className="text-xs font-bold">{Array.from(label).slice(0,2).join('').toLocaleUpperCase()}</span>} />} />;
      })}
      {/* Comment Dialog is rendered from sidebar but triggered from order panel, to not mount it on every order panel render */}
      <CommentDialog
        isOpen={showCommentDialog}
        onClose={() => setShowCommentDialog(false)}
        onSave={handleCommentSave}
        initialComment={orderComment}
      />
    </SidePane>
  );
};

export default Sidebar; 