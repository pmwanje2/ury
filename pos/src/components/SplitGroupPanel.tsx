import {OpenVoidLines} from './VoidLines';
import { useEffect, useState } from 'react';
import { recombinePlan, type RecombinePlan } from '../lib/check-display';
import { cn } from '@ury/ui';
import { formatCurrency } from '@ury/core';
import { getSplitGroup, type SplitGroupInvoice } from '../lib/invoice-api';
import { t } from '../i18n';
import { formatGuestSubtitle } from '../lib/order-display';
import { Spinner } from '@ury/ui';
import { Button } from '@ury/ui';

import { useBillLabel } from '../lib/use-bill-print';

function SplitPrintLabel({invoice, profile, revision}: {invoice: string; profile: string; revision?: number}) {
  return <>{useBillLabel(invoice, profile, revision)}</>;
}

interface SplitGroupPanelProps {
  invoiceName: string;
  refreshVersion?: number;
  currency?: string;
  onOpenInvoice: (invoice: SplitGroupInvoice) => void;
  onPrintInvoice?: (invoice: SplitGroupInvoice) => void | Promise<void>;
  onGroupChange?: (name: string, invoices: SplitGroupInvoice[]) => void;
  onRecombine?: (plan: RecombinePlan) => void;
  billProfile?: string;
  printRevision?: number;
  printingInvoiceName?: string | null;
}

const SplitGroupPanel = ({ invoiceName, refreshVersion, currency, onOpenInvoice, onPrintInvoice, onRecombine, onGroupChange, printingInvoiceName, billProfile, printRevision }: SplitGroupPanelProps) => {
  const [group, setGroup] = useState<{ name: string; invoices: SplitGroupInvoice[] } | null>(null);

  useEffect(() => {
    let cancelled = false;

    async function load() {
      let invoices: SplitGroupInvoice[];
      try {
        const result = await getSplitGroup(invoiceName);
        invoices = result?.invoices ?? [];
      } catch {
        invoices = [];
      }
      if (cancelled) return;
      setGroup({ name: invoiceName, invoices });
      onGroupChange?.(invoiceName, invoices);
    }

    load();
    return () => {
      cancelled = true;
    };
  }, [invoiceName, refreshVersion, onGroupChange]);

  if (group?.name !== invoiceName) {
    return (
      <div className="mb-6 flex items-center gap-2 text-sm text-gray-500">
        <Spinner className="h-4 w-4" hideMessage  message={t('common.loading')} />
        {t('common.loading')}
      </div>
    );
  }

  const { invoices } = group;
  if (invoices.length < 2) {
    return null;
  }

  const plan = recombinePlan(invoices);
  return (
    <><div aria-label={t('bill_split.related_bills')} className="flex h-14 min-w-0 items-center gap-2">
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
              onClick={() => void onPrintInvoice(invoice)}>{billProfile ? <SplitPrintLabel invoice={invoice.name} profile={billProfile} revision={printRevision} /> : t('order.print')}</Button>}
          </div>;
        })}
      </div>
      {plan && onRecombine && <Button size="sm" variant="outline" className="shrink-0"
        onClick={() => onRecombine(plan)}>{t('bill_merge.recombine')}</Button>}
    </div>
    {invoices.map(invoice => <OpenVoidLines key={invoice.name} invoice={invoice.name} showInvoice
      revision={group} currency={invoice.currency || currency} />)}</>
  );
};
export default SplitGroupPanel;
