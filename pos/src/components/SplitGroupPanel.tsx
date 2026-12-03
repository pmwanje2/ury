import { useEffect, useState } from 'react';
import { recombinePlan, type RecombinePlan } from '../lib/check-display';
import { cn } from '@ury/ui';
import { formatCurrency } from '@ury/core';
import { getSplitGroup, type SplitGroupInvoice } from '../lib/invoice-api';
import { t } from '../i18n';
import { formatGuestSubtitle } from '../lib/order-display';
import { Spinner } from '@ury/ui';
import { Button } from '@ury/ui';

interface SplitGroupPanelProps {
  invoiceName: string;
  currency?: string;
  onOpenInvoice: (invoice: SplitGroupInvoice) => void;
  onPrintInvoice?: (invoice: SplitGroupInvoice) => void | Promise<void>;
  onGroupChange?: (name: string, invoices: SplitGroupInvoice[]) => void;
  onRecombine?: (plan: RecombinePlan) => void;
  printingInvoiceName?: string | null;
}

const SplitGroupPanel = ({ invoiceName, currency, onOpenInvoice, onPrintInvoice, onRecombine, onGroupChange, printingInvoiceName }: SplitGroupPanelProps) => {
  const [invoices, setInvoices] = useState<SplitGroupInvoice[]>([]);
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    let cancelled = false;

    const load = async () => {
      setLoading(true);
      try {
        const result = await getSplitGroup(invoiceName);
        if (!cancelled) {
          setInvoices(result.invoices);
          onGroupChange?.(invoiceName, result.invoices);
        }
      } catch {
        if (!cancelled) {
          setInvoices([]);
          onGroupChange?.(invoiceName, []);
        }
      } finally {
        if (!cancelled) setLoading(false);
      }
    };

    load();
    return () => {
      cancelled = true;
    };
  }, [invoiceName, onGroupChange]);

  if (loading) {
    return (
      <div className="mb-6 flex items-center gap-2 text-sm text-gray-500">
        <Spinner className="h-4 w-4" hideMessage  message={t('common.loading')} />
        {t('common.loading')}
      </div>
    );
  }

  if (invoices.length < 2) {
    return null;
  }

  const plan = recombinePlan(invoices);
  return (
    <div aria-label={t('bill_split.related_bills')} className="flex h-14 min-w-0 items-center gap-2">
      <div className="flex min-w-0 flex-1 items-center gap-2 overflow-x-auto">
        {invoices.map(invoice => {
          const current = invoice.name === invoiceName;
          return <div key={invoice.name} className="flex shrink-0 items-center gap-1">
            <Button variant="outline" type="button" role="button" aria-current={current || undefined} tabIndex={current ? -1 : 0}
              onClick={() => !current && onOpenInvoice(invoice)}
              className={cn('h-10 whitespace-nowrap rounded border px-2 text-xs', current && 'border-primary bg-primary-50')}>
              <bdi>{invoice.split_index}/{invoice.split_total}</bdi> · <bdi>{invoice.name}</bdi>
              <span className="mx-1" aria-hidden="true">·</span><span>{formatGuestSubtitle(invoice.custom_guest_label, invoice.customer_name, invoice.customer)}</span>
              <span aria-hidden="true">·</span>
              <bdi>{formatCurrency(invoice.rounded_total, invoice.currency || currency, { fixedPrecision: true })}</bdi>
              <span> · {t(invoice.docstatus === 1 ? 'bill_split.paid_bill' : 'bill_split.open_bill')}</span>
            </Button>
            {!current && onPrintInvoice && <Button size="sm" variant="outline" disabled={printingInvoiceName === invoice.name}
              onClick={() => void onPrintInvoice(invoice)}>{t('order.print')}</Button>}
          </div>;
        })}
      </div>
      {plan && onRecombine && <Button size="sm" variant="outline" className="shrink-0"
        onClick={() => onRecombine(plan)}>{t('bill_merge.recombine')}</Button>}
    </div>
  );
};
export default SplitGroupPanel;
