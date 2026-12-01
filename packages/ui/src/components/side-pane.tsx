import { createContext, useContext, useEffect, useRef, useState, type ReactNode } from 'react';
import { GripVertical, PanelLeftClose, PanelLeftOpen } from 'lucide-react';
import { SidebarActiveIndicator } from './sidebar';

export const SIDE_PANE = { collapsed: 56, min: 192, default: 224, max: 360, viewportCap: 0.28, step: 10, largeStep: 100, desktopMin: 1024 } as const;
export const paneMaxWidth = (vw: number) => Math.max(SIDE_PANE.min, Math.min(SIDE_PANE.max, Math.floor(vw * SIDE_PANE.viewportCap)));
export const clampPaneWidth = (w: number, vw: number) => Math.max(SIDE_PANE.min, Math.min(w, paneMaxWidth(vw)));
export const dragWidth = (startW: number, startX: number, x: number, rtl: boolean) => startW + (x - startX) * (rtl ? -1 : 1);

type Layout = {width: number; collapsed: boolean};
export function readSidePaneLayout(key: string): Layout {
  try {
    const saved = JSON.parse(localStorage.getItem(key) || 'null');
    if (Number.isFinite(saved?.width) && typeof saved.collapsed === 'boolean') return saved;
  } catch { /* Storage is optional on shared tills. */ }
  return {width: SIDE_PANE.default, collapsed: false};
}
export function writeSidePaneLayout(key: string, layout: Layout) {
  try { localStorage.setItem(key, JSON.stringify(layout)); } catch { /* Private browsing. */ }
}
export function useSidePaneLayout(key: string) {
  const [layout, setLayout] = useState(() => readSidePaneLayout(key));
  useEffect(() => setLayout(readSidePaneLayout(key)), [key]);
  function save(next: Layout) {
    setLayout(next);
    writeSidePaneLayout(key, next);
  }
  return [layout, save] as const;
}

const PaneContext = createContext({collapsed:false, disabled:false});
type PaneProps = {
  id: string; user?: string | null; title: string; children: ReactNode; footer?: ReactNode; disabled?: boolean;
  labels?: {collapse:string; expand:string; resize:string}; listClassName?: string;
};
export function SidePane(props: PaneProps) {
  const storageKey = `ury:side-pane:v1:${props.id}:${props.user ?? 'device'}`;
  return <Pane key={storageKey} {...props} storageKey={storageKey} />;
}
function Pane({id, storageKey, title, labels = {collapse:'Collapse', expand:'Expand', resize:'Resize'}, children, footer, disabled=false, listClassName='flex flex-col gap-1'}: PaneProps & {storageKey:string}) {
  const [layout, save] = useSidePaneLayout(storageKey);
  const [vw, setViewport] = useState(() => typeof window === 'undefined' ? 0 : window.innerWidth);
  const [preview, setPreview] = useState<number | null>(null);
  const [animate, setAnimate] = useState(false);
  const drag = useRef<{id:number; start:number; width:number; rtl:boolean; next:number; frame:number; restore:()=>void} | null>(null);
  const desktop = vw >= SIDE_PANE.desktopMin;
  const collapsed = desktop && layout.collapsed;
  const width = clampPaneWidth(preview ?? layout.width, vw);
  const max = paneMaxWidth(vw);
  function release() {
    if (drag.current) {
      cancelAnimationFrame(drag.current.frame);
      drag.current.restore();
      drag.current = null;
    }
  }
  useEffect(() => {
    const resize = () => { release(); setPreview(null); setAnimate(false); setViewport(window.innerWidth); };
    window.addEventListener('resize', resize);
    return () => { window.removeEventListener('resize', resize); release(); };
  }, []);
  function toggle() {
    release();
    setPreview(null);
    setAnimate(true);
    save({...layout, collapsed: !collapsed});
  }
  function resize(value:number) {
    setAnimate(false);
    save({...layout, width:clampPaneWidth(value,vw)});
  }
  function rtl(el: HTMLElement) {
    return (el.closest('[dir]')?.getAttribute('dir') || getComputedStyle(el).direction) === 'rtl';
  }
  const ToggleIcon = collapsed ? PanelLeftOpen : PanelLeftClose;
  return <aside id={id} aria-label={title} data-collapsed={collapsed} style={{width:desktop ? collapsed ? SIDE_PANE.collapsed : width : undefined}}
    className={`relative flex h-full min-w-0 shrink-0 flex-col border-e bg-white ${animate ? 'motion-safe:transition-[width] motion-safe:duration-300' : ''}`}
    onTransitionEnd={() => setAnimate(false)}
    onKeyDown={e => {
      if (desktop && (e.ctrlKey || e.metaKey) && e.shiftKey && e.key.toLowerCase() === 'p') { e.preventDefault(); toggle(); }
    }}>
    <div className="flex items-center justify-between p-1">
      <h2 className={collapsed ? 'hidden' : 'px-2 text-xs font-semibold uppercase'}>{title}</h2>
      {desktop && <button type="button" className="grid size-11 place-items-center" aria-label={collapsed ? labels.expand : labels.collapse}
        aria-controls={id+'-list'} aria-expanded={!collapsed} aria-keyshortcuts="Control+Shift+P Meta+Shift+P" onClick={toggle}>
        <ToggleIcon className="size-4 rtl:-scale-x-100" />
      </button>}
    </div>
    <PaneContext.Provider value={{collapsed,disabled}}>
      <nav id={id+'-list'} className={'min-h-0 overflow-y-auto p-1 '+listClassName}>{children}</nav>
      {footer && <footer className="mt-auto p-1">{footer}</footer>}
    </PaneContext.Provider>
    {desktop && !collapsed && <div role="separator" aria-label={labels.resize} aria-controls={id} aria-orientation="vertical"
      aria-valuemin={SIDE_PANE.min} aria-valuemax={max} aria-valuenow={width} tabIndex={0}
      className="group absolute inset-y-0 end-0 z-10 grid w-6 translate-x-1/2 touch-none cursor-col-resize place-items-center rtl:-translate-x-1/2"
      onDoubleClick={() => resize(width === SIDE_PANE.default ? max : width === max ? SIDE_PANE.min : SIDE_PANE.default)}
      onKeyDown={e => {
        const step = e.shiftKey ? SIDE_PANE.largeStep : SIDE_PANE.step;
        const horizontal = rtl(e.currentTarget) ? -step : step;
        const values: Record<string,number> = {Home:SIDE_PANE.min, End:max, Enter:SIDE_PANE.default, ArrowRight:width+horizontal, ArrowLeft:width-horizontal, ArrowUp:width+step, ArrowDown:width-step};
        if (Object.prototype.hasOwnProperty.call(values,e.key)) { e.preventDefault(); resize(values[e.key]); }
      }}
      onPointerDown={e => {
        if (drag.current || e.button !== 0) return;
        const body = document.body.style;
        const {cursor,userSelect} = body;
        drag.current = {id:e.pointerId,start:e.clientX,width,rtl:rtl(e.currentTarget),next:width,frame:0,restore:()=>{body.cursor=cursor;body.userSelect=userSelect;}};
        e.currentTarget.setPointerCapture?.(e.pointerId);
        body.cursor='col-resize'; body.userSelect='none';
        setAnimate(false); setPreview(width);
      }}
      onPointerMove={e => {
        const d = drag.current;
        if (!d || d.id !== e.pointerId) return;
        d.next = dragWidth(d.width,d.start,e.clientX,d.rtl);
        if (!d.frame) d.frame = requestAnimationFrame(() => {
          d.frame = 0;
          setPreview(d.next);
        });
      }}
      onPointerUp={e => {
        const d = drag.current;
        if (d?.id !== e.pointerId) return;
        resize(dragWidth(d.width,d.start,e.clientX,d.rtl)); release(); setPreview(null);
      }}
      onPointerCancel={() => {release();setPreview(null);}}
      onLostPointerCapture={() => {release();setPreview(null);}}>
      <span className={`absolute inset-y-0 w-0.5 bg-blue-600 ${preview === null ? 'opacity-0 group-hover:opacity-100 group-focus:opacity-100' : ''}`} />
      <GripVertical className={`relative size-4 rounded bg-white text-blue-600 ${preview === null ? 'opacity-0 group-hover:opacity-100 group-focus:opacity-100' : ''}`} />
    </div>}
  </aside>;
}

export function SidePaneItem({icon,label,count,active,onClick}: {icon:ReactNode;label:string;count?:number;active?:boolean;onClick?:()=>void}) {
  const {collapsed,disabled} = useContext(PaneContext);
  return <button type="button" disabled={disabled} aria-label={count === undefined ? label : label+' '+count} onClick={onClick} title={collapsed ? label : undefined} aria-current={active || undefined}
    className={`relative flex min-h-11 min-w-0 items-center rounded-md text-sm disabled:opacity-50 ${collapsed ? 'mx-auto size-11 justify-center' : 'gap-2 px-3 py-2'} ${active ? 'bg-blue-50 text-blue-900 font-semibold' : 'hover:bg-gray-50'}`}>
    {active && <SidebarActiveIndicator />}
    <span aria-hidden="true" className="shrink-0">{icon}</span>
    <span title={collapsed ? undefined : label} className={collapsed ? 'sr-only' : 'min-w-0 whitespace-normal break-words leading-snug text-start'}>{label}</span>
    {count !== undefined && <span className={`shrink-0 rounded-full bg-gray-100 px-1.5 text-xs tabular-nums ${collapsed ? 'absolute end-0 top-0' : 'ms-auto'}`}>{count}</span>}
  </button>;
}
