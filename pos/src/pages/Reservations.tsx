import { WaitList } from '../components/WaitList';
import { useEffect, useState, useCallback, useMemo, useRef } from 'react';
import {
  BookLock,
  CalendarClock,
  CheckCircle,
  ChevronLeft,
  ChevronRight,
  List,
  MoreVertical,
  Pencil,
  Phone,
  Undo2,
  User,
  Users,
  UserX,
  XCircle,
} from 'lucide-react';
import {
  Badge,
  Button,
  Card,
  CardContent,
  SearchableSelect,
  Select,
  showToast,
} from '@ury/ui';
import { useNavigate } from 'react-router-dom';
import { usePOSStore } from '../store/pos-store';
import { askBeforeDiscard } from '../offline/unsent-order';
import { t } from '../i18n';
import {
  extractErrorMessage,
  getActiveReservations,
  getBranchReservationSettings,
  getRooms,
  getTables,
  updateTableReservation,
  updateTableReservationStatus,
  Room,
  Table,
  TableReservation,
} from '../lib/table-api';
import TableReservationEditDialog, {
  EditReservationFormData,
} from '../components/TableReservationEditDialog';
import TableReservationCancelDialog from '../components/TableReservationCancelDialog';
import TableReservationCompleteDialog from '../components/TableReservationCompleteDialog';
import TableReservationTimeline from '../components/TableReservationTimeline';
import { DatePicker } from '../components/DatePicker';
import { DINE_IN } from '../data/order-types';
import { isAuthRequiredError, overrideActionErrorMessage } from '../lib/override-api';
import { isReasonRequiredError } from '../lib/privileged-actions-api';
import ManagerApproval, { type ManagerApprovalResult } from '../components/ManagerApproval';

// The statuses update_table_reservation accepts an edit in.
const EDITABLE_STATUSES = ['Requested', 'Confirmed', 'Active'];

function formatDateToYYYYMMDD(d: Date): string {
  const year = d.getFullYear();
  const month = String(d.getMonth() + 1).padStart(2, '0');
  const day = String(d.getDate()).padStart(2, '0');
  return `${year}-${month}-${day}`;
}

function isSameCalendarDay(d1: Date, d2: Date): boolean {
  return (
    d1.getFullYear() === d2.getFullYear() &&
    d1.getMonth() === d2.getMonth() &&
    d1.getDate() === d2.getDate()
  );
}

function formatDisplayDate(d: Date): string {
  const today = new Date();
  today.setHours(0, 0, 0, 0);
  const tomorrow = new Date(today);
  tomorrow.setDate(tomorrow.getDate() + 1);
  const yesterday = new Date(today);
  yesterday.setDate(yesterday.getDate() - 1);

  if (isSameCalendarDay(d, today)) {
    return t('reservations.date_today', {
      date: d.toLocaleDateString(undefined, { month: 'short', day: 'numeric' }),
    });
  }
  if (isSameCalendarDay(d, tomorrow)) {
    return t('reservations.date_tomorrow', {
      date: d.toLocaleDateString(undefined, { month: 'short', day: 'numeric' }),
    });
  }
  if (isSameCalendarDay(d, yesterday)) {
    return t('reservations.date_yesterday', {
      date: d.toLocaleDateString(undefined, { month: 'short', day: 'numeric' }),
    });
  }
  return d.toLocaleDateString(undefined, {
    weekday: 'short',
    month: 'short',
    day: 'numeric',
  });
}

export default function Reservations() {
  const navigate = useNavigate();
  const { posProfile, searchQuery, setSelectedTable, setSelectedOrderType } = usePOSStore();
  const branch = posProfile?.branch ?? '';
  const [showWaitList, setShowWaitList] = useState(false);

  // The branch's Minimum Reservation Notice, for the edit dialog's own check.
  const [minNoticeMinutes, setMinNoticeMinutes] = useState<number | null>(null);

  useEffect(() => {
    if (!branch) return;
    getBranchReservationSettings(branch).then((settings) => {
      if (!settings || Number(settings.enable_reservation) !== 1) {
        navigate('/tables', { replace: true });
        return;
      }
      setMinNoticeMinutes(settings.min_reservation_notice ?? null);
    }).catch(() => {
      // ignore
    });
  }, [branch, navigate]);

  const [selectedDate, setSelectedDate] = useState<Date>(() => {
    const d = new Date();
    d.setHours(0, 0, 0, 0);
    return d;
  });
  const [viewMode, setViewMode] = useState<'list' | 'timeline'>('list');

  const [reservations, setReservations] = useState<TableReservation[]>([]);
  const [rooms, setRooms] = useState<Room[]>([]);
  const [availableTables, setAvailableTables] = useState<Table[]>([]);
  const [selectedRoom, setSelectedRoom] = useState<string>('all');
  const [selectedTableFilter, setSelectedTableFilter] = useState<string>('all');
  const [loading, setLoading] = useState<boolean>(true);

  // Active action menu popover state
  const [menuOpenId, setMenuOpenId] = useState<string | null>(null);

  // Dialog states
  const [editReservation, setEditReservation] = useState<TableReservation | null>(null);
  const [isEditDialogOpen, setIsEditDialogOpen] = useState<boolean>(false);
  const [cancelReservation, setCancelReservation] = useState<TableReservation | null>(null);
  const [isCancelDialogOpen, setIsCancelDialogOpen] = useState<boolean>(false);
  const [seatReservation, setSeatReservation] = useState<TableReservation | null>(null);
  const [isSeatDialogOpen, setIsSeatDialogOpen] = useState<boolean>(false);
  const [seatLoading, setSeatLoading] = useState<boolean>(false);
  const [cancelLoading, setCancelLoading] = useState<boolean>(false);
  const [pendingResApproval, setPendingResApproval] = useState<{
    reservation: TableReservation;
    status: 'Cancelled' | 'No Show';
    reason?: string;
  } | null>(null);

  // Status filter state (Confirmed by default)
  const [selectedStatus, setSelectedStatus] = useState<string>('Confirmed');

  const handlePrevDay = () => {
    setSelectedDate((prev) => {
      const next = new Date(prev);
      next.setDate(next.getDate() - 1);
      return next;
    });
  };

  const handleNextDay = () => {
    setSelectedDate((prev) => {
      const next = new Date(prev);
      next.setDate(next.getDate() + 1);
      return next;
    });
  };


  const fetchReservationsData = useCallback(async (targetDate?: Date) => {
    if (!branch) return;
    try {
      const d = targetDate || selectedDate;
      const dateStr = formatDateToYYYYMMDD(d);
      const data = await getActiveReservations(branch, dateStr);
      setReservations(data || []);
    } catch (err) {
      console.error('Failed to fetch reservations:', err);
    }
  }, [branch, selectedDate]);

  const loadInitialData = useCallback(async () => {
    setLoading(true);
    try {
      const roomList = await getRooms(branch);
      setRooms(roomList || []);

      let allTables: Table[] = [];
      for (const r of roomList) {
        const roomTables = await getTables(r.name);
        const mappedTables = (roomTables || []).map((tbl) => ({
          ...tbl,
          restaurant_room: tbl.restaurant_room || r.name,
        }));
        allTables = [...allTables, ...mappedTables];
      }
      setAvailableTables(allTables);

      await fetchReservationsData(selectedDate);
    } catch (err) {
      console.error('Failed to initialize reservations page:', err);
    } finally {
      setLoading(false);
    }
  }, [branch, fetchReservationsData, selectedDate]);

  const RESERVATION_POLL_INTERVAL_MS = 30000;

  // Initial load
  const isInitialLoadedRef = useRef(false);
  useEffect(() => {
    if (isInitialLoadedRef.current) return;
    isInitialLoadedRef.current = true;
    loadInitialData();
  }, [loadInitialData]);

  // Fetch when selectedDate changes (after initial mount)
  useEffect(() => {
    if (!isInitialLoadedRef.current || !branch) return;
    fetchReservationsData(selectedDate);
  }, [branch, selectedDate, fetchReservationsData]);

  // Periodic polling
  useEffect(() => {
    if (!branch) return;

    const intervalId = setInterval(() => {
      fetchReservationsData(selectedDate);
    }, RESERVATION_POLL_INTERVAL_MS);

    return () => {
      clearInterval(intervalId);
    };
  }, [fetchReservationsData, branch, selectedDate]);

  const handleOpenEdit = (res: TableReservation) => {
    setEditReservation(res);
    setIsEditDialogOpen(true);
    setMenuOpenId(null);
  };

  const handleOpenCancel = (res: TableReservation) => {
    setCancelReservation(res);
    setIsCancelDialogOpen(true);
    setMenuOpenId(null);
  };

  const handleOpenSeat = (res: TableReservation) => {
    setSeatReservation(res);
    setIsSeatDialogOpen(true);
    setMenuOpenId(null);
  };

  const handleConfirmEdit = async (data: EditReservationFormData) => {
    try {
      await updateTableReservation({
        reservation_name: data.reservation_name,
        table: data.table,
        customer: data.customer,
        customer_name: data.customer_name,
        customer_phone: data.customer_phone,
        no_of_pax: data.no_of_pax,
        reserved_at: data.reservedAt,
        notes: data.notes,
      });
      await fetchReservationsData(selectedDate);
    } catch (err) {
      console.error('Failed to update reservation:', err);
      throw err;
    }
  };

  const handleConfirmCancel = async (reason: string, approval?: ManagerApprovalResult, targetRes?: TableReservation) => {
    const target = targetRes ?? cancelReservation;
    if (!target) return;
    setCancelLoading(true);
    try {
      await updateTableReservationStatus(
        target.name,
        'Cancelled',
        undefined,
        reason || approval?.reason,
        {
          approvalToken: approval?.token,
          reasonNote: approval?.note,
          posProfile: posProfile?.name,
        },
      );
      await fetchReservationsData(selectedDate);
      setIsCancelDialogOpen(false);
      setCancelReservation(null);
    } catch (err) {
      if (!approval?.token && (isAuthRequiredError(err) || isReasonRequiredError(err))) {
        setPendingResApproval({ reservation: target, status: 'Cancelled', reason });
        return;
      }
      console.error('Failed to cancel reservation:', err);
      showToast.error(overrideActionErrorMessage(err) || extractErrorMessage(err, t('reservations.update_failed')));
    } finally {
      setCancelLoading(false);
    }
  };

  // Mark as No Show; supports Manager PIN + reason escalation in place when configured.
  const handleMarkNoShow = async (res: TableReservation, approval?: ManagerApprovalResult) => {
    setMenuOpenId(null);
    try {
      await updateTableReservationStatus(
        res.name,
        'No Show',
        undefined,
        approval?.reason,
        {
          approvalToken: approval?.token,
          reasonNote: approval?.note,
          posProfile: posProfile?.name,
        },
      );
      await fetchReservationsData(selectedDate);
    } catch (err) {
      if (!approval?.token && (isAuthRequiredError(err) || isReasonRequiredError(err))) {
        setPendingResApproval({ reservation: res, status: 'No Show' });
        return;
      }
      console.error('Failed to mark the reservation No Show:', err);
      showToast.error(overrideActionErrorMessage(err) || extractErrorMessage(err, t('reservations.update_failed')));
    }
  };

  // Seating the party opens its table order; the bill closing completes the reservation.
  const handleConfirmSeat = async () => {
    if (!seatReservation) return;
    const ask = askBeforeDiscard();
    if (ask && !(await ask)) return;
    setSeatLoading(true);
    try {
      await updateTableReservationStatus(seatReservation.name, 'Seated');
      const table = seatReservation.reserved_table;
      const room = availableTables.find((tbl) => tbl.name === table)?.restaurant_room ?? null;
      setIsSeatDialogOpen(false);
      setSeatReservation(null);
      setSelectedOrderType(DINE_IN);
      setSelectedTable(table, room);
      navigate('/register');
    } catch (err) {
      console.error('Failed to seat the reservation:', err);
      showToast.error(extractErrorMessage(err, t('reservations.update_failed')));
    } finally {
      setSeatLoading(false);
    }
  };

  // Unseat returns a party seated by mistake to the book; refused once it has ordered.
  const handleUnseat = async (res: TableReservation) => {
    try {
      await updateTableReservationStatus(res.name, 'Confirmed');
      await fetchReservationsData(selectedDate);
    } catch (err) {
      console.error('Failed to unseat the reservation:', err);
      showToast.error(extractErrorMessage(err, t('reservations.update_failed')));
    }
  };

  const handleRoomChange = (val: string) => {
    setSelectedRoom(val);
    if (val !== 'all' && selectedTableFilter !== 'all') {
      const tbl = availableTables.find((t) => t.name === selectedTableFilter);
      if (tbl && tbl.restaurant_room !== val) {
        setSelectedTableFilter('all');
      }
    }
  };

  // Tables list for the Table filter dropdown (filtered by selected Room if set)
  const filteredTablesForFilter = useMemo(() => {
    if (selectedRoom === 'all') return availableTables;
    return availableTables.filter((t) => t.restaurant_room === selectedRoom);
  }, [availableTables, selectedRoom]);

  // Timeline rows follow the Table filter as well as the Room filter.
  const timelineTables = useMemo(() => {
    if (selectedTableFilter === 'all') return filteredTablesForFilter;
    return filteredTablesForFilter.filter((t) => t.name === selectedTableFilter);
  }, [filteredTablesForFilter, selectedTableFilter]);

  // Filter reservations based on Room filter, Table filter, and global Search query
  const filteredReservations = useMemo(() => {
    return reservations.filter((res) => {
      const resTable = res.reserved_table || (res as any).table || '';

      // 1. Room filter
      if (selectedRoom !== 'all') {
        const matchedTable = availableTables.find((t) => t.name === resTable);
        if (!matchedTable || matchedTable.restaurant_room !== selectedRoom) {
          return false;
        }
      }

      // 2. Table filter
      if (selectedTableFilter !== 'all') {
        if (resTable !== selectedTableFilter) {
          return false;
        }
      }

      // 3. Status filter ('All' shows all statuses; otherwise match selected status)
      if (selectedStatus && selectedStatus !== 'All') {
        if (res.status !== selectedStatus) {
          return false;
        }
      }

      // 4. Search Query from global POS header
      if (searchQuery.trim()) {
        const q = searchQuery.trim().toLowerCase();
        const tableName = resTable.toLowerCase();
        const custName = (res.customer_name || res.customer || '').toLowerCase();
        const custPhone = (res.customer_phone || '').toLowerCase();
        const matchesSearch =
          tableName.includes(q) || custName.includes(q) || custPhone.includes(q);
        if (!matchesSearch) return false;
      }

      return true;
    });
  }, [reservations, availableTables, selectedRoom, selectedTableFilter, selectedStatus, searchQuery]);

  const getStatusBadge = (status: string) => {
    switch (status) {
      case 'Confirmed':
        return <Badge variant="success">{t('reservations.status_confirmed')}</Badge>;
      case 'Active':
        return <Badge variant="warning">{t('reservations.status_active')}</Badge>;
      case 'Requested':
        return <Badge variant="outline">{t('reservations.status_requested')}</Badge>;
      case 'Seated':
        return <Badge variant="info">{t('reservations.status_seated')}</Badge>;
      case 'Completed':
        return <Badge variant="completed">{t('reservations.status_completed')}</Badge>;
      case 'Cancelled':
        return <Badge variant="cancelled">{t('reservations.status_cancelled')}</Badge>;
      case 'No Show':
        return <Badge variant="noshow">{t('reservations.status_no_show')}</Badge>;
      default:
        return <Badge variant="outline">{status}</Badge>;
    }
  };

  const formatDateTime = (raw?: string) => {
    if (!raw) return '-';
    try {
      const d = new Date(raw.replace(' ', 'T'));
      if (isNaN(d.getTime())) return raw;
      return d.toLocaleString([], {
        weekday: 'short',
        month: 'short',
        day: 'numeric',
        hour: '2-digit',
        minute: '2-digit',
      });
    } catch {
      return raw;
    }
  };

  if (showWaitList && branch) {
    return (
      <div className="h-full overflow-y-auto bg-background text-foreground">
        <div className="mx-auto max-w-4xl space-y-4 p-4">
          <div role="group" aria-label={t('reservations.page_title')} className="flex flex-wrap gap-2">
            <Button type="button" variant="outline" className="min-h-11"
              onClick={() => setShowWaitList(false)}>{t('reservations.page_title')}</Button>
            <Button type="button" aria-pressed className="min-h-11">{t('floor.waitlist')}</Button>
          </div>
          <WaitList key={branch} branch={branch} rooms={rooms} />
        </div>
      </div>
    );
  }

  return (
    <div className="flex flex-col h-full bg-gray-50 overflow-hidden">
      {/* Header */}
      <div className="bg-white border-b border-gray-200 px-6 py-3.5 flex flex-wrap items-center justify-between gap-4 shrink-0">
        <div className="flex flex-wrap items-center gap-3">
          <div className="p-2.5 bg-blue-50 text-blue-600 rounded-xl">
            <BookLock className="w-6 h-6" />
          </div>
          <div>
            <h1 className="text-xl font-bold text-gray-900 flex items-center gap-2">
              {t('reservations.page_title')}
              <span className="text-xs font-semibold px-2.5 py-0.5 rounded-full bg-blue-100 text-blue-700">
                {filteredReservations.length}
              </span>
            </h1>
          </div>
        </div>

        {branch && <Button type="button" variant="outline" className="min-h-11"
          onClick={() => setShowWaitList(true)}>{t('floor.waitlist')}</Button>}

        {/* Right side: Room Filter -> Table Filter -> Date Selector -> View Mode Switcher */}
        <div className="flex items-center gap-3">
          <div className="w-40">
            <SearchableSelect
              id="room-filter"
              value={selectedRoom}
              options={[
                { value: 'all', label: t('reservations.all_rooms') },
                ...rooms.map((r) => ({ value: r.name, label: r.name })),
              ]}
              placeholder={t('reservations.all_rooms')}
              onChange={(_, val) => handleRoomChange(val)}
              strict
            />
          </div>

          <div className="w-40">
            <SearchableSelect
              id="table-filter"
              value={selectedTableFilter}
              options={[
                { value: 'all', label: t('reservations.all_tables') },
                ...filteredTablesForFilter.map((t) => ({ value: t.name, label: t.name })),
              ]}
              placeholder={t('reservations.all_tables')}
              onChange={(_, val) => setSelectedTableFilter(val)}
              strict
            />
          </div>

          {/* Calendar Date / Day Selection Control */}
          <div className="flex items-center gap-0.5 bg-white border border-gray-200 rounded-lg p-0.5 shadow-2xs">
            <button
              type="button"
              onClick={handlePrevDay}
              className="p-1.5 rounded-md text-gray-600 hover:bg-gray-100 hover:text-gray-900 transition-colors"
              title={t('reservations.previous_day')}
              aria-label={t('reservations.previous_day')}
            >
              <ChevronLeft className="w-4 h-4" />
            </button>

            <DatePicker
              id="reservation-date-selector"
              value={formatDateToYYYYMMDD(selectedDate)}
              formatDisplay={() => formatDisplayDate(selectedDate)}
              buttonClassName="border-0 shadow-none px-2.5 py-1 text-xs font-bold text-gray-800 hover:bg-gray-50 focus:outline-none"
              onChange={(_id, val) => {
                if (!val) return;
                const parts = val.split('-');
                if (parts.length === 3) {
                  setSelectedDate(
                    new Date(parseInt(parts[0], 10), parseInt(parts[1], 10) - 1, parseInt(parts[2], 10))
                  );
                }
              }}
              className="w-auto"
              align="right"
            />

            <button
              type="button"
              onClick={handleNextDay}
              className="p-1.5 rounded-md text-gray-600 hover:bg-gray-100 hover:text-gray-900 transition-colors"
              title={t('reservations.next_day')}
              aria-label={t('reservations.next_day')}
            >
              <ChevronRight className="w-4 h-4" />
            </button>
          </div>

          {/* Status Filter Control */}
          <Select
            value={selectedStatus}
            onValueChange={setSelectedStatus}
            className="w-[10.5rem]"
            aria-label={t('reservations.filter_by_status')}
            title={`${t('reservations.filter_by_status')}: ${selectedStatus}`}
          >
            {[
              { value: 'All', label: t('reservations.filter_all') },
              { value: 'Confirmed', label: t('reservations.status_confirmed') },
              { value: 'Seated', label: t('reservations.status_seated') },
              { value: 'Completed', label: t('reservations.status_completed') },
              { value: 'Cancelled', label: t('reservations.status_cancelled') },
              { value: 'No Show', label: t('reservations.status_no_show') },
            ].map((opt) => (
              <option key={opt.value} value={opt.value}>
                {opt.label}
              </option>
            ))}
          </Select>

          {/* View Mode Toggle: List / Timeline (Icons Only) */}
          <div className="flex items-center bg-gray-100 p-1 rounded-lg border border-gray-200">
            <button
              type="button"
              onClick={() => setViewMode('list')}
              title={t('reservations.list_view')}
              aria-label={t('reservations.list_view')}
              className={`p-1.5 rounded-md transition-all ${
                viewMode === 'list'
                  ? 'bg-white text-gray-900 shadow-xs'
                  : 'text-gray-500 hover:text-gray-900'
              }`}
            >
              <List className="w-4 h-4" />
            </button>
            <button
              type="button"
              onClick={() => setViewMode('timeline')}
              title={t('reservations.timeline_view')}
              aria-label={t('reservations.timeline_view')}
              className={`p-1.5 rounded-md transition-all ${
                viewMode === 'timeline'
                  ? 'bg-white text-gray-900 shadow-xs'
                  : 'text-gray-500 hover:text-gray-900'
              }`}
            >
              <CalendarClock className="w-4 h-4" />
            </button>
          </div>
        </div>
      </div>

      {/* Main Content Area */}
      <div
        className={`flex-1 min-h-0 ${
          viewMode === 'timeline' ? 'p-6 flex flex-col overflow-hidden' : 'overflow-y-auto p-6'
        }`}
        onClick={() => setMenuOpenId(null)}
      >
        {viewMode === 'timeline' ? (
          <TableReservationTimeline
            tables={timelineTables}
            reservations={filteredReservations}
            selectedDate={selectedDate}
            onSelectReservation={(res) => {
              if (EDITABLE_STATUSES.includes(res.status)) handleOpenEdit(res);
            }}
            loading={loading}
          />
        ) : loading ? (
          <div className="flex items-center justify-center h-64 text-gray-500 text-sm">
            {t('reservations.loading_list')}
          </div>
        ) : filteredReservations.length === 0 ? (
          <div className="flex flex-col items-center justify-center h-64 text-center">
            <div className="p-4 bg-gray-100 rounded-full text-gray-400 mb-3">
              <BookLock className="w-8 h-8" />
            </div>
            <h3 className="text-base font-semibold text-gray-800">{t('reservations.empty_title')}</h3>
            <p className="text-xs text-gray-500 mt-1 max-w-sm">
              {t('reservations.empty_hint', { date: formatDisplayDate(selectedDate) })}
            </p>
          </div>
        ) : (
          <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 xl:grid-cols-4 gap-4">
            {filteredReservations.map((res) => {
              const isMenuOpen = menuOpenId === res.name;
              return (
                <Card
                  key={res.name}
                  className="relative bg-white border border-gray-200 hover:border-gray-300 hover:shadow-sm transition-all"
                >
                  <CardContent className="p-5 flex flex-col justify-between h-full space-y-4">
                    {/* Top Row: Table Name, Status, 3-Dot Action Menu */}
                    <div className="flex items-start justify-between gap-2">
                      <div>
                        <div className="text-xs font-medium uppercase tracking-wider text-gray-400">
                          {t('reservations.table_label')}
                        </div>
                        <div className="text-lg font-bold text-gray-900 mt-0.5">
                          {res.reserved_table}
                        </div>
                      </div>

                      <div className="flex items-center gap-2">
                        {getStatusBadge(res.status)}

                        {/* Three-Dot Action Menu (Only for actionable statuses) */}
                        {['Confirmed', 'Active', 'Requested'].includes(res.status) && (
                          <div className="relative">
                            <button
                              type="button"
                              onClick={(e) => {
                                e.stopPropagation();
                                setMenuOpenId(isMenuOpen ? null : res.name);
                              }}
                              className="p-1.5 rounded-lg text-gray-500 hover:text-gray-700 hover:bg-gray-100 transition-colors focus:outline-none"
                            >
                              <MoreVertical className="w-4 h-4" />
                            </button>

                            {isMenuOpen && (
                              <div
                                className="absolute end-0 mt-1 w-48 bg-white border border-gray-200 rounded-lg shadow-lg z-50 py-1"
                                onClick={(e) => e.stopPropagation()}
                              >
                                <button
                                  type="button"
                                  onClick={() => handleOpenEdit(res)}
                                  className="w-full text-start px-4 py-2 text-xs font-medium text-gray-700 hover:bg-gray-50 flex items-center gap-2"
                                >
                                  <Pencil className="w-3.5 h-3.5 text-blue-600" />
                                  <span>{t('reservations.edit_action')}</span>
                                </button>

                                {res.can_cancel && (
                                  <button
                                    type="button"
                                    onClick={() => handleOpenCancel(res)}
                                    className="w-full text-start px-4 py-2 text-xs font-medium text-red-600 hover:bg-red-50 flex items-center gap-2"
                                  >
                                    <XCircle className="w-3.5 h-3.5 text-red-600" />
                                    <span>{t('reservations.cancel_title')}</span>
                                  </button>
                                )}

                                {res.can_mark_no_show && (
                                  <button
                                    type="button"
                                    onClick={() => handleMarkNoShow(res)}
                                    className="w-full text-start px-4 py-2 text-xs font-medium text-gray-700 hover:bg-gray-50 flex items-center gap-2"
                                  >
                                    <UserX className="w-3.5 h-3.5 text-gray-600" />
                                    <span>{t('reservations.mark_no_show')}</span>
                                  </button>
                                )}
                              </div>
                            )}
                          </div>
                        )}
                      </div>
                    </div>

                    {/* Middle Info Section */}
                    <div className="space-y-2 pt-2 border-t border-gray-100 text-sm">
                      {/* Customer Name */}
                      <div className="flex items-center gap-2.5 text-gray-700">
                        <User className="w-4 h-4 text-gray-400 shrink-0" />
                        <span className="font-semibold text-gray-900 truncate">
                          {res.customer_name || res.customer}
                        </span>
                      </div>

                      {/* Customer Phone */}
                      {res.customer_phone && (
                        <div className="flex items-center gap-2.5 text-gray-600 text-xs">
                          <Phone className="w-3.5 h-3.5 text-gray-400 shrink-0" />
                          <span>{res.customer_phone}</span>
                        </div>
                      )}

                      {/* Guest Count */}
                      <div className="flex items-center gap-2.5 text-gray-600 text-xs">
                        <Users className="w-3.5 h-3.5 text-gray-400 shrink-0" />
                        <span>{t('reservations.guest_count', { count: res.no_of_pax ?? 1 })}</span>
                      </div>

                      {/* Reservation Time */}
                      <div className="flex items-center gap-2.5 text-gray-600 text-xs pt-1">
                        <CalendarClock className="w-3.5 h-3.5 text-blue-600 shrink-0" />
                        <span className="font-medium text-blue-900">
                          {formatDateTime(res.reserved_at)}
                        </span>
                      </div>

                      {/* Why a cancelled booking was cancelled */}
                      {res.status === 'Cancelled' && res.cancel_reason && (
                        <p className="text-xs text-red-700 pt-1 border-t border-gray-50">
                          {t('reservations.cancel_reason_label')}: {res.cancel_reason}
                        </p>
                      )}

                      {/* Comments / Notes */}
                      {res.comments && (
                        <p className="text-xs text-gray-500 italic pt-1 border-t border-gray-50 line-clamp-2">
                          "{res.comments}"
                        </p>
                      )}
                    </div>

                    {/* Primary host action: seat the arriving party (opens its table order) */}
                    {res.status === 'Confirmed' && (
                      <button
                        type="button"
                        onClick={() => handleOpenSeat(res)}
                        className="w-full inline-flex items-center justify-center gap-2 rounded-lg border border-emerald-200 bg-emerald-50 px-3 py-2 text-sm font-semibold text-emerald-800 hover:bg-emerald-100 transition-colors"
                      >
                        <CheckCircle className="w-4 h-4 text-emerald-600" />
                        <span>{t('reservations.seat_action')}</span>
                      </button>
                    )}

                    {res.status === 'Seated' && (
                      <button
                        type="button"
                        onClick={() => handleUnseat(res)}
                        className="w-full inline-flex items-center justify-center gap-2 rounded-lg border border-gray-200 bg-white px-3 py-2 text-sm font-semibold text-gray-700 hover:bg-gray-50 transition-colors"
                      >
                        <Undo2 className="w-4 h-4 text-gray-500" />
                        <span>{t('reservations.unseat_action')}</span>
                      </button>
                    )}
                  </CardContent>
                </Card>
              );
            })}
          </div>
        )}
      </div>

      {/* Edit Dialog */}
      <TableReservationEditDialog
        open={isEditDialogOpen}
        reservation={editReservation}
        availableTables={availableTables}
        onOpenChange={setIsEditDialogOpen}
        onConfirm={handleConfirmEdit}
        minNoticeMinutes={minNoticeMinutes}
      />

      {/* Seat Guest Dialog */}
      <TableReservationCompleteDialog
        open={isSeatDialogOpen}
        reservation={seatReservation}
        onClose={() => {
          setIsSeatDialogOpen(false);
          setSeatReservation(null);
        }}
        onConfirm={handleConfirmSeat}
        loading={seatLoading}
      />

      {/* Cancel Dialog */}
      <TableReservationCancelDialog
        open={isCancelDialogOpen}
        reservation={cancelReservation}
        tableName={cancelReservation?.reserved_table || ''}
        onClose={() => {
          setIsCancelDialogOpen(false);
          setCancelReservation(null);
        }}
        onConfirm={handleConfirmCancel}
        loading={cancelLoading}
      />

      {pendingResApproval && posProfile && (
        <ManagerApproval
          open
          posProfile={posProfile.name}
          privilege="reservation_cancel"
          title={t('privileged_actions.cancel_reservation')}
          summaryLines={[
            `${pendingResApproval.reservation.reserved_table} · ${pendingResApproval.reservation.customer_name || pendingResApproval.reservation.customer}`,
            pendingResApproval.status,
          ]}
          reference={{ doctype: 'URY Table Reservation', name: pendingResApproval.reservation.name }}
          claim={{
            action: 'reservation_cancel',
            reservation: pendingResApproval.reservation.name,
            target_status: pendingResApproval.status,
          }}
          requireReason={!pendingResApproval.reason}
          onApproved={(res) => {
            const pending = pendingResApproval;
            setPendingResApproval(null);
            if (pending.status === 'Cancelled') {
              void handleConfirmCancel(pending.reason || res.reason || '', res, pending.reservation);
            } else {
              void handleMarkNoShow(pending.reservation, res);
            }
          }}
          onCancel={() => setPendingResApproval(null)}
        />
      )}
    </div>
  );
}
