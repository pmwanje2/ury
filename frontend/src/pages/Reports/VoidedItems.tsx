import {useEffect, useState} from 'react';
import {call, formatCurrency} from '@ury/core';
import {DataTable, KpiStrip, type DataTableColumn} from '@ury/ui';
import {DeskLink} from '../../components/DeskLink';
import type {DateRangeValue} from '../../components/reports/DateRangeFilter';
import {toApiDate} from '../../lib/reportDate';
import {__} from '../../i18n';

interface Line {
  name?: string; authorisation_log?: string; approval_mode?: string; after_served?: boolean; qty_voided?: number;
  invoice: string; item_name: string; item_code: string; event_time: string; void_type: string;
  is_waste: boolean; reconstructed: boolean; qty_before: number | null; qty_after: number | null;
  voided_amount: number | null; reason_text: string; reason_code: string; reason_note: string;
  requested_by: string; approved_by: string; kot: string; waste_stock_entry: string; currency: string;
}
interface Result {
  rows: Line[];
  options?: { requester: string[]; approver: string[] };
  summary: {total_count: number; total_void_value: number} & Record<'by_reason'|'by_employee'|'by_approver', {name:string; count:number; value:number}[]>;
  pagination: {total_pages:number};
}
const types: Record<string, [string,string]> = {
  'Item Void': ['VOID','bg-red-100 text-red-800'], 'Error Correct': ['ERROR CORRECT','bg-slate-100 text-slate-700'],
  'Cancelled Check': ['CANCELLED','border border-red-500 text-red-700'], 'Post-Close Reversal': ['RETURN','bg-rose-100 text-rose-800'],
};
function pill(label: string, style: string) {
  return <span className={'inline-block rounded-full px-2 py-0.5 text-xs ' + style}>{label}</span>;
}
const columns: DataTableColumn<Line>[] = [
  {key:'event_time',header:__('Time')}, {key:'invoice',header:__('Check'),render:r=><><a className="underline" href={'/pos/orders/settled?' + new URLSearchParams({
    status:r.void_type === 'Cancelled Check' ? 'cancelled' : 'with_voids', check:r.invoice,
  })}>{r.invoice}</a> <DeskLink doctype="POS Invoice" name={r.invoice} iconOnly/></>},
  {key:'item_name',header:__('Item'),render:r=><span className="line-through text-muted-foreground">{r.item_name || r.item_code}</span>},
  {key:'void_type',header:__('Type'),render:r=><div className="flex flex-wrap gap-1">{pill(...types[r.void_type])}
    {!!r.after_served && pill(__('Served'),'border border-slate-400')}{!!r.is_waste && pill('WASTE','bg-amber-100 text-amber-800')}{!!r.reconstructed && pill('RECONSTRUCTED','border border-dashed border-slate-500')}</div>},
  {key:'qty_before',header:__('Quantity'),render:r=><div>
    {r.qty_before != null && r.qty_after != null && <span>{r.qty_before} → {r.qty_after} </span>}
    {r.qty_voided != null && <span>−{Math.abs(r.qty_voided)}</span>}
  </div>},
  {key:'voided_amount',header:__('Value'),render:r=>r.voided_amount == null ? '—' : formatCurrency(r.voided_amount,r.currency)},
  {key:'reason_code',header:__('Reason'),render:r=>[r.reason_code,r.reason_text,r.reason_note].filter(Boolean).join(' · ') || '—'},
  {key:'requested_by',header:__('Requested by · Approved by'),render:r=><>
    {r.requested_by || '—'} · {r.approved_by || '—'} {r.approval_mode === 'Manager PIN' && pill('PIN','border')}
    {r.approval_mode === 'Own Privilege' && pill(__('Own privilege'),'border')}</>},
  {key:'name',header:__('Audit trail'),render:r=><div>
    {r.name && <div>{r.name} <DeskLink doctype="POS Void Event" name={r.name} iconOnly/></div>}
    {r.authorisation_log && <div>{r.authorisation_log} <DeskLink doctype="POS Authorisation Log" name={r.authorisation_log} iconOnly/></div>}
  </div>},
  {key:'kot',header:__('Kitchen / Stock'),render:r=><>{r.kot && <DeskLink doctype="URY KOT" name={r.kot} label={r.kot}/>} {r.waste_stock_entry && <DeskLink doctype="Stock Entry" name={r.waste_stock_entry} label={r.waste_stock_entry}/>}</>},
];

export function VoidedItems({branch,range}: {branch?:string; range:DateRangeValue}) {
  const [filters,setFilters] = useState({search:'',pos_profile:'',void_type:'',reason:'',requester:'',approver:''});
  const [applied,setApplied] = useState(filters);
  useEffect(()=>{
    if (filters === applied) return;
    const timer = window.setTimeout(()=>{setPage(1); setApplied(filters);},300);
    return ()=>window.clearTimeout(timer);
  },[filters,applied]);
  const [page,setPage] = useState(1);
  const [data,setData] = useState<Result>();
  const [error,setError] = useState('');
  useEffect(()=>setPage(1),[range,branch]);
  useEffect(()=>{
    let active = true;
    setError(''); setData(undefined);
    call<{message:Result}>('ury.ury.report_api.sales.get_cancelled_invoices',{
      branch, start_date:toApiDate(range.from),end_date:toApiDate(range.to),page,tab:'voided_items',...applied,
    }).then(res=>{if(active) setData(res.message ?? res as unknown as Result);})
      .catch(err=>{if(active) setError(String(err));});
    return ()=>{active=false;};
  },[applied,branch,range,page]);
  const summary=data?.summary;
  return <section className="space-y-4">
    <div className="flex flex-wrap gap-3">{Object.entries(filters).map(([field,value])=>{
      const update=(v:string)=>{setFilters(old=>({...old,[field]:v}));};
      const labels:Record<string,string>={search:'Search',pos_profile:'POS profile',void_type:'Void type',reason:'Reason code',requester:'Requester',approver:'Approver'};
      const choices = field === 'void_type' ? Object.keys(types)
        : field === 'requester' || field === 'approver' ? data?.options?.[field] ?? [] : undefined;
      return <label key={field} className="grid gap-1 text-sm">{__(labels[field])}{choices ?
        <select value={value} onChange={e=>update(e.target.value)}><option value="">{__('All')}</option>{choices.map(t=><option key={t}>{t}</option>)}</select>
        : <input className="rounded border px-2 py-1" value={value} onChange={e=>update(e.target.value)}/>}</label>;
    })}</div>
    {error && <p role="alert">{error}</p>}
    {summary && <><KpiStrip items={[{label:__('Void value'),value:formatCurrency(summary.total_void_value || 0)}, {label:__('Line events'),value:summary.total_count || 0}]}/>
      <div className="grid gap-3 md:grid-cols-3">{(['by_reason','by_employee','by_approver'] as const).map(key=><section key={key} className="rounded border p-3">
        <h3>{__({by_reason:'By reason',by_employee:'By employee',by_approver:'By approver'}[key])}</h3>
        <ul>{summary[key]?.map(r=><li key={r.name}>{r.name} · {r.count} · {formatCurrency(r.value)}</li>)}</ul></section>)}</div></>}
    <DataTable columns={columns} rows={data?.rows ?? []} isLoading={!data && !error}/>
    {data && data.pagination.total_pages>1 && <div className="flex gap-3"><button disabled={page<=1} onClick={()=>setPage(page-1)}>{__('Prev')}</button>
      {page} / {data.pagination.total_pages}<button disabled={page>=data.pagination.total_pages} onClick={()=>setPage(page+1)}>{__('Next')}</button></div>}
  </section>;
}
