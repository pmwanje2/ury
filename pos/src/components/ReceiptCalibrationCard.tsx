import { useEffect, useState } from 'react';
import { call } from '@ury/core';
import { Card, CardContent, Button } from '@ury/ui';
import { t } from '../i18n';

const api = 'ury.ury.printing.api.';
const paperSizes = { '80mm': 80, '58mm': 58, A4: 210 };
type Paper = keyof typeof paperSizes;
type Calibration = {
  paper_width: Paper;
  printable_width_mm: number;
  horizontal_offset_mm: number;
  effective_printable_width_mm: number;
  density: 'Compact' | 'Standard';
  show_logo: boolean;
  receipt_header: string;
  receipt_footer_note: string;
  receipt_amounts: 'Net of tax' | 'As priced';
  can_edit: boolean;
  bounds: Record<Paper, { default: number; min: number; max: number }>;
  offset_limit: number;
};

function printSlip(html: string, failed: () => void) {
  const frame = document.createElement('iframe');
  frame.title = t('receipt.print');
  frame.style.cssText = 'position:fixed;left:-9999px;width:1px;height:1px;border:0';
  const timer = window.setTimeout(cleanup, 120000);
  function cleanup() {
    window.clearTimeout(timer);
    frame.remove();
  }
  frame.onload = () => {
    try {
      const win = frame.contentWindow;
      if (!win) throw new Error();
      win.addEventListener('afterprint', cleanup, { once: true });
      win.focus();
      win.print();
    } catch {
      cleanup();
      failed();
    }
  };
  frame.srcdoc = html;
  document.body.appendChild(frame);
}

export default function ReceiptCalibrationCard({ posProfile }: { posProfile: string }) {
  const [config, setConfig] = useState<Calibration>();
  const [busy, setBusy] = useState(false);
  const [status, setStatus] = useState('');
  useEffect(() => {
    let active = true;
    call.get(api + 'get_receipt_calibration', { pos_profile: posProfile })
      .then(({ message }) => {
        if (!message?.bounds?.[message.paper_width]) throw new Error('Missing calibration');
        if (active) setConfig(message);
      })
      .catch(() => { if (active) setStatus(t('receipt.error')); });
    return () => { active = false; };
  }, [posProfile]);

  function updateGeometry(config: Calibration, paper: Paper, width: number, offset: number) {
    const contentWidth = paper === 'A4' ? 190 : paperSizes[paper];
    setConfig({ ...config, paper_width: paper, printable_width_mm: width, horizontal_offset_mm: offset,
      effective_printable_width_mm: Math.min(width, contentWidth - 2 * Math.abs(offset)) });
  }

  async function submit(save: boolean) {
    if (!config) return;
    setBusy(true);
    setStatus('');
    const { paper_width, printable_width_mm, horizontal_offset_mm, density, show_logo,
      receipt_header, receipt_footer_note, receipt_amounts } = config;
    const args = config.can_edit ? { paper_width, printable_width_mm, horizontal_offset_mm, density, show_logo,
      receipt_header, receipt_footer_note, receipt_amounts } : {};
    try {
      const { message } = await call.post(api + (save ? 'save_receipt_calibration' : 'get_alignment_test_slip_html'),
        { pos_profile: posProfile, ...args });
      if (save) {
        setConfig(message);
        setStatus(t('receipt.saved'));
      } else {
        printSlip(message, () => setStatus(t('receipt.error')));
      }
    } catch {
      setStatus(t('receipt.error'));
    } finally {
      setBusy(false);
    }
  }

  const paper = config?.paper_width ?? '80mm';
  const roll = paperSizes[paper];
  const zone = paper === '58mm' ? 5 : paper === '80mm' ? 4 : 10;
  const offset = config?.horizontal_offset_mm ?? 0;
  const width = config?.printable_width_mm ?? 0;
  const effective = config?.effective_printable_width_mm ?? width;
  const bounds = config?.bounds[paper];
  const valid = bounds && Number.isInteger(width * 10) && width >= bounds.min && width <= bounds.max;
  const disabled = busy || !config?.can_edit;
  return <Card><CardContent className="space-y-3 p-4">
    <h3 className="font-semibold">{t('receipt.title')}</h3>
    {config && bounds && <>
      <fieldset disabled={disabled} className="space-y-3">
        <label className="flex items-center justify-between">{t('receipt.paper')}
          <select className="rounded border p-1" value={paper} onChange={e => {
            const next = e.target.value as Paper;
            updateGeometry(config, next, config.bounds[next].default, offset);
          }}>
            {Object.keys(paperSizes).map(p => <option key={p} value={p}>{p === 'A4' ? p : p + ' ' + t('receipt.thermal')}</option>)}
          </select>
        </label>
        <label className="flex items-center justify-between">{t('receipt.width')}
          <input type="number" className="w-20 rounded border p-1" min={bounds.min} max={bounds.max}
            step="0.1" value={Number.isFinite(width) ? width : ''} onChange={e =>
              updateGeometry(config, paper, e.target.valueAsNumber, offset)} />
        </label>
        <div>{t('receipt.offset')} <output dir="ltr">{offset > 0 ? '+' : ''}{offset.toFixed(1)} mm</output></div>
        <div className="flex flex-wrap gap-2" dir="ltr">
          {([-1, 0, 1] as const).map(direction => <Button key={direction} variant="outline"
            disabled={direction !== 0 && direction * offset >= config.offset_limit}
            onClick={() => updateGeometry(config, paper, width, direction === 0 ? 0 :
              Math.max(-config.offset_limit, Math.min(config.offset_limit, offset + direction * 0.5)))}>
            {t(direction === 0 ? 'receipt.center' : direction < 0 ? 'receipt.left' : 'receipt.right')}
          </Button>)}
        </div>
        <label className="flex items-center justify-between">{t('receipt.density')}
          <select className="rounded border p-1" value={config.density}
            onChange={e => setConfig({ ...config, density: e.target.value as Calibration['density'] })}>
            <option value="Compact">{t('receipt.compact')}</option>
            <option value="Standard">{t('receipt.standard')}</option>
          </select>
        </label>
        <label className="flex items-center justify-between">{t('receipt.logo')}
          <span className="flex items-center gap-2">{t(config.show_logo ? 'receipt.on' : 'receipt.off')}
            <input type="checkbox" checked={config.show_logo}
              onChange={e => setConfig({ ...config, show_logo: e.target.checked })} />
          </span>
        </label>
        <label className="block">{t('receipt.header')}
          <input className="block w-full rounded border p-1" maxLength={120} value={config.receipt_header}
            onChange={e => setConfig({ ...config, receipt_header: e.target.value })} />
        </label>
        <label className="block">{t('receipt.footer')}
          <textarea className="block w-full rounded border p-1" rows={2} maxLength={240} value={config.receipt_footer_note}
            onChange={e => setConfig({ ...config, receipt_footer_note: e.target.value })} />
        </label>
        <label className="flex items-center justify-between">{t('receipt.amounts')}
          <select className="rounded border p-1" value={config.receipt_amounts}
            onChange={e => setConfig({ ...config, receipt_amounts: e.target.value as Calibration['receipt_amounts'] })}>
            <option value="As priced">{t('receipt.priced')}</option>
            <option value="Net of tax">{t('receipt.net')}</option>
          </select>
        </label>
      </fieldset>
      <p className="text-sm">{t(paper === 'A4' ? 'receipt.a4Hint' : 'receipt.rollHint', { paper })}</p>
      <div className="text-sm font-medium">{t('receipt.preview')}</div>
      <div className="overflow-x-auto"><div dir="ltr" className="relative mx-auto overflow-hidden border bg-white py-2 text-black"
        style={{ width: roll + 'mm', boxSizing: 'content-box' }}>
        {[ 'left', 'right' ].map(side => <span aria-hidden="true" key={side}
          className="absolute inset-y-0 bg-slate-300" style={{ [side]: 0, width: zone + 'mm' }} />)}
        {valid && <div className="relative mx-auto flex justify-between border border-dashed border-black p-[2mm] font-mono text-xs"
          style={{ width: effective + 'mm', transform: 'translateX(' + offset + 'mm)' }}>
          <span>[L]</span><span>{effective} mm</span><span>[R]</span>
        </div>}
      </div></div>
      {valid && effective / 2 + Math.abs(offset) > roll / 2 - zone &&
        <p role="status" className="text-sm text-amber-700">{t('receipt.warning')}</p>}
      <div className="flex flex-wrap gap-2">
        <Button disabled={busy || !valid} onClick={() => submit(false)}>{t('receipt.print')}</Button>
        <Button variant="outline" disabled={disabled || !valid} onClick={() => submit(true)}>{t('receipt.save')}</Button>
      </div>
    </>}
    <p role="status">{status || (!config && t('receipt.loading'))}</p>
  </CardContent></Card>;
}
