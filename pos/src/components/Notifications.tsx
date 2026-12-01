import { floorFetch } from '@ury/core/floor-request';
import { useEffect, useRef, useState } from 'react';
import { Bell } from 'lucide-react';
import { call, getSessionUser } from '@ury/core';
import { t, tNotification } from '../i18n';
import { useRootStore } from '../store/root-store';
import { getRealtimeSocket } from '../lib/realtime';

interface Notification {
  name: string;
  for_user: string;
  subject: string;
  email_content?: string;
  creation: string;
  read: number;
  document_type?: string;
  document_name?: string;
  source_doctype?: string;
}

// Notification subjects/content are native rich text, never trusted markup.
function readableText(value: string | undefined): string {
  const doc = new DOMParser().parseFromString(value || '', 'text/html');
  doc.querySelectorAll('script,style').forEach(node => node.remove());
  return doc.body.textContent || '';
}

const floorTypes = ['URY Menu', 'URY KOT', 'URY Service Request', 'POS Invoice', 'Payment Entry'];
function isFloorAlert(row: Notification) {
  if (!row.document_type || !floorTypes.includes(row.document_type)) return false;
  return row.document_type !== 'Payment Entry' || row.source_doctype === 'POS Invoice' ||
    row.subject.startsWith('Refund required: late phone payment ');
}

function getRelativeTime(creationDate: string, serverTimeOffset: number | null): string {
  const date = new Date(creationDate.replace(' ', 'T'));
  if (serverTimeOffset === null || !Number.isFinite(date.getTime())) return 'Time unavailable';
  const minutes = Math.max(0, Math.floor((Date.now() + serverTimeOffset - date.getTime()) / 60000));
  if (minutes < 1) return 'just now';
  if (minutes < 60) return `${minutes} min ago`;
  if (minutes < 1440) return `${Math.floor(minutes / 60)} hr ago`;
  const days = Math.floor(minutes / 1440);
  return `${days} day${days > 1 ? 's' : ''} ago`;
}

interface Props {
  title?: string;
  documentType?: string;
  floorOnly?: boolean;
  onOpenCheck?: (kot: string, isCurrentSession: () => boolean) => Promise<boolean>;
  onCount?: (count: number) => void;
  onNewUnread?: (unreadCount: number) => void;
}

export default function Notifications(props: Props) {
  const { user } = useRootStore();
  const name = user?.name;
  // A keyed lifetime prevents even one render of the previous user's rows.
  if (!name || name === 'Guest') return null;
  return <UserNotifications key={`${name}:${props.documentType ?? ''}:${Boolean(props.floorOnly)}`} user={name} {...props} />;
}

function UserNotifications({ user, title = 'Recent Notifications', documentType, floorOnly, onOpenCheck, onNewUnread, onCount }: Props & { user: string }) {
  const [notifications, setNotifications] = useState<Notification[]>([]);
  const [serverTimeOffset, setServerTimeOffset] = useState<number | null>(null);
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [failed, setFailed] = useState(false);
  const [disconnected, setDisconnected] = useState(false);
  const [message, setMessage] = useState('');
  const [busy, setBusy] = useState<string | null>(null);
  const [unreadTotal, setUnreadTotal] = useState(0);
  const [hasMore, setHasMore] = useState(false);
  const nextOffset = useRef(0);
  const loadMore = useRef<() => void>(() => {});
  useEffect(() => onCount?.(unreadTotal), [unreadTotal, onCount]);
  const active = useRef(false);
  const requestId = useRef(0);
  const refreshRef = useRef<() => void>(() => {});
  const seenNotificationNames = useRef(new Set<string>());
  const hasLoadedNotifications = useRef(false);
  const onNewUnreadRef = useRef(onNewUnread);
  const isCurrentSession = () => active.current && getSessionUser() === user;

  useEffect(() => {
    onNewUnreadRef.current = onNewUnread;
  }, [onNewUnread]);

  useEffect(() => {
    active.current = true;
    let controller: AbortController | undefined;
    let socket: Awaited<ReturnType<typeof getRealtimeSocket>> | undefined;

    function clearOldSession() {
      setNotifications([]);
      setUnreadTotal(0);
      setHasMore(false);
      seenNotificationNames.current.clear();
      hasLoadedNotifications.current = false;
      controller?.abort();
      socket?.off('notification', refresh);
      socket?.off('connect', reconnect);
      socket?.off('disconnect', disconnect);
      socket?.off('connect_error', disconnect);
    }

    async function fetchPage(offset: number) {
      if (!isCurrentSession()) { clearOldSession(); return; }
      const id = ++requestId.current;
      controller?.abort();
      controller = new AbortController();
      setRefreshing(true);
      // Reuse the floor-plan site clock and wall-time offset: both Frappe
      // timestamps are site-local, so the browser timezone cancels out.
      // Clock failures must not block the list or replace a trusted sample.
      void call.get<{ message: string }>('ury.ury.api.ury_server_time.get_server_time').then(response => {
        const serverNow = new Date(response.message.replace(' ', 'T')).getTime();
        if (Number.isFinite(serverNow) && isCurrentSession() && id === requestId.current) {
          setServerTimeOffset(serverNow - Date.now());
        }
      }).catch(() => {});
      try {
        // Same native, permission-filtered list as Dashboard; explicit recipient
        // filtering also prevents Administrator's broader permission from leaking rows.
        const params = new URLSearchParams({
          doctype: 'Notification Log', filters: JSON.stringify({ for_user: user, ...(documentType ? { document_type: documentType } : floorOnly ? { document_type: ['in', floorTypes] } : {}) }),
          fields: JSON.stringify(['name', 'for_user', 'subject', 'email_content', 'creation', 'read', 'document_type', 'document_name', 'source_doctype']),
          order_by: 'creation desc, name desc', limit_page_length: floorOnly ? '20' : '10', limit_start: String(offset),
        });
        if (floorOnly && !documentType) {
          params.set('or_filters', JSON.stringify([
            ['document_type', 'in', floorTypes.filter(type => type !== 'Payment Entry')],
            ['source_doctype', '=', 'POS Invoice'],
            ['subject', 'like', 'Refund required: late phone payment %'],
          ]));
        }
        const response = await floorFetch(`/api/method/frappe.client.get_list?${params}`, { signal: controller.signal });
        if (!response.ok) throw new Error('Notifications unavailable');
        const data = await response.json();
        if (!Array.isArray(data.message)) throw new Error('Invalid notification list');
        const rows: Notification[] = data.message;
        let total: number | undefined;
        if (onCount && !offset) {
          const count = await call.get<{ message: number }>('frappe.client.get_count', {
            doctype: 'Notification Log',
            filters: { ...JSON.parse(params.get('filters')!), read: 0 },
            or_filters: JSON.parse(params.get('or_filters') ?? '[]'),
          }).catch(() => undefined);
          if (count) total = Number(count.message);
        }
        if (!isCurrentSession()) { if (active.current) clearOldSession(); return; }
        if (id !== requestId.current) return;
        const nextNotifications = rows.filter((item: Notification) => item.for_user === user && (!floorOnly || isFloorAlert(item)) && (!documentType || item.document_type === documentType));
        const unreadCount = nextNotifications.filter((item: Notification) => !Number(item.read)).length;
        const newUnreadCount = nextNotifications.filter(
          (item: Notification) => !Number(item.read) && !seenNotificationNames.current.has(item.name),
        ).length;
        if (!offset && hasLoadedNotifications.current && newUnreadCount > 0) {
          onNewUnreadRef.current?.(unreadCount);
        }
        nextNotifications.forEach((item: Notification) => seenNotificationNames.current.add(item.name));
        hasLoadedNotifications.current = true;
        nextOffset.current = offset + rows.length;
        setHasMore(Boolean(floorOnly) && rows.length === 20);
        if (total !== undefined && Number.isFinite(total)) setUnreadTotal(total);
        setNotifications(previous => {
          if (!offset) return nextNotifications;
          const existing = new Set(previous.map(row => row.name));
          return [...previous, ...nextNotifications.filter(row => !existing.has(row.name))];
        });
        setFailed(false);
      } catch {
        if (isCurrentSession() && id === requestId.current) setFailed(true);
      } finally {
        if (isCurrentSession() && id === requestId.current) { setLoading(false); setRefreshing(false); }
      }
    }
    const refresh = () => void fetchPage(0);
    loadMore.current = () => void fetchPage(nextOffset.current);
    const reconnect = () => { setDisconnected(false); void refresh(); };
    const disconnect = () => setDisconnected(true);
    refreshRef.current = () => void refresh();
    void refresh();
    // Native Frappe notification events use the existing shared socket.
    // Polling is the same 30s fallback already used by BillRequestStrip.
    const timer = setInterval(() => void refresh(), 30000);
    window.addEventListener('focus', refresh);
    getRealtimeSocket().then(s => {
      if (!isCurrentSession()) return;
      socket = s;
      s.on('notification', refresh);
      s.on('connect', reconnect);
      s.on('disconnect', disconnect);
      s.on('connect_error', disconnect);
    }).catch(() => { if (isCurrentSession()) setDisconnected(true); });
    return () => {
      active.current = false;
      ++requestId.current;
      controller?.abort();
      clearInterval(timer);
      window.removeEventListener('focus', refresh);
      socket?.off('notification', refresh);
      socket?.off('connect', reconnect);
      socket?.off('disconnect', disconnect);
      socket?.off('connect_error', disconnect);
    };
  }, [user, documentType, floorOnly, onCount]);

  async function markRead(notification: Notification) {
    if (!isCurrentSession()) return;
    setBusy(notification.name); setMessage('');
    try {
      await call.post('frappe.desk.doctype.notification_log.notification_log.mark_as_read', { docname: notification.name });
      if (!isCurrentSession()) return;
      // Ignore lists fetched before this successful write; subsequent lists are
      // authoritative, including native read-state changes made in Desk.
      ++requestId.current;
      setRefreshing(false);
      setUnreadTotal(count => Math.max(0, count - 1));
      setNotifications(rows => rows.map(row => row.name === notification.name ? { ...row, read: 1 } : row));
    } catch {
      if (isCurrentSession()) setMessage('Could not mark notification read');
    } finally { if (isCurrentSession()) setBusy(null); }
  }

  async function openCheck(notification: Notification) {
    if (!isCurrentSession() || !onOpenCheck || !notification.document_name) return;
    setBusy(notification.name); setMessage('');
    try {
      const opened = await onOpenCheck(notification.document_name, isCurrentSession);
      if (!isCurrentSession()) return;
      if (opened) { if (!Number(notification.read)) await markRead(notification); }
      else setMessage('Check unavailable. Refresh the floor and try again.');
    } catch {
      if (isCurrentSession()) setMessage('Check unavailable. Refresh the floor and try again.');
    } finally { if (isCurrentSession()) setBusy(null); }
  }

  return (
    <section aria-label={title} className="flex max-h-60 min-w-0 flex-col rounded-lg border border-gray-200 bg-white p-4 2xl:h-full 2xl:max-h-full">
      <div className="flex shrink-0 items-center justify-between gap-2">
        <h2 className="flex items-center gap-2 font-semibold"><Bell className="h-4 w-4 text-blue-600" />{title}</h2>
        <button className="min-h-11 px-2 text-sm text-blue-700 underline" onClick={() => refreshRef.current()}>Refresh</button>
      </div>
      <div role="status" className="text-xs text-gray-600">
        {loading ? 'Loading notifications…' : failed ? notifications.length ? 'Notifications may be out of date; refresh failed.' : 'Notifications unavailable.' : refreshing ? 'Refreshing notifications…' : null}
        {disconnected && <p>Realtime disconnected; checking every 30 seconds.</p>}
        {message && <p>{message}</p>}
      </div>
      <div className="min-h-0 overflow-y-auto">
        {!loading && !failed && notifications.length === 0 && <p className="text-sm text-gray-600">No recent notifications.</p>}
        <ul className="divide-y divide-gray-100">
          {notifications.map(notification => {
            const unread = !Number(notification.read);
            const subject = tNotification(readableText(notification.subject));
            const headline = subject.length > 96 ? `${subject.slice(0, 96).trimEnd()}…` : subject;
            return <li key={notification.name} className="min-w-0 py-3 text-sm">
              <details>
                <summary className="min-h-11 cursor-pointer rounded-sm focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring">
                  <span className={`break-words ${unread ? 'font-semibold text-gray-900' : 'text-gray-700'}`}>{headline}</span>
                  <span className="mt-1 block text-xs text-gray-600">Full notification</span>
                </summary>
                <div className="mt-2 space-y-2 break-words rounded-md bg-gray-50 p-3 text-gray-700">
                  <p>{subject}</p>
                  {notification.email_content && <p>{readableText(notification.email_content)}</p>}
                </div>
              </details>
              <div className="mt-1 flex flex-wrap gap-x-2 text-gray-500">
                <span>{unread ? 'Unread' : 'Read'}</span>
                <time dateTime={notification.creation.replace(' ', 'T')} title={notification.creation}>{getRelativeTime(notification.creation, serverTimeOffset)}</time>
              </div>
              <div className="flex flex-wrap items-center gap-x-3">
                {notification.document_name && onOpenCheck && notification.document_type === 'URY KOT' &&
                  <button className="min-h-11 text-blue-700 underline" disabled={busy !== null} onClick={() => void openCheck(notification)}>Open check</button>}
                {unread && <button className="min-h-11 text-blue-700 underline" disabled={busy !== null} onClick={() => void markRead(notification)}>Mark read</button>}
              </div>
            </li>;
          })}
        </ul>
        {hasMore && <button type="button" disabled={refreshing} onClick={() => loadMore.current()}>{t('bill_merge.load_more')}</button>}
      </div>
    </section>
  );
}
