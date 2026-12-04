import { useEffect, useRef, useState } from 'react';
import { call, formatCurrency } from '@ury/core';
import { KpiStrip, type KpiItemProps, DataTable, type DataTableColumn, Button, PageHeader } from '@ury/ui';
import { ChevronLeft, ChevronRight, AlertTriangle } from 'lucide-react';
import { useBranchContext } from '../../context/BranchContext';
import { DateRangeFilter, type DateRangeValue } from '../../components/reports/DateRangeFilter';
import { DeskLink } from '../../components/DeskLink';
import { toApiDate } from '../../lib/reportDate';
import { startOfMonth, endOfDay, parseISO, isValid } from 'date-fns';
import { __ } from '../../i18n';

import { VoidedItems } from "./VoidedItems";

interface CancelledInvoiceRow {
  date: string;
  time: string;
  invoice: string;
  amount: number;
  item_count: number;
  cancelled_value: number;
  cancelled_by: string;
  cancellation_reason: string | null;
}

interface CancelledInvoicesData {
  invoices: CancelledInvoiceRow[];
  summary: { total_count: number; total_amount: number; unique_cancellers: number; avg_amount: number };
  pagination: { page: number; page_size: number; total: number; total_pages: number };
}

const PAGE_SIZE = 50;
// A cancelled invoice worth more than 2x the average is flagged for review —
// matches the research brief's fraud/loss-prevention framing for this report.
const HIGH_VALUE_MULTIPLIER = 2;

export function CancelledInvoices() {
  const { activeBranchId, branches, setActiveBranchId } = useBranchContext();
  const linkedBranch = useRef(new URLSearchParams(location.search).get('branch'));
  useEffect(() => {
    if (linkedBranch.current && branches?.some(branch => branch.id === linkedBranch.current)) {
      setActiveBranchId(linkedBranch.current);
      linkedBranch.current = null;
    }
  }, [branches, setActiveBranchId]);
  const query = new URLSearchParams(location.search);
  const readTab = () => new URLSearchParams(location.search).get('tab') === 'cancelled_checks' ? 'cancelled_checks' : 'voided_items';
  const [tab, setTab] = useState(readTab);
  const [range, setRange] = useState<DateRangeValue>(() => {
    const from = parseISO(query.get('start_date') || '');
    const to = parseISO(query.get('end_date') || '');
    return {from: isValid(from) ? from : startOfMonth(new Date()), to: isValid(to) ? to : endOfDay(new Date())};
  });
  const branch = activeBranchId === 'all' ? undefined : activeBranchId;
  useEffect(() => {
    const update = () => setTab(readTab());
    window.addEventListener('popstate', update);
    return () => window.removeEventListener('popstate', update);
  }, []);
  return <div className="space-y-6">
    <PageHeader title={__('Voids & Cancellations')} actions={<DateRangeFilter value={range} onChange={setRange} />} />
    <div role="tablist" className="flex gap-4 border-b">
      {(['voided_items', 'cancelled_checks'] as const).map(key => <button key={key} role="tab" aria-selected={key === tab}
        className={tab === key ? 'border-b-2 font-semibold' : ''} onClick={() => {
          query.set('tab', key);
          history.pushState(null, '', '?' + query);
          setTab(key);
        }}>{key === 'voided_items' ? __('Voided items') : __('Cancelled checks')}</button>)}
    </div>
    {tab === 'voided_items' ? <VoidedItems branch={branch} range={range} /> : <CancelledChecks branch={branch} range={range} />}
  </div>;
}

function CancelledChecks({branch, range}: {branch?: string; range: DateRangeValue}) {
  const [page, setPage] = useState(1);
  const [data, setData] = useState<CancelledInvoicesData | null>(null);
  const [isLoading, setIsLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let current = true;
    async function fetchData() {
      setData(null);
      setIsLoading(true);
      try {
        setError(null);

        const res = await call<{ message: CancelledInvoicesData }>('ury.ury.report_api.sales.get_cancelled_invoices', {
          tab: 'cancelled_checks', branch,
          start_date: toApiDate(range.from),
          end_date: toApiDate(range.to),
          page,
          page_size: PAGE_SIZE,
        });
        if (current) setData(res.message ?? (res as unknown as CancelledInvoicesData));
      } catch (err) {
        if (current) setError(err instanceof Error ? err.message : __('Failed to load report data.'));
      } finally {
        if (current) setIsLoading(false);
      }
    }
    void fetchData();
    return () => { current = false; };
  }, [branch, range, page]);

  useEffect(() => {
    setPage(1);
  }, [branch, range]);



  const threshold = data ? data.summary.avg_amount * HIGH_VALUE_MULTIPLIER : Infinity;

  const columns: DataTableColumn<CancelledInvoiceRow>[] = [
    { key: 'date', header: __('Date') },
    { key: 'time', header: __('Time') },
    {
      key: 'invoice',
      header: __('Invoice'),
      render: (r) => (
        <span className="inline-flex items-center gap-1.5">
          <a href={'/pos/orders/settled?status=cancelled&check=' + encodeURIComponent(r.invoice)}>{r.invoice}</a>
          {/* Link to editable desk document; this report is read-only */}
          <DeskLink doctype="POS Invoice" name={r.invoice} iconOnly />
        </span>
      ),
    },
    {
      key: 'amount',
      header: __('Amount'),
      align: 'right',
      render: (r) => (
        <span className={r.amount > threshold ? 'flex items-center gap-1 text-red-600 font-semibold' : ''}>
          {r.amount > threshold && <AlertTriangle className="w-3.5 h-3.5" />}
          {formatCurrency(r.amount)}
        </span>
      ),
    },
    { key: 'item_count', header: __('Cancelled quantity') },
    { key: 'cancelled_value', header: __('Cancelled value'), render: r => formatCurrency(r.cancelled_value) },
    { key: 'cancelled_by', header: __('Approved by') },
    { key: 'cancellation_reason', header: __('Reason'), render: (r) => r.cancellation_reason || '—' },
  ];

  const pagination = data?.pagination;

  return (
    <div className="space-y-6">
      {error && (
        <div className="rounded-md border border-red-200 bg-red-50 px-4 py-3 text-sm text-red-700">
          {error}
        </div>
      )}

      {data && (
        <KpiStrip
          items={[
            { label: __('Total Cancelled'), value: data.summary.total_count },
            { label: __('Total Amount'), value: formatCurrency(data.summary.total_amount) },
            { label: __('Unique Cancellers'), value: data.summary.unique_cancellers },
          ] satisfies KpiItemProps[]}
        />
      )}

      <DataTable columns={columns} rows={data?.invoices ?? []} isLoading={isLoading} />

      {pagination && pagination.total_pages > 1 && (
        <div className="flex items-center justify-between text-sm">
          <span className="text-muted-foreground">
            {__('Page {0} of {1}', [pagination.page, pagination.total_pages])}
          </span>
          <div className="flex gap-2">
            <Button variant="outline" disabled={page <= 1} onClick={() => setPage((p) => Math.max(1, p - 1))}>
              <ChevronLeft className="w-4 h-4 rtl:-scale-x-100" /> {__('Prev')}
            </Button>
            <Button
              variant="outline"
              disabled={page >= pagination.total_pages}
              onClick={() => setPage((p) => p + 1)}
            >
              {__('Next')} <ChevronRight className="w-4 h-4 rtl:-scale-x-100" />
            </Button>
          </div>
        </div>
      )}
    </div>
  );
}
