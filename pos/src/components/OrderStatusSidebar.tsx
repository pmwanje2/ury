import { Archive, Clock, FilePen, ReceiptText, History, CircleCheck, Layers, Undo2 } from 'lucide-react';
import { SidePane, SidePaneItem } from '@ury/ui';
import { getSessionUser } from '@ury/core';
import { Link } from 'react-router-dom';
import { getOrderStatusTypes, OrderStatusType } from '../data/order-types';
import { usePOSStore } from '../store/pos-store';
import { t } from '../i18n';

interface OrderStatusSidebarProps {
  disabled?: boolean;
  settledHref?: string;
  selectedStatus: OrderStatusType;
  setSelectedStatus: (status: OrderStatusType) => void;
  /** Open checks in a queue; undefined (not shown) when unknown or not counted. */
  getStatusCount?: (status: OrderStatusType) => number | undefined;
}

const OrderStatusSidebar = ({ 
  disabled, settledHref,
  selectedStatus,
  setSelectedStatus,
  getStatusCount,
}: OrderStatusSidebarProps) => {
  const { posProfile } = usePOSStore();
  
  // Get the appropriate status types based on POS profile settings
  const statusTypes = getOrderStatusTypes(posProfile?.view_all_status, posProfile?.paid_limit);

  const icons = { Outstanding:Clock, Draft:ReceiptText, Unbilled:FilePen, 'Recently Paid':History, Paid:CircleCheck, Consolidated:Layers, Return:Undo2 };
  return <SidePane id="orders-status" title={t('orders.status_title')} user={getSessionUser()} disabled={disabled}
    labels={{collapse:t('side_pane.collapse'), expand:t('side_pane.expand'), resize:t('side_pane.resize')}}
    listClassName="flex flex-row flex-wrap gap-1 lg:flex-col lg:flex-nowrap"
    footer={settledHref && <><Link className="flex min-h-11 items-center gap-2 rounded-md p-2 text-blue-700" to={settledHref} title={t('orders.settled_closed')}>
      <Archive size={16} /><span className="[[data-collapsed=true]_&]:sr-only">{t('orders.settled_closed')}</span>
    </Link><Link className="block p-2 text-red-800" to={settledHref+'?status=cancelled'}>{t('inquiry.Cancelled')}</Link></>}>
    {statusTypes.map(({value}) => {
      const status = value as OrderStatusType;
      const Icon = icons[status];
      return <SidePaneItem key={value} icon={<Icon size={16} />} label={t(`order_status_types.${value.toLowerCase().replace(/ /g,'_')}`)}
        count={getStatusCount?.(status)} active={selectedStatus === status} onClick={() => setSelectedStatus(status)} />;
    })}
  </SidePane>;
};
export default OrderStatusSidebar;
