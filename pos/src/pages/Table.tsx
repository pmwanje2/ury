import { Fragment, useCallback, useEffect, useMemo, useRef, useState, type MouseEvent } from 'react';
import { useNavigate } from 'react-router-dom';
import { AlertTriangle, Layout, Square } from 'lucide-react';
import { usePOSStore } from '../store/pos-store';
import { useRootStore } from '../store/root-store';
import {
  getRoomServers, getRooms,
  markTableClean,
  getTables,
  getTableCount,
  getVacantTablesForBranch,
  mergeTablesBatch,
  unmergeTables,
  checkTableReservation,
  createTableReservation,
  getActiveReservations,
  getBranchReservationSettings,
  updateTableReservationStatus,
  extractErrorMessage,
  type Room,
  type Table,
  type TableReservation,
  type BranchReservationSettings,
} from '../lib/table-api';
import { getMergeGroupMembers, formatMergedTableLabelFromGroup, getTableRenderGroups, sortTablesByMergeGroups, formatReservationTime, isReservationLockWindowActive } from '../lib/table-utils';
import { Dialog, DialogContent, DialogHeader, DialogTitle, Spinner } from '@ury/ui';
import { WaitList } from '../components/WaitList';
import { Button } from '@ury/ui';
import { Badge } from '@ury/ui';
import { DINE_IN } from '../data/order-types';
import { getCaptainTransferCandidates, captainTransfer, getFloorPaymentCheck, getTableOrder, tableTransfer } from '../lib/order-api';
import { useBillPrint } from '../lib/use-bill-print';
import { searchPosInvoice, resolvePrintFormat } from '../lib/invoice-api';
import { canCaptainTransfer, derivePOSCapabilities, isUserRestrictedFromTableOrders } from '@ury/core';
import { showToast } from '@ury/ui';
import { t } from '../i18n';
import LayoutView from '../components/LayoutView';
import TableMergeDialog from '../components/TableMergeDialog';
import TableUnmergeDialog from '../components/TableUnmergeDialog';
import TableTransferDialog from '../components/TableTransferDialog';
import CaptainTransferDialog from '../components/CaptainTransferDialog';
import TableCard from '../components/TableCard';
import { askBeforeDiscard } from '../offline/unsent-order';
import { resolveTableServiceRequest, useOpenServiceRequestTables } from '../components/ServiceRequestAlert';
import MergeLinkConnector from '../components/MergeLinkConnector';
import TableReservationDialog, { type ReservationFormData } from '../components/TableReservationDialog';
import TableReservationWarningDialog from '../components/TableReservationWarningDialog';
import { isAuthRequiredError, overrideActionErrorMessage } from '../lib/override-api';
import ManagerApproval, { type ManagerApprovalResult } from '../components/ManagerApproval';

const TableView = ({transfer}: {transfer?: {table:string;room?:string;invoice:string}} = {}) => {
  const navigate = useNavigate();
  const { posProfile, setSelectedTable, setSelectedOrderType } = usePOSStore();
  const user = useRootStore((state) => state.user);
  const { canSettlePayment } = derivePOSCapabilities(user, posProfile);
  const hasTransferRole = canCaptainTransfer(user, posProfile);

  const branch = posProfile?.branch ?? null;
  const [showWaitList, setShowWaitList] = useState(false);
  const [rooms, setRooms] = useState<Room[]>([]);
  const [selectedRoom, setSelectedRoom] = useState<string | null>(null);
  const [tables, setTables] = useState<Table[]>([]);
  const [tablesCache, setTablesCache] = useState<Record<string, Table[]>>({});
  const [loadingRooms, setLoadingRooms] = useState(false);
  const [loadingTables, setLoadingTables] = useState(false);
  const [roomCounts, setRoomCounts] = useState<Record<string, number>>({});

  const [error, setError] = useState<string | null>(null);
  const bill = useBillPrint(useMemo(() => ({tables, selectedRoom}), [tables, selectedRoom]), posProfile?.name, user?.name);
  const printLock = useRef(false);
  const [printingTable, setPrintingTable] = useState<string | null>(null);
  const [menuOpenForTable, setMenuOpenForTable] = useState<string | null>(null);
  const [eligibleMenu, setEligibleMenu] = useState<string | null>(null);
  useEffect(() => {
    let current = true;
    setEligibleMenu(null);
    if (menuOpenForTable && hasTransferRole) {
      getTableOrder(menuOpenForTable).then(async ({ message }) => {
        if (!current || !message?.name) return;
        const candidates = await getCaptainTransferCandidates(message.name);
        if (current && candidates.length) setEligibleMenu(menuOpenForTable);
      }).catch(() => { if (current) setEligibleMenu(null); });
    }
    return () => { current = false; };
  }, [menuOpenForTable, hasTransferRole, branch]);
  const [mergeSourceTable, setMergeSourceTable] = useState<Table | null>(null);
  const [unmergeSourceTable, setUnmergeSourceTable] = useState<Table | null>(null);
  const [transferSourceTable, setTransferSourceTable] = useState<Table | null>(null);
  const [transferInvoice, setTransferInvoice] = useState<{ name: string; profile?: string } | null>(null);
  const [transferDestinationTables, setTransferDestinationTables] = useState<Table[]>([]);
  const [transferDestinationsLoading, setTransferDestinationsLoading] = useState(false);
  const [captainTransferContext, setCaptainTransferContext] = useState<{
    table: Table;
    invoiceName: string;
    currentCaptain: string;
  } | null>(null);

  // Reservation state
  const [branchSettings, setBranchSettings] = useState<BranchReservationSettings | null>(null);
  const [activeReservationsList, setActiveReservationsList] = useState<TableReservation[]>([]);
  const [reservationTable, setReservationTable] = useState<Table | null>(null);
  const [heldReservation, setHeldReservation] = useState<{ reservation: TableReservation; tableName: string } | null>(null);
  const [seatLoading, setSeatLoading] = useState(false);
  const [pendingTableApproval, setPendingTableApproval] = useState<{
    privilege: 'transfer_check' | 'merge_checks';
    profile?: string;
    title: string;
    summaryLines: string[];
    reference: { doctype: string; name: string };
    claim: Record<string, unknown>;
    retry: (res: ManagerApprovalResult) => Promise<void>;
  } | null>(null);

  // Load branch reservation settings
  useEffect(() => {
    setBranchSettings(null);
    if (!branch) return;
    let isMounted = true;
    getBranchReservationSettings(branch)
      .then((settings) => {
        if (isMounted) setBranchSettings(settings);
      })
      .catch((err) => {
        console.error('Failed to load branch reservation settings', err);
        if (isMounted) setBranchSettings(null);
      });
    return () => {
      isMounted = false;
    };
  }, [branch]);

  const isReservationEnabled = Boolean(branchSettings && Number(branchSettings.enable_reservation) === 1);

  // Periodic polling for active reservations so buffer windows and status transitions reflect in real time
  useEffect(() => {
    setActiveReservationsList([]);
    if (!branch || !isReservationEnabled) return;
    let isMounted = true;

    const fetchReservations = async () => {
      if (!isMounted) return;
      try {
        const res = await getActiveReservations(branch);
        if (isMounted && Array.isArray(res)) {
          setActiveReservationsList(res);
        }
      } catch (_e) {
        // Polling failure ignored
      }
    };

    fetchReservations();
    const intervalId = setInterval(fetchReservations, 15000);

    return () => {
      isMounted = false;
      clearInterval(intervalId);
    };
  }, [branch, isReservationEnabled]);

  // Informational toast when a table enters its reservation buffer window
  const notifiedLockReservationsRef = useRef<Set<string>>(new Set());
  useEffect(() => {
    if (!activeReservationsList || activeReservationsList.length === 0) return;

    for (const res of activeReservationsList) {
      if (res.is_lock_window_active && res.status === 'Confirmed' && res.reserved_table) {
        const key = `${res.name || res.reserved_table}_${res.reserved_at}`;
        if (!notifiedLockReservationsRef.current.has(key)) {
          notifiedLockReservationsRef.current.add(key);
          const timeStr = formatReservationTime(res.reserved_at);
          showToast.warning(
            t('tables.reserved_choose_another', { table: res.reserved_table, time: timeStr })
          );
        }
      }
    }
  }, [activeReservationsList]);

  // Derived reservation maps
  const { lockActiveReservationsByTable, upcomingReservationsByTable } = useMemo(() => {
    const lockMap = new Map<string, TableReservation>();
    const upcomingMap = new Map<string, TableReservation>();

    for (const res of activeReservationsList) {
      const isLockActive =
        isReservationLockWindowActive(res, branchSettings?.buffer_time) ||
        (res.is_lock_window_active && res.status === 'Confirmed');
      if (isLockActive && res.status === 'Confirmed') {
        lockMap.set(res.reserved_table, res);
      } else {
        if (!upcomingMap.has(res.reserved_table)) {
          upcomingMap.set(res.reserved_table, res);
        }
      }
    }

    return {
      lockActiveReservationsByTable: lockMap,
      upcomingReservationsByTable: upcomingMap,
    };
  }, [activeReservationsList, branchSettings?.buffer_time]);

  const persistRoomCounts = useCallback((counts: Record<string, number>) => {
    if (!branch) return;
    sessionStorage.setItem(`ury_room_counts_${branch}`, JSON.stringify(counts));
  }, [branch]);

  useEffect(() => {
    let current = true;
    async function fetchRooms() {
      if (!branch) return;
      setLoadingRooms(true);
      setError(null);

      try {
        const sessionKey = `ury_rooms_${branch}`;
        const cached = sessionStorage.getItem(sessionKey);
        let rooms: Room[] | undefined;
        if (cached) {
          try {
            const rows = JSON.parse(cached);
            if (Array.isArray(rows) && rows.every(row => row && Object.prototype.hasOwnProperty.call(row, 'room_type'))) rooms = rows;
          } catch {
            // Rebuild an unreadable cache from the outlet.
          }
        }
        if (!rooms) {
          rooms = (await getRooms(branch)).map(room => ({ ...room, room_type: room.room_type ?? '' }));
          sessionStorage.setItem(sessionKey, JSON.stringify(rooms));
        }
        if (current) {
          setRooms(rooms);
          const availableRooms = rooms;
          setSelectedRoom(prev => availableRooms.some(room => room.name === prev) ? prev : availableRooms[0]?.name ?? null);
        }
      } catch (e) {
        console.error(e);
        if (current) setError(t('tables.failed_to_load_rooms'));
      } finally {
        if (current) setLoadingRooms(false);
      }
    }

    fetchRooms();
    return () => { current = false; };
  }, [branch]);

  useEffect(() => {
    if (!branch || rooms.length === 0) return;
    const cacheKey = `ury_room_counts_${branch}`;
    const cachedCounts = sessionStorage.getItem(cacheKey);
    let shouldFetch = true;

    if (cachedCounts) {
      try {
        const parsedCounts = JSON.parse(cachedCounts) as Record<string, number>;
        setRoomCounts(parsedCounts);
        const hasAllRooms = rooms.every((room) => typeof parsedCounts[room.name] === 'number');
        if (hasAllRooms) {
          shouldFetch = false;
        }
      } catch {
        sessionStorage.removeItem(cacheKey);
      }
    }

    if (!shouldFetch) return;

    async function fetchRoomCounts() {
      try {
        const counts = await Promise.all(
          rooms.map((room) => getTableCount(room.name, room.branch))
        );
        const nextCounts = rooms.reduce((acc, room, index) => {
          acc[room.name] = counts[index];
          return acc;
        }, {} as Record<string, number>);
        setRoomCounts(nextCounts);
        persistRoomCounts(nextCounts);
      } catch (error) {
        console.error('Failed to load room counts', error);
      }
    }

    fetchRoomCounts();
  }, [branch, rooms, persistRoomCounts]);

  const loadTables = useCallback(
    async (roomName: string, options?: { useCache?: boolean }) => {
      if (!roomName) return;
      setError(null);

      const shouldUseCache = options?.useCache !== false;
      if (shouldUseCache && tablesCache[roomName]) {
        setTables(sortTablesByMergeGroups(tablesCache[roomName]));
        setLoadingTables(false);
        return;
      }

      setLoadingTables(true);
      try {
        const fetchedTables = await getTables(roomName);
        const sortedTables = sortTablesByMergeGroups(fetchedTables);
        setTables(sortedTables);
        setTablesCache((prev) => ({ ...prev, [roomName]: sortedTables }));
      } catch (e) {
        console.error(e);
        setError(t('tables.failed_to_load_tables'));
        setTables([]);
      } finally {
        setLoadingTables(false);
      }
    },
    [tablesCache]
  );

  useEffect(() => {
    if (!selectedRoom) return;
    loadTables(selectedRoom);
  }, [selectedRoom, loadTables]);

  const openTable = (tableName: string) => {
    setSelectedOrderType(DINE_IN);
    setSelectedTable(tableName, selectedRoom);
    navigate('/register');
  };
  const askAndOpenTable = async (tableName: string) => {
    const ask = askBeforeDiscard();
    if (!ask || await ask) openTable(tableName);
  };

  const handleNavigateToPOS = async (tableName: string) => {
    if (!selectedRoom) return;

    // Check if user is restricted from taking table orders
    if (isUserRestrictedFromTableOrders(user, posProfile)) {
      showToast.error(t('errors.dine_in_restricted') || 'Dine In is not available for your role');
      return;
    }

    if (!isReservationEnabled) {
      return askAndOpenTable(tableName);
    }
    // Check if table has an ongoing active order first
    try {
      const orderResponse = await getTableOrder(tableName);
      const existingInvoice = orderResponse?.message;
      if (
        existingInvoice &&
        existingInvoice.name &&
        existingInvoice.docstatus === 0
      ) {
        // Ongoing order exists - allow opening/continuing without reservation lock check
        return askAndOpenTable(tableName);
      }
    } catch {
      // Continue to check reservation if order fetch failed
    }

    // Check if table is under active reservation lock window
    const activeLockRes = lockActiveReservationsByTable.get(tableName);
    const isActiveLockRes =
      activeLockRes &&
      (activeLockRes.is_lock_window_active ||
        isReservationLockWindowActive(activeLockRes, branchSettings?.buffer_time)) &&
      activeLockRes.status === 'Confirmed';

    if (isActiveLockRes) {
      setHeldReservation({ reservation: activeLockRes, tableName });
      return;
    }

    try {
      const reservation = await checkTableReservation(tableName);
      const isResLocked =
        reservation &&
        (reservation.is_lock_window_active ||
          isReservationLockWindowActive(reservation, branchSettings?.buffer_time)) &&
        reservation.status === 'Confirmed';

      if (isResLocked) {
        setHeldReservation({ reservation, tableName });
        return;
      }

      return askAndOpenTable(tableName);
    } catch {
      return askAndOpenTable(tableName);
    }
  };

  const handleSeatHeldReservation = async () => {
    if (!heldReservation || !selectedRoom) return;
    const ask = askBeforeDiscard();
    if (ask && !(await ask)) return;
    setSeatLoading(true);
    try {
      await updateTableReservationStatus(heldReservation.reservation.name, 'Seated');
      setHeldReservation(null);
      openTable(heldReservation.tableName);
    } catch (error) {
      showToast.error(extractErrorMessage(error, t('reservations.update_failed')));
    } finally {
      setSeatLoading(false);
    }
  };

  const handleReserveConfirm = async (data: ReservationFormData) => {
    if (!reservationTable) return;
    try {
      await createTableReservation({
        table: reservationTable.name,
        customer: data.customer,
        customer_name: data.customer_name,
        customer_phone: data.customer_phone,
        no_of_pax: data.no_of_pax,
        reserved_at: data.reservedAt,
        notes: data.notes,
        branch: branch || undefined,
      });
      showToast.success(t('reservations.reserve_success'));
      if (selectedRoom) {
        await loadTables(selectedRoom, { useCache: false });
      }
      setReservationTable(null);
    } catch (error) {
      showToast.error(error instanceof Error ? error.message : t('reservations.reserve_failed'));
      throw error;
    }
  };

  const handlePreviewTable = (table: Table, event?: MouseEvent<HTMLButtonElement>) => {
    event?.stopPropagation();
    handleNavigateToPOS(table.name);
  };

  const handlePrintTable = async (table: Table, event: MouseEvent<HTMLButtonElement>) => {
    event.stopPropagation();

    if (!posProfile) {
      showToast.error(t('tables.pos_profile_not_loaded'));
      return;
    }

    if (printLock.current) return;
    printLock.current = true;
    setPrintingTable(table.name);
    try {
      const orderResponse = await getTableOrder(table.name);
      const invoiceId = orderResponse.message?.name;

      if (!invoiceId) {
        showToast.error(t('tables.no_active_order'));
        return;
      }

      if (!await bill.print({
        orderId: invoiceId,
        posProfile,
        printFormat: resolvePrintFormat(
          orderResponse.message ?? {},
          posProfile.print_format
        ),
      })) return;
      showToast.success(t('tables.printed_successfully'));
      await loadTables(table.restaurant_room, { useCache: false });
    } catch (error) {
      showToast.error(error instanceof Error ? error.message : 'Failed to print order');
    } finally {
      printLock.current = false;
      setPrintingTable(null);
    }
  };

  const handleMergeConfirm = async (targetNames: string[], approval?: ManagerApprovalResult) => {
    if (!mergeSourceTable || targetNames.length === 0) return;

    const sourceName = mergeSourceTable.name;

    try {
      await mergeTablesBatch(
        sourceName,
        targetNames,
        approval ? { approvalToken: approval.token, reason: approval.reason, reasonNote: approval.note } : undefined,
      );
      if (selectedRoom) {
        await loadTables(selectedRoom, { useCache: false });
      }
      showToast.success(t('tables.merge_success'));
    } catch (error) {
      if (!approval?.token && isAuthRequiredError(error)) {
        setPendingTableApproval({
          privilege: 'merge_checks',
          title: t('privileged_actions.merge_checks'),
          summaryLines: [`${sourceName} + ${targetNames.join(', ')}`],
          reference: { doctype: 'URY Table', name: sourceName },
          claim: { action: 'merge_tables', anchor_table: sourceName, tables: [...targetNames].sort() },
          retry: (res) => handleMergeConfirm(targetNames, res),
        });
        return;
      }
      showToast.error(overrideActionErrorMessage(error, 'tables.merge_failed'));
      throw error;
    }
  };

  const handleUnmergeConfirm = async () => {
    if (!unmergeSourceTable) return;

    try {
      await unmergeTables(unmergeSourceTable.name);
      if (selectedRoom) {
        await loadTables(selectedRoom, { useCache: false });
      }
      showToast.success(t('tables.unmerge_success'));
    } catch (error) {
      showToast.error(error instanceof Error ? error.message : t('tables.unmerge_failed'));
      throw error;
    }
  };

  const validateActiveTableOrder = async (tableName: string) => {
    const orderResponse = await getTableOrder(tableName);
    const invoice = orderResponse.message;

    if (!invoice?.name) {
      throw new Error(t('tables.no_active_order'));
    }
    if (invoice.invoice_printed === 1) {
      throw new Error(t('tables.order_already_billed'));
    }

    return invoice;
  };

  const handleOpenTransferTable = async (table: Table, expectedInvoice?: string) => {
    if (getMergeGroupMembers(table, tables).length > 1) {
      showToast.error(t('tables.transfer_not_for_merged'));
      return;
    }

    if (!branch) {
      showToast.error(t('tables.transfer_failed'));
      return;
    }

    setTransferSourceTable(table);
    setTransferInvoice(null);
    setTransferDestinationTables([]);
    setTransferDestinationsLoading(true);

    try {
      const invoice = await validateActiveTableOrder(table.name);
      if (expectedInvoice && invoice.name !== expectedInvoice) throw new Error(t('tables.no_active_order'));
      const destinations = await getVacantTablesForBranch(branch, table.name, invoice.name);
      setTransferDestinationTables(destinations);
      setTransferInvoice({ name: invoice.name, profile: invoice.pos_profile });
    } catch (error) {
      setTransferSourceTable(null);
      setTransferInvoice(null);
      setTransferDestinationTables([]);
      showToast.error(error instanceof Error ? error.message : t('tables.transfer_failed'));
    } finally {
      setTransferDestinationsLoading(false);
    }
  };

  useEffect(() => {
    if (!transfer || !branch) return;
    if (transfer.room && transfer.room !== selectedRoom) {
      setSelectedRoom(transfer.room);
      return;
    }
    const source = tables.find(table => table.name === transfer.table);
    if (!source) return;
    navigate('/tables',{replace:true,state:null});
    void handleOpenTransferTable(source,transfer.invoice);
  },[transfer,branch,tables,selectedRoom]);

  const handleOpenCaptainTransfer = async (table: Table) => {
    try {
      const invoice = await validateActiveTableOrder(table.name);
      if (!invoice.waiter) {
        throw new Error(t('tables.no_active_order'));
      }
      setCaptainTransferContext({
        table,
        invoiceName: invoice.name,
        currentCaptain: invoice.waiter,
      });
    } catch (error) {
      showToast.error(error instanceof Error ? error.message : t('tables.transfer_failed'));
    }
  };

  const handleTableTransferConfirm = async (newTable: string, targetProfile?: string, approval?: ManagerApprovalResult) => {
    if (!transferSourceTable || !transferInvoice) return;
    const fromTable = transferSourceTable.name;
    const invName = transferInvoice.name;
    const sourceProfile = transferInvoice.profile || posProfile?.name;

    try {
      await tableTransfer(
        fromTable,
        newTable,
        invName,
        approval ? { approvalToken: approval.token, reason: approval.reason, reasonNote: approval.note } : undefined,
        targetProfile,
      );
      if (selectedRoom) {
        await loadTables(selectedRoom, { useCache: false });
      }
      showToast.success(t('tables.transfer_success'));
    } catch (error) {
      if (!approval?.token && isAuthRequiredError(error)) {
        setPendingTableApproval({
          privilege: 'transfer_check',
          title: t('privileged_actions.transfer_check'),
          summaryLines: [`${fromTable} → ${newTable}`, `${t('privileged_actions.check_ref')}: ${invName}`],
          reference: { doctype: 'POS Invoice', name: invName },
          profile: sourceProfile,
          claim: targetProfile
            ? { action: 'transfer_check_outlet', from_profile: sourceProfile, to_profile: targetProfile, to_table: newTable, invoice: invName }
            : { action: 'table_transfer', from_table: fromTable, to_table: newTable, invoice: invName },
          retry: (res) => handleTableTransferConfirm(newTable, targetProfile, res),
        });
        return;
      }
      showToast.error(overrideActionErrorMessage(error, 'tables.transfer_failed'));
      throw error;
    }
  };

  const handleCaptainTransferConfirm = async (newCaptain: string, approval?: ManagerApprovalResult) => {
    if (!captainTransferContext) return;

    const { currentCaptain, invoiceName } = captainTransferContext;

    try {
      await captainTransfer(
        currentCaptain,
        newCaptain,
        invoiceName,
        approval ? { approvalToken: approval.token, reason: approval.reason, reasonNote: approval.note } : undefined,
      );
      if (selectedRoom) {
        await loadTables(selectedRoom, { useCache: false });
      }
      showToast.success(t('tables.captain_transfer_success'));
    } catch (error) {
      if (!approval?.token && isAuthRequiredError(error)) {
        setPendingTableApproval({
          privilege: 'transfer_check',
          title: t('privileged_actions.transfer_check'),
          summaryLines: [`${currentCaptain} → ${newCaptain}`, `${t('privileged_actions.check_ref')}: ${invoiceName}`],
          reference: { doctype: 'POS Invoice', name: invoiceName },
          claim: { action: 'captain_transfer', from_waiter: currentCaptain, to_waiter: newCaptain, invoice: invoiceName },
          retry: (res) => handleCaptainTransferConfirm(newCaptain, res),
        });
        return;
      }
      showToast.error(overrideActionErrorMessage(error, 'tables.transfer_failed'));
      throw error;
    }
  };

  const mergeAvailableTables = useMemo(() => {
    if (!mergeSourceTable) return [];
    const sourceCluster = new Set(getMergeGroupMembers(mergeSourceTable, tables));
    return tables.filter((table) => {
      if (table.name === mergeSourceTable.name) return false;
      if (sourceCluster.has(table.name)) return false;
      if (table.occupied === 1 && mergeSourceTable.occupied === 1) return false;
      return true;
    });
  }, [mergeSourceTable, tables]);

  const tablesToDisplay = useMemo(() => sortTablesByMergeGroups(tables), [tables]);

  const unmergeGroupMembers = useMemo(() => {
    if (!unmergeSourceTable) return [];
    return getMergeGroupMembers(unmergeSourceTable, tablesToDisplay);
  }, [unmergeSourceTable, tablesToDisplay]);

  const tableRenderGroups = useMemo(() => getTableRenderGroups(tablesToDisplay), [tablesToDisplay]);
  const serviceRequestTables = useOpenServiceRequestTables();

  const cleanTable = async (table: Table) => {
    try {
      await markTableClean(table.name);
      if (selectedRoom) await loadTables(selectedRoom, { useCache: false });
    } catch (error) {
      showToast.error(extractErrorMessage(error, t('floor.clean_failed')));
    }
  };

  const payTable = async (table: Table) => {
    try {
      const { message } = await getFloorPaymentCheck(table.name);
      if (!message?.name) {
        showToast.error(t('tables.no_active_order'));
        return;
      }
      const { data } = await searchPosInvoice(message.name, 'Draft');
      const check = data.find((invoice) => invoice.name === message.name);
      if (!check) throw new Error(t('tables.no_active_order'));
      navigate('/orders', { state: { floorPaymentCheck: check } });
    } catch (error) {
      showToast.error(extractErrorMessage(error, t('tables.no_active_order')));
    }
  };

  const renderTableCard = (table: Table, className?: string) => {
    const mergeMembers = getMergeGroupMembers(table, tables);
    const mergeGroupLabel =
      mergeMembers.length > 1 ? formatMergedTableLabelFromGroup(mergeMembers) : undefined;
    const canTransferTable = table.occupied === 1 && mergeMembers.length <= 1;

    const isReservedLock = lockActiveReservationsByTable.has(table.name);
    const upcomingRes = upcomingReservationsByTable.get(table.name) || null;
    const activeRes = lockActiveReservationsByTable.get(table.name) || null;

    return (
    <TableCard
      key={table.name}
      table={table}
      isReserved={isReservedLock}
      upcomingReservation={upcomingRes}
      activeReservation={activeRes}
      reservationEnabled={isReservationEnabled}
      mergeGroupLabel={mergeGroupLabel}
      className={className}
      menuOpen={menuOpenForTable === table.name}
      onMenuOpenChange={(open) => { setEligibleMenu(null); setMenuOpenForTable(open ? table.name : null); }}
      onMerge={() => setMergeSourceTable(table)}
      onUnmerge={() => setUnmergeSourceTable(table)}
      onTransferTable={canTransferTable ? () => void handleOpenTransferTable(table) : undefined}
      onTransferCaptain={() => void handleOpenCaptainTransfer(table)}
      showCaptainTransfer={hasTransferRole && menuOpenForTable === table.name && eligibleMenu === table.name}
      onReserve={isReservationEnabled ? () => setReservationTable(table) : undefined}
      onNavigate={() => handleNavigateToPOS(table.name)}
      onPreview={(event) => handlePreviewTable(table, event)}
      onPrint={(event) => handlePrintTable(table, event)}
      serviceRequest={serviceRequestTables.get(table.name) ?? null}
      onResolveServiceRequest={() => {
        const request = serviceRequestTables.get(table.name);
        if (request) void resolveTableServiceRequest(request.name).catch(() => {});
      }}
      allowDirtySeating={branchSettings?.block_dirty_table_seating === 0}
      onMarkClean={() => void cleanTable(table)}
      onPay={canSettlePayment ? () => void payTable(table) : undefined}
      isPrinting={printingTable === table.name}
    />
    );
  };

  const hasRooms = rooms.length > 0;
  const showGridSkeleton = loadingTables || !selectedRoom;

  const handleRoomChange = (roomName: string) => {
    if (roomName === selectedRoom) {
      loadTables(roomName, { useCache: false });
      return;
    }

    setSelectedRoom(roomName);

    if (tablesCache[roomName]) {
      setTables(sortTablesByMergeGroups(tablesCache[roomName]));
      setLoadingTables(false);
    } else {
      setLoadingTables(true);
      setTables([]);
    }
  };

  const [isLayoutView, setIsLayoutView] = useState(false);

  const [overlay, setOverlay] = useState(false);
  const [servers, setServers] = useState<Record<string, string>>({});
  useEffect(() => {
    let current = true;
    setServers({});
    if (isLayoutView && overlay && branch) {
      getRoomServers(branch, tables.filter(table => table.occupied).map(table => table.name))
        .then(result => { if (current) setServers(result); })
        .catch(() => { if (current) showToast.error(t('tables.no_active_order')); });
    }
    return () => { current = false; };
  }, [isLayoutView, overlay, branch, tables]);

  const handleLayoutView = () => {
    if (selectedRoom) {
      loadTables(selectedRoom, { useCache: false });
    }
    setIsLayoutView(true);
  };

  if (isLayoutView && selectedRoom && !heldReservation) {
    const selectedArea = rooms.find(room => room.name === selectedRoom)?.room_type;
    return (
      <div className="flex h-full min-h-0 flex-col">
        <nav className="flex flex-wrap items-center gap-1 bg-background p-2">
          {[...new Set(rooms.map(room => room.room_type).filter(Boolean))].map(area =>
            <Button key={area} variant="tab" data-selected={selectedArea === area}
              onClick={() => handleRoomChange(rooms.find(room => room.room_type === area)!.name)}>{area}</Button>)}
          {rooms.filter(room => !room.room_type || room.room_type === selectedArea).map(room =>
            <Button key={room.name} variant="outline" aria-pressed={room.name === selectedRoom} onClick={() => handleRoomChange(room.name)}>{room.name}</Button>)}
          <Button variant="outline" aria-pressed={overlay} onClick={() => setOverlay(!overlay)}>{t('workstation.overlay')}</Button>
        </nav>
      <LayoutView
        servers={overlay ? servers : {}}
        reserved={lockActiveReservationsByTable}
        onOpen={table => {
          if (table.custom_table_state === 'Dirty' && branchSettings?.block_dirty_table_seating !== 0) return;
          if (canSettlePayment && table.is_take_away !== 1 && table.custom_table_state === 'Check Printed') void payTable(table);
          else void handleNavigateToPOS(table.name);
        }}
        selectedRoom={selectedRoom}
        tables={tablesToDisplay}
        onBackToGrid={() => setIsLayoutView(false)}
        onMarkClean={(table) => void cleanTable(table)}
        onPay={canSettlePayment ? payTable : undefined}
        onRefresh={() => loadTables(selectedRoom, { useCache: false })}
      />
      </div>
    );
  }

  return (
    <div className="flex flex-col h-full">
      <div className="p-4 bg-white border-b border-border">
        <div className="max-w-screen-xl mx-auto">
          <div className="flex flex-col gap-3">
            <div className="flex justify-between items-start gap-4">
              <div className="flex flex-wrap gap-2">
                {loadingRooms && (
                  <div className="flex-1 min-w-[160px]">
                    <Spinner message={t('common.loading_rooms')} />
                  </div>
                )}

                {!loadingRooms && !hasRooms && (
                  <div className="flex items-center gap-2 text-gray-500 text-sm">
                    <AlertTriangle className="w-4 h-4" />
                    {t('tables.no_rooms_for_branch')}
                  </div>
                )}

                {rooms.map((room) => (
                  <Button
                    key={room.name}
                    variant="tab"
                    data-selected={selectedRoom === room.name}
                    onClick={() => handleRoomChange(room.name)}
                    className="h-fit"
                  >
                    {room.name}
                    {typeof roomCounts[room.name] === 'number' ? (
                      <Badge variant="outline" className="ms-2 bg-white/60">
                        {roomCounts[room.name]}
                      </Badge>
                    ) : null}
                  </Button>
                ))}
              </div>

              <div className="flex flex-wrap justify-end gap-2">
                {isReservationEnabled && <Button variant="outline" className="min-h-11"
                  onClick={() => setShowWaitList(true)}>{t('floor.waitlist')}</Button>}
                <Button
                  variant="tab"
                  className="flex items-center gap-2 text-sm"
                  onClick={() => handleLayoutView()}
                >
                  <Layout className="w-4 h-4" />
                  {t('tables.layout_view')}
                </Button>
              </div>
            </div>
          </div>
        </div>
      </div>

      {showWaitList && branch && (
        <Dialog open onOpenChange={setShowWaitList}>
          <DialogContent size="lg" className="!absolute inset-y-0 end-0 m-0 max-h-dvh w-full max-w-xl overflow-y-auto rounded-none bg-background">
            <DialogHeader><DialogTitle>{t('floor.waitlist')}</DialogTitle></DialogHeader>
            <div className="px-4 pb-6">
              <WaitList key={branch} branch={branch} rooms={rooms}
                onSeated={() => { if (selectedRoom) void loadTables(selectedRoom, { useCache: false }); }} />
            </div>
          </DialogContent>
        </Dialog>
      )}

      <div className="flex-1 overflow-auto bg-gray-50 p-6">
        <div className="max-w-screen-xl mx-auto h-full">
          {error && !loadingTables ? (
            <div className="h-full flex flex-col items-center justify-center gap-3 text-red-500">
              <AlertTriangle className="w-10 h-10" />
              <p>{error}</p>
            </div>
          ) : showGridSkeleton ? (
            <Spinner message={t('common.loading_tables')} />
          ) : tablesToDisplay.length === 0 ? (
            <div className="h-full flex flex-col items-center justify-center gap-3 text-gray-500">
              <Square className="w-10 h-10" />
              <p>{t('tables.no_tables_found')}</p>
            </div>
          ) : (
            <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 md:grid-cols-3 lg:grid-cols-4 xl:grid-cols-5 pb-40">
              {tableRenderGroups.map((group) =>
                group.length === 1 ? (
                  renderTableCard(group[0])
                ) : (
                  <div
                    key={group.map((t) => t.name).join('-')}
                    className="col-span-full flex flex-wrap items-stretch gap-y-2 rounded-lg border border-blue-200/70 bg-blue-50/40 p-2"
                  >
                    {group.map((table, index) => (
                      <Fragment key={table.name}>
                        {renderTableCard(
                          table,
                          'min-w-[9.5rem] flex-1 basis-[calc(50%-1.5rem)] sm:basis-[calc(33.333%-1.5rem)] md:min-w-[10rem] md:max-w-[14rem]'
                        )}
                        {index < group.length - 1 && (
                          <MergeLinkConnector
                            leftTable={table.name}
                            rightTable={group[index + 1].name}
                          />
                        )}
                      </Fragment>
                    ))}
                  </div>
                )
              )}
            </div>
          )}
        </div>
      </div>

      <TableMergeDialog
        open={mergeSourceTable !== null}
        onOpenChange={(open) => {
          if (!open) setMergeSourceTable(null);
        }}
        sourceTable={mergeSourceTable}
        availableTables={mergeAvailableTables}
        onConfirm={handleMergeConfirm}
      />

      <TableUnmergeDialog
        open={unmergeSourceTable !== null}
        onOpenChange={(open) => {
          if (!open) setUnmergeSourceTable(null);
        }}
        sourceTable={unmergeSourceTable}
        groupMembers={unmergeGroupMembers}
        onConfirm={handleUnmergeConfirm}
      />

      <TableTransferDialog
        open={transferSourceTable !== null}
        onOpenChange={(open) => {
          if (!open) {
            setTransferSourceTable(null);
            setTransferInvoice(null);
            setTransferDestinationTables([]);
          }
        }}
        sourceTable={transferSourceTable}
        destinationTables={transferDestinationTables}
        loading={transferDestinationsLoading}
        onConfirm={handleTableTransferConfirm}
      />

      <CaptainTransferDialog
        open={captainTransferContext !== null}
        onOpenChange={(open) => {
          if (!open) setCaptainTransferContext(null);
        }}
        currentCaptain={captainTransferContext?.currentCaptain ?? ''}
        invoiceName={captainTransferContext?.invoiceName ?? ''}
        onConfirm={handleCaptainTransferConfirm}
      />

      <TableReservationDialog
        open={reservationTable !== null}
        table={reservationTable}
        onOpenChange={(open) => {
          if (!open) setReservationTable(null);
        }}
        onConfirm={handleReserveConfirm}
        minNoticeMinutes={branchSettings?.min_reservation_notice}
      />

      <TableReservationWarningDialog
        open={heldReservation !== null}
        reservation={heldReservation?.reservation ?? null}
        tableName={heldReservation?.tableName ?? ''}
        onClose={() => setHeldReservation(null)}
        onSeat={() => void handleSeatHeldReservation()}
        seatLoading={seatLoading}
      />

      {bill.dialog && <ManagerApproval {...bill.dialog} />}
      {pendingTableApproval && posProfile && (
        <ManagerApproval
          open
          posProfile={pendingTableApproval.profile || posProfile.name}
          privilege={pendingTableApproval.privilege}
          title={pendingTableApproval.title}
          summaryLines={pendingTableApproval.summaryLines}
          reference={pendingTableApproval.reference}
          claim={pendingTableApproval.claim}
          onApproved={(res) => {
            const pending = pendingTableApproval;
            setPendingTableApproval(null);
            void pending.retry(res);
          }}
          onCancel={() => setPendingTableApproval(null)}
        />
      )}

      {/* Status Legend */}
      <div className="fixed bottom-[4.5rem] w-full p-4 bg-white border-t border-border">
        <div className="max-w-screen-xl mx-auto">
          <div className="flex items-center justify-center gap-6 text-sm">
            <div className="flex items-center gap-2">
              <div className="w-4 h-4 bg-emerald-50 border border-emerald-300 rounded"></div>
              <span>{t('tables.available')}</span>
            </div>
            <div className="flex items-center gap-2">
              <div className="w-4 h-4 bg-amber-50 border border-amber-400 rounded"></div>
              <span>{t('tables.occupied')}</span>
            </div>
            <div className="flex items-center gap-2">
              <div className="w-4 h-4 bg-blue-50/40 border border-blue-200/70 rounded"></div>
              <span>{t('tables.merged')}</span>
            </div>
            {isReservationEnabled && (
              <div className="flex items-center gap-2">
                <div className="w-4 h-4 bg-primary-50 border border-primary-400 rounded"></div>
                <span>{t('tables.reserved_badge')}</span>
              </div>
            )}
          </div>
        </div>
      </div>
    </div>
  );
};

export default TableView;
