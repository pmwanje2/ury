import { onProfilePairing, syncProfilePairing } from './profile-pairing';
import { forgetUnsentOrder } from '../offline/unsent-order';
import { checkCovers } from '../lib/check-covers';
import { normalizeCovers } from '@ury/core/covers';
import { create } from 'zustand';
import { v4 as uuidv4 } from 'uuid';
import { clearStoredOutletProfile, getOutletCacheGeneration, ownedSessionKey, getSessionUser, isLinkDown, storage, siteCurrencyCode, currencyDisplaySymbol } from '@ury/core';
// Subpath import: keeps this pure helper independent of tests that mock the '@ury/core' barrel.
import { resolveDefaultCustomer, profileLacksDefaultCustomerConfig } from '@ury/core/default-customer';
import * as menuApi from '../lib/menu-api';
import type {
  ActiveServingPeriod,
  TaxSummary,
  MenuItem as APIMenuItem,
  BundleOverride,
  SelectedModifier,
} from '../lib/menu-api';
import { type BusinessDateSnapshot, type PosProfileLimited, getLiveOutletSelection, getCurrencyInfo, PosProfileCombined, getCombinedPosProfile, getPosProfileOrSelection } from '../lib/pos-profile-api';
import { extractOutletError, getAvailableOutlets, setActiveOutlet, type AvailableOutlet, type SetActiveOutletResponse } from '../lib/outlet-api';
import { getMenuCourses } from '../lib/menu-course-api';
import { t } from '../i18n';
import { cartMergeKey, isMergeEligible, resolveItemConsolidationMode, sentQtyFor } from '../lib/cart-merge';
import { getCustomerGroups, getCustomerTerritories } from '../lib/customer-api';
import { DEFAULT_ORDER_TYPE, OrderType } from '../data/order-types';
import { getCheckSeatNames, parseSeatNames } from '../lib/seat-names';
import { getTableOrder, TableOrder } from '../lib/order-api';
import { fetchStartupPayments, getPaymentModes, getPaymentModeDetails, type PaymentModeConfig, type StartupPayments } from '../lib/payment-api';
import { beginOpenTableRead, openTableReadCurrent, rememberOpenTableCheck, forgetOpenTableCheck } from '../offline/open-table-checks';
import { isOutboxOffline } from '../offline/outbox-status';
import { clearUnscopedProfileRead, offlineCaptureEnabled } from '../pwa/runtime-caching';
import { bindOfflineUser, cachedOfflineProfile, syncOfflineCapture } from '../pwa/register-offline';

// Constants
// Both catalog requests populate the same grid. Only publish the most recently requested menu.
let menuRequestVersion = 0;
const MAX_QUANTITY = 99;
const MIN_QUANTITY = 0;

// Custom error class for cart operations
class CartError extends Error {
  constructor(message: string) {
    super(message);
    this.name = 'CartError';
  }
}

// Extend the API MenuItem to include UI-specific properties
export interface MenuItem extends Omit<APIMenuItem, 'rate' | 'item_image'> {
  id: string;
  name: string;
  image: string | null;
  price: number;
  quantity?: number;
  description?: string;
  special_dish?: 1 | 0;
  category?: string;
  variants?: Array<{ id: string; name: string; price: number }>;
  addons?: Array<{ id: string; name: string; price: number; category: 'sides' | 'drinks' | 'desserts' }>;
  selectedVariant?: { id: string; name: string; price: number };
  selectedAddons?: Array<{ id: string; name: string; price: number }>;
  uniqueId?: string;
  tax_rate?: number;
  unavailable_daypart?: boolean;
  daypart_label?: string | null;
  promo_rate?: number | null;
  promo_label?: string | null;
}

export interface Customer {
  id: string;
  name: string;
  phone: string;
}

/**
 * Where the current customer came from:
 *  - 'auto'   preselected from the POS Profile default for the order type; follows order-type changes
 *  - 'manual' picked or cleared by the user; never overwritten by order-type changes
 *  - 'order'  loaded from an existing order; never overwritten
 */
export type CustomerSource = 'auto' | 'manual' | 'order';

export interface OrderItem extends MenuItem {
  quantity: number;
  seatNo?: number;
  courseOverride?: string;
  selectedVariant?: { id: string; name: string; price: number };
  selectedAddons?: { id: string; name: string; price: number }[];
  uniqueId?: string;
  comment?: string;
  /**
   * Stable server-side line identity for this cart line.
   *
   * For a line loaded from an existing order this is the value persisted on
   * the invoice row (`POS Invoice Item-reservation_line_key`); for a line
   * added in this session it is the locally generated `uniqueId`, which the
   * server then persists. Either way the SAME string is sent back on every
   * subsequent `sync_order`, which is what lets the backend see a quantity
   * change as a delta on an existing line rather than as a remove + add
   * (B02b). Never derive it from the invoice child row's `name`.
   */
  reservationLineKey?: string;
  /**
   * The real POS Invoice Item child-table row `name` for a line loaded from
   * an already-saved/printed invoice (via `loadTableOrder`) — undefined for
   * a line only staged locally and not yet synced to the server. This is
   * the authoritative selector `reduce_order_item_qty` matches on for an
   * IMMEDIATE reduce-and-notify action taken right after a fresh load;
   * unlike `reservationLineKey`, it is NOT safe to carry across an
   * intervening `sync_order` save (the child row is regenerated then) — only
   * use it against data just returned by `loadTableOrder`/`getTableOrder`.
   * `id`/`uniqueId` are locally-derived keys (item_code + variant/addons)
   * and must never be sent to that API as the row selector.
   */
  invoiceItemName?: string;
  ury_held?: number;
  fireAt?: string | null;
  fireConfirmationPending?: boolean;
  parentLineKey?: string | null;
  lineRole?: 'Standard' | 'Modifier' | 'Combo Header' | 'Combo Upcharge';
  isModifier?: boolean;
  modifierPrefix?: string | null;
  modifierGroup?: string | null;
  modifierOption?: string | null;
  selectedModifiers?: SelectedModifier[];
  bundleOverrides?: BundleOverride[];
  inheritParentRouting?: boolean;
  hideUnpricedOnReceipt?: boolean;
  // Authoritative POS Invoice Item state that gates round consolidation.
  uom?: string;
  stock_uom?: string;
  discount_percentage?: number;
  discount_amount?: number;
  custom_price_overridden?: number;
  custom_is_complimentary?: number;
  custom_is_open_item?: number;
  custom_kitchen_anchor?: string | null;
  is_free_item?: number;
}

export interface PaymentMode {
  id: string;
  name: string;
  enabled: boolean;
}

export interface Category {
  name: string;
  label: string;
  icon?: string;
}

function offlineMenuReadFailed(error: unknown, profile: PosProfileCombined | null): boolean {
  return !!profile && offlineCaptureEnabled(profile) && isLinkDown(error)
    && cachedOfflineProfile(getSessionUser())?.name === profile.name;
}

function categoriesFromItems(items: MenuItem[]): Category[] {
  const seen = new Map<string, string>();
  for (const item of items) {
    if (item.course && !seen.has(item.course)) seen.set(item.course, item.course_label || item.course);
  }
  return Array.from(seen, ([name, label]) => ({ name, label }));
}

function keepSelection(selected: string, categories: Category[]): string {
  return !selected || categories.some((c) => c.name === selected) ? selected : '';
}

// A server course list wins; a list derived from items follows each menu load.
function withMenuItems(
  state: { categories: Category[]; categoriesDerived: boolean; selectedCategory: string },
  menuItems: MenuItem[],
) {
  const categories = state.categories.length && !state.categoriesDerived
    ? state.categories : categoriesFromItems(menuItems);
  return {
    menuItems, categories, categoriesDerived: categories !== state.categories,
    selectedCategory: keepSelection(state.selectedCategory, categories),
  };
}

export interface Order {
  id: string;
  cartId: string;
  customerId?: string;
  paymentModeId: string;
  paymentMode: string;
  orderType: OrderType;
  status: 'pending' | 'paid' | 'preparing' | 'ready' | 'completed' | 'cancelled';
  totalAmount: number;
  paidAmount: number;
  createdAt: string;
  updatedAt: string;
}

interface CartTotals {
  subtotal: number;
  tax: number;
  total: number;
  itemCount: number;
}

interface Aggregator {
  customer: string;
}

export type ErrorCorrect = {item_code:string;qty:number;rate:number};
// Only unsent units come off as a free error correct; the sent floor is a void.
function cartCorrections(pending:ErrorCorrect[], before:OrderItem[], after:OrderItem[], sent:POSState['originalSentItems']) {
  const kept = new Map(after.map(row=>[row.uniqueId,row.quantity]));
  const removed = before.flatMap(row=>{
    const qty = row.quantity - Math.max(kept.get(row.uniqueId) ?? 0, sentQtyFor(row, sent));
    return qty>0 ? [{item_code:row.item || row.name, qty, rate:row.price}] : [];
  });
  return [...pending,...removed].slice(0,50);
}

const childrenOf = (rows: OrderItem[], row: OrderItem) => {
  const key = row.reservationLineKey || row.uniqueId;
  return key ? rows.filter((child) => child.parentLineKey === key) : [];
};

/**
 * Index of the cart line an incoming tap should grow, or -1 for a new line.
 * Priority 1: a matching unfired line. Priority 2 (Consolidate Matching Lines,
 * online only, so offline append=1 never names a sent row; never held or
 * scheduled-fire): a matching sent line, which keeps its line key so the KOT
 * engine fires only the delta. "Online" is the outbox's view (gateway
 * reachable, session verified), with navigator.onLine as the fallback.
 */
function findMergeTarget(state: Pick<POSState, 'activeOrders' | 'originalSentItems' | 'posProfile'>,
  incoming: OrderItem, incomingChildren: OrderItem[]): number {
  const mode = resolveItemConsolidationMode(state.posProfile?.item_consolidation_mode);
  if (mode === 'Separate Per Round' || incoming.invoiceItemName || !isMergeEligible(incoming)) return -1;
  const rows = state.activeOrders;
  const key = cartMergeKey(incoming, incomingChildren);
  const matches = (row: OrderItem) => {
    const children = childrenOf(rows, row);
    return !row.parentLineKey && isMergeEligible(row)
      && children.every((child) => isMergeEligible({ ...child, isModifier: false }))
      && cartMergeKey(row, children) === key;
  };
  const isSent = (row: OrderItem) => sentQtyFor(row, state.originalSentItems) > 0;
  const unfired = rows.findIndex((row) => !isSent(row) && matches(row));
  if (unfired !== -1 || mode !== 'Consolidate Matching Lines' || isOutboxOffline(state.posProfile) || navigator.onLine === false
    || incoming.ury_held || incoming.fireAt) {
    return unfired;
  }
  return rows.findIndex((row) => isSent(row) && matches(row));
}

function growLine(rows: OrderItem[], index: number, quantity: number): OrderItem[] {
  const target = rows[index];
  const key = target.reservationLineKey || target.uniqueId;
  const ratio = target.quantity > 0 ? quantity / target.quantity : 1;
  return rows.map((row, i) => {
    if (i === index) return { ...row, quantity };
    if (key && row.parentLineKey === key) {
      return { ...row, quantity: Math.min(MAX_QUANTITY, Math.round(row.quantity * ratio * 1000) / 1000) };
    }
    return row;
  });
}

interface OutletTarget {
  owner: string | null;
  name: string | null; // null while the server selection is unknown
}

interface POSState {
  outletTarget: OutletTarget | null;
  profileRetryTarget: OutletTarget | null;
  // Owns the cart even if a failed request temporarily withdraws the usable profile.
  lastConfirmedOutlet: { owner: string | null; name: string } | null;
  outletGeneration: number;
  switchingOutlet: string | null;
  lastRequestedOutlet: OutletTarget | null;
  switchError: string | null;
  pendingErrorCorrects: ErrorCorrect[];
  menuItems: MenuItem[];
  categories: Category[];
  categoriesDerived: boolean;
  activeOrders: OrderItem[];
  activeSeat: number;
  selectedCategory: string;
  selectedTable: string | null;
  selectedRoom: string | null;
  searchQuery: string;
  selectedCustomer: Customer | null;
  customerSource: CustomerSource;
  selectedOrderType: OrderType;
  quickFilter: 'all' | 'special';
  selectedItem: MenuItem | null;
  cartId: string | null;
  loading: boolean;
  menuLoading: boolean;
  menuUnavailableOffline: boolean;
  orderLoading: boolean;
  profileLoading: boolean;
  error: string | null;
  profileLoadError: string | null;
  paymentModes: string[];
  paymentModeDetails: Record<string, PaymentModeConfig>;
  orders: Order[];
  selectedAggregator: Aggregator | null;
  currency: string;
  currencySymbol: string | null;
  editCustomer: { invoice: string; customer: string } | null;
  isUpdatingOrder: boolean;
  orderId: string | null;
  originalSentItems: Array<{
    invoice_item_name?: string;
    item_code: string;
    item_name: string;
    reservation_line_key: string;
    qty: number;
    rate: number;
    comment: string;
    ury_held?: number;
  }>;
  posProfile: PosProfileCombined | null;
  availableOutlets: AvailableOutlet[];
  requiresOutletSelection: boolean;
  customerGroups: string[];
  territories: string[];
  tableOrder: TableOrder | null;
  isInitializing: boolean;
  isRetrying: boolean;
  orderComment: string;
  /** Short name for the order or check (Susan, Seat 2); not a Customer. */
  seatNames: Record<number, string>;
  loadedSeatNames: Record<number, string>;
  dirtySeatNames: Record<number, string>;
  loadOfflineSeatNames: (names: Record<number, string>) => void;
  setSeatName: (seat: number, name: string) => void;
  guestLabel: string;
  noOfPax: number;
  lastModifiedTime: string | null;
  /**
   * Voluntarily-triggered POS Closing dialog (Header menu "Close Shift"),
   * distinct from POSOpeningProvider's own forced-closure blocking states.
   * Read by POSOpeningProvider's normal-render branch so the dialog can be
   * shown as an overlay without unmounting the app underneath it.
   */
  showVoluntaryClosing: boolean;
  activeServingPeriod: ActiveServingPeriod | null;
  activeTaxSummary: TaxSummary | null;
  activePriceList: string | null;
}

interface POSStore extends POSState {
  fetchMenuItems: (attempt?: InitializationAttempt) => Promise<void>;
  fetchAggregatorMenu: (aggregator: string, attempt?: InitializationAttempt) => Promise<void>;
  fetchCategories: (attempt?: InitializationAttempt) => Promise<void>;
  fetchPaymentModes: (startup?: StartupPayments, attempt?: InitializationAttempt) => Promise<void>;
  addToOrder: (item: OrderItem) => Promise<void>;
  setActiveSeat: (seat: number) => void;
  setLinePlacement: (id: string, placement: Pick<OrderItem, 'seatNo' | 'courseOverride'>) => void;
  addConfiguredItems: (parent: OrderItem, children: OrderItem[], replaceParentUniqueId?: string) => Promise<void>;
  removeFromOrder: (uniqueId: string) => Promise<void>;
  updateQuantity: (uniqueId: string, quantity: number) => Promise<void>;
  clearOrder: () => Promise<void>;
  setSelectedCategory: (category: string) => void;
  setSearchQuery: (query: string) => void;
  setSelectedCustomer: (customer: Customer | null) => void;
  setSelectedTable: (table: string | null, room: string | null, doNotLoadOrder?: boolean) => void;
  setSelectedOrderType: (type: OrderType) => void;
  /** Preselect the profile's default customer for the current order type (new, non-manual orders only). */
  applyAutoCustomer: () => void;
  setQuickFilter: (filter: 'all' | 'special') => void;
  setSelectedItem: (item: MenuItem | null) => void;
  initializeCart: () => Promise<void>;
  processPayment: (paymentMode: string, amount: number) => Promise<void>;
  updateOrderStatus: (orderId: string, status: Order['status']) => Promise<void>;
  latestShift?: {profile: PosProfileCombined; data: BusinessDateSnapshot};
  applyShiftSnapshot: (profile: string, snapshot: BusinessDateSnapshot) => void;
  fetchPosProfile: (forceRefresh?: boolean, switchProfile?: PosProfileLimited, rejectOnError?: boolean, startup?: InitializationAttempt) => Promise<void>;
  fetchAvailableOutlets: (attempt?: InitializationAttempt) => Promise<void>;
  switchOutlet: (posProfileName: string) => Promise<void>;
  fetchCustomerGroups: () => Promise<void>;
  fetchTerritories: () => Promise<void>;
  fetchCurrencySymbol: (attempt?: InitializationAttempt) => Promise<void>;
  getCartTotals: () => CartTotals;
  itemExistsInCart: (uniqueId: string) => boolean;
  validateQuantity: (quantity: number) => boolean;
  getItemPrice: (item: OrderItem) => number;
  getItemQuantityFromCart: (item: MenuItem) => number;
  loadTableOrder: (table: string, throwOnError?: boolean) => Promise<void>;
  clearTableOrder: () => void;
  isMenuInteractionDisabled: () => boolean;
  isOrderInteractionDisabled: () => boolean;
  initializeApp: (attempt?: 'retry') => Promise<void>;
  setOrderForUpdate: (
    orderId: string | null,
    customer?: string,
    modified?: string,
    originalItems?: POSState['originalSentItems'],
    loadedOrder?: TableOrder,
  ) => void;
  resetOrderState: () => void;
  setSelectedAggregator: (aggregator: Aggregator | null) => void;
  setOrderComment: (comment: string) => void;
  setGuestLabel: (label: string) => void;
  setNoOfPax: (pax: number) => void;
  /**
   * Updates only the comment/note on an existing cart line, leaving quantity
   * and everything else untouched. Additive — used by the Captain order
   * screen (`pos/src/captain`) to support note-only edits on already-sent
   * items without going through the full `ProductDialog` edit flow (which
   * removes+re-adds the line and would also expose variant/addon controls
   * that don't apply to a sent item). Does not affect existing Cashier
   * `OrderPanel`/`ProductDialog` behavior, which never calls this.
   */
  updateItemComment: (uniqueId: string, comment: string) => void;
  setItemHeld: (uniqueId: string, held: boolean) => void;
  setShowVoluntaryClosing: (show: boolean) => void;
}

const generateUniqueId = (item: OrderItem): string => {
  if (
    item.isModifier ||
    item.parentLineKey ||
    item.lineRole === 'Combo Header' ||
    (item.selectedModifiers && item.selectedModifiers.length > 0) ||
    (item.bundleOverrides && item.bundleOverrides.length > 0)
  ) {
    return item.uniqueId || item.reservationLineKey || `${item.id}-${uuidv4()}`;
  }
  const placement = item.seatNo || item.courseOverride
    ? `-seat-${item.seatNo || 0}-course-${item.courseOverride || ''}` : '';
  const variantId = item.selectedVariant?.id || 'default';
  const addonIds = item.selectedAddons?.map(addon => addon.id).sort().join('-') || 'no-addons';
  return `${item.id}-${variantId}-${addonIds}${placement}`;
};

function parseJsonArray<T>(raw?: string | null): T[] {
  if (!raw) return [];
  try {
    const parsed = JSON.parse(raw);
    return Array.isArray(parsed) ? parsed : [];
  } catch {
    return [];
  }
}

const calculateItemPrice = (item: OrderItem): number => {
  const basePrice = item.selectedVariant?.price || item.price;
  const addonsTotal = item.selectedAddons?.reduce((sum, addon) => sum + addon.price, 0) || 0;
  return basePrice + addonsTotal;
};

let tableLoadRequestId = 0;
let profileRequestId = 0;
interface InitializationAttempt {
  generation: number;
  owner: string | null;
  profileRequestId?: number;
  menuRequestId?: number;
}

let initializationGeneration = 0;
let activeInitialization: InitializationAttempt | undefined;

function initializationIsCurrent(attempt?: InitializationAttempt) {
  return !attempt || (attempt.generation === initializationGeneration && attempt.owner === getSessionUser());
}

// Release the loader flags and invalidate only reads owned by the superseded startup.
function supersedeInitialization(): Partial<POSState> {
  ++initializationGeneration;
  const attempt = activeInitialization;
  if (!attempt) return {};
  activeInitialization = undefined;
  if (attempt.profileRequestId === profileRequestId) {
    ++profileRequestId;
    loadingOutlet = undefined;
  }
  const cancelMenu = attempt.menuRequestId === menuRequestVersion;
  if (cancelMenu) ++menuRequestVersion;
  return { isInitializing: false, isRetrying: false, ...(cancelMenu && { menuLoading: false }) };
}

let loadingOutlet: {
  target: OutletTarget;
  generation: number;
  forceRefresh: boolean;
  promise: Promise<void>;
} | undefined;
let outletWrite: Promise<void> = Promise.resolve();

export function withdrawOutletProfile() {
  clearStoredOutletProfile();
  return { posProfile: null, profileRetryTarget: null, profileLoadError: null, paymentModes: [], paymentModeDetails: {}, latestShift: undefined };
}

function resetOutletData(): Partial<POSState> {
  sessionStorage.removeItem('menuCategories');
  storage.removeItem('currencySymbol');
  ++menuRequestVersion;
  return {
    menuLoading: false,
    menuUnavailableOffline: false,
    categoriesDerived: false,
    activeOrders: [],
    activeSeat: 0,
    selectedTable: null,
    selectedRoom: null,
    selectedAggregator: null,
    tableOrder: null,
    isUpdatingOrder: false,
    editCustomer: null,
    selectedCustomer: null,
    customerSource: 'auto',
    pendingErrorCorrects: [],
    orderId: null,
    originalSentItems: [],
    orderComment: '',
    seatNames: {},
    loadedSeatNames: {},
    dirtySeatNames: {},
    guestLabel: '',
    noOfPax: 1,
    lastModifiedTime: null,
    menuItems: [],
    categories: [],
    selectedCategory: '',
    activeServingPeriod: null,
    activeTaxSummary: null,
    activePriceList: null,
    currencySymbol: null,
    error: null,
  };
}

function profileErrorMessage(error: unknown): string {
  return extractOutletError(error, '').message.trim() || 'Failed to fetch POS profile';
}

function recoveredProfileState(state: POSState, owner: string | null, name: string, requestId: number) {
  const requested = state.lastRequestedOutlet;
  return {
    ...(activeInitialization?.profileRequestId !== requestId && supersedeInitialization()),
    profileRetryTarget: null,
    profileLoadError: null,
    error: null,
    ...(requested && requested.owner === owner && requested.name === name ? { switchError: null } : {}),
  };
}

function confirmOutlet(state: POSState, owner: string | null, name: string, previousName = state.posProfile?.name): Partial<POSState> {
  const prior = state.lastConfirmedOutlet;
  if (prior?.owner === owner && prior.name === name) return {};
  const oldName = prior?.name ?? previousName;
  const discard = !!prior || (oldName ? oldName !== name : state.activeOrders.length > 0);
  return { ...(discard ? resetOutletData() : {}), lastConfirmedOutlet: { owner, name } };
}

function hasConfirmedProfile({ posProfile, lastConfirmedOutlet }: POSState): boolean {
  return !!lastConfirmedOutlet && lastConfirmedOutlet.owner === getSessionUser()
    && lastConfirmedOutlet.name === posProfile?.name;
}

function publishOutletProfile(posProfile: string) {
  if (typeof window !== 'undefined') {
    window.dispatchEvent(new CustomEvent('pos:outlet-switched', { detail: { posProfile } }));
  }
}

function refreshOutletData(state: POSStore, startup?: InitializationAttempt) {
  return Promise.allSettled([
    state.fetchAvailableOutlets(startup), state.fetchMenuItems(startup), state.fetchCategories(startup),
    state.fetchPaymentModes(undefined, startup), state.fetchCurrencySymbol(startup),
  ]);
}

export const usePOSStore = create<POSStore>((set, get) => ({
  menuItems: [],
  categories: [],
  categoriesDerived: false,
  activeOrders: [],
  activeSeat: 0,
  selectedCategory: '',
  selectedTable: null,
  selectedRoom: null,
  searchQuery: '',
  selectedCustomer: null,
  customerSource: 'auto' as CustomerSource,
  selectedOrderType: DEFAULT_ORDER_TYPE as OrderType,
  quickFilter: "all",
  selectedItem: null,
  cartId: null,
  loading: false,
  menuLoading: false,
  menuUnavailableOffline: false,
  orderLoading: false,
  profileLoading: false,
  error: null,
  paymentModes: ['Cash'],
  paymentModeDetails: {},
  orders: [],
  outletTarget: null,
  profileRetryTarget: null,
  profileLoadError: null,
  lastConfirmedOutlet: null,
  outletGeneration: 0,
  switchingOutlet: null,
  lastRequestedOutlet: null,
  switchError: null,
  posProfile: null,
  availableOutlets: [],
  requiresOutletSelection: false,
  customerGroups: [],
  territories: [],
  selectedAggregator: null,
  currency: siteCurrencyCode() || storage.getItem('currency') || 'INR',
  currencySymbol: storage.getItem('currencySymbol') || null,
  tableOrder: null,
  isInitializing: true,
  isRetrying: false,
  editCustomer: null,
  isUpdatingOrder: false,
  pendingErrorCorrects: [],
  orderId: null,
  originalSentItems: [],
  showVoluntaryClosing: false,
  activeServingPeriod: null,
  activeTaxSummary: null,
  activePriceList: null,
  orderComment: '',
  seatNames: {},
  loadedSeatNames: {},
  dirtySeatNames: {},
  guestLabel: '',
  noOfPax: 1,
  lastModifiedTime: null,

  initializeApp: async (attempt) => {
    const retry = attempt === 'retry';
    if (retry && get().isRetrying) return;
    let profileError: string | null = null;
    const released = supersedeInitialization();
    const startup: InitializationAttempt = { generation: initializationGeneration, owner: getSessionUser() };
    activeInitialization = startup;
    try {
      set({ ...released, isInitializing: true, isRetrying: retry, error: null });
      
      await bindOfflineUser(startup.owner);
      if (!initializationIsCurrent(startup)) return;
      const retrySelection = retry && get().requiresOutletSelection && !get().outletTarget?.name;
      const profileRead = get().fetchPosProfile(retrySelection, undefined, true, startup).then(() => true, error => {
        if (hasConfirmedProfile(get())) return false; // Keep the usable profile and its tenders.
        profileError = profileErrorMessage(error);
        throw error;
      });
      const payments = fetchStartupPayments();
      const [profileResult, _outletsResult, menuResult, categoriesResult, paymentModesResult] = await Promise.allSettled([
        profileRead,
        get().fetchAvailableOutlets(startup),
        get().fetchMenuItems(startup),
        get().fetchCategories(startup),
        Promise.all([profileRead, payments]).then(([refreshed, result]) => {
          if (refreshed && initializationIsCurrent(startup) && get().posProfile) return get().fetchPaymentModes(result, startup);
        }),
      ]);

      if (!initializationIsCurrent(startup)) return;
      if (profileResult.status === 'fulfilled' && profileResult.value && get().requiresOutletSelection) {
        set({ error: profileError });
        return;
      }

      if (profileResult.status === 'rejected' ||
          !get().posProfile ||
          menuResult.status === 'rejected' || 
          categoriesResult.status === 'rejected' ||
          paymentModesResult.status === 'rejected') {
        set({ error: profileError ?? 'Failed to initialize app. Please retry.' });
      }
    } catch {
      if (initializationIsCurrent(startup)) set({ error: profileError ?? 'Failed to initialize app. Please retry.' });
    } finally {
      if (initializationIsCurrent(startup)) {
        activeInitialization = undefined;
        set({ isInitializing: false, isRetrying: false });
      }
    }
  },

  fetchAvailableOutlets: async (attempt) => {
    try {
      const owner = getSessionUser();
      const requestId = profileRequestId;
      const generation = get().outletGeneration;
      const outlets = await getAvailableOutlets();
      if (owner !== getSessionUser() || !initializationIsCurrent(attempt) ||
          requestId !== profileRequestId || generation !== get().outletGeneration) return;
      if (outlets.length > 0) {
        set({ availableOutlets: outlets });
        if (get().requiresOutletSelection) window.dispatchEvent(new Event('pos:outlet-selection-required'));
      }
    } catch (error) {
      console.error('Error fetching available outlets:', error);
    }
  },

  switchOutlet: async (posProfileName: string) => {
    const owner = getSessionUser();
    const generation = get().outletGeneration + 1;
    set({
      ...supersedeInitialization(),
      outletGeneration: generation, switchingOutlet: posProfileName, switchError: null,
      lastRequestedOutlet: { owner, name: posProfileName },
    });
    const isCurrent = () => generation === get().outletGeneration && owner === getSessionUser();
    let restoredOutletError: Error | undefined;
    try {
      // Serialize the session mutation, while allowing profile reads to overlap.
      const write = outletWrite.then(() => owner === getSessionUser() ? setActiveOutlet(posProfileName) : undefined);
      outletWrite = write.then(() => undefined, () => undefined);
      let selection: SetActiveOutletResponse | undefined;
      let rejectedWrite: { error: unknown } | undefined;
      try {
        selection = await write;
      } catch (error) {
        rejectedWrite = { error };
      }
      if (owner !== getSessionUser()) return;
      const posted = selection?.active_outlet === posProfileName && selection.pos_profile === posProfileName
        ? selection : undefined;
      let activeName = posted?.active_outlet ?? null;
      // Invalidate profile reads and cached pairing permission before any reconciliation I/O.
      ++profileRequestId;
      ++tableLoadRequestId;
      set({
        ...withdrawOutletProfile(),
        ...(activeName ? confirmOutlet(get(), owner, activeName) : {}),
        outletTarget: { owner, name: activeName },
        requiresOutletSelection: !activeName, profileLoading: false, orderLoading: false,
        ...(posted?.available_outlets?.length ? { availableOutlets: posted.available_outlets } : {}),
      });
      // The session may already have changed. Drop the previous profile in both stores before any read.
      if (typeof window !== 'undefined') {
        window.dispatchEvent(new Event('pos:outlet-selection-required'));
      }
      const clearingCache = clearUnscopedProfileRead();
      if (!activeName) {
        if (!isCurrent()) return;
        // The write may have committed before the response failed. Never infer the session outlet.
        try {
          activeName = (await getLiveOutletSelection()).activeName;
        } catch {
          // Keep the unresolved target until the operator retries.
        }
        if (!isCurrent()) return;
        if (!activeName) {
          throw rejectedWrite?.error ?? new Error(t('outlets.switch_failed'));
        }
        // Preserve the open order when the rejected write left its outlet active.
        set({
          ...confirmOutlet(get(), owner, activeName),
          outletTarget: { owner, name: activeName },
        });
      }
      if (!isCurrent()) return;
      if (activeName !== posProfileName) {
        restoredOutletError = extractOutletError(rejectedWrite?.error, t('outlets.switch_failed'));
        set({ switchError: restoredOutletError.message });
      }
      await get().fetchPosProfile(!posted, posted);
      if (!isCurrent()) return;
      if (get().posProfile?.name !== activeName) throw new Error(t('outlets.switch_failed'));
      publishOutletProfile(activeName);
      await Promise.all([clearingCache, refreshOutletData(get())]);

      if (!isCurrent()) return;
    } catch (error) {
      if (isCurrent()) set(state => ({
        switchError: restoredOutletError ? state.switchError : extractOutletError(error, t('outlets.switch_failed')).message,
        profileRetryTarget: !state.posProfile && state.outletTarget?.name ? state.outletTarget : null,
      }));
      throw restoredOutletError ?? error;
    } finally {
      if (generation === get().outletGeneration) set({ switchingOutlet: null });
    }
    // The rejection is already visible and may have been dismissed during refresh.
    if (restoredOutletError) throw restoredOutletError;
  },

  applyShiftSnapshot: (name, snapshot) => set(state => {
    if (state.posProfile?.name !== name) return state;
    return {latestShift: {profile: state.posProfile, data: snapshot}};
  }),

  fetchPosProfile: async (forceRefresh = false, switchProfile, rejectOnError = false, startup) => {
    const { outletTarget, switchingOutlet } = get();
    let generation = get().outletGeneration;
    const owner = getSessionUser();
    let target = outletTarget?.owner === owner ? outletTarget : null;
    if (target && !target.name && (!forceRefresh || switchingOutlet)) return;
    if (target && loadingOutlet?.target === target && loadingOutlet.generation === generation &&
        (!forceRefresh || loadingOutlet.forceRefresh)) {
      if (startup) startup.profileRequestId = profileRequestId;
      return loadingOutlet.promise;
    }
    const supersedesStartup = !!activeInitialization && activeInitialization !== startup;
    if (supersedesStartup) {
      const released = supersedeInitialization();
      // The refresh takes ownership of the bootstrap reads until its replacements settle.
      startup = { generation: initializationGeneration, owner };
      activeInitialization = startup;
      set(released);
    }
    const requestId = ++profileRequestId;
    if (startup) startup.profileRequestId = requestId;
    const isCurrent = () => generation === get().outletGeneration && requestId === profileRequestId && owner === getSessionUser();
    const load = async () => {
      let liveTarget: OutletTarget | null = null;
      let liveOutlets: AvailableOutlet[] | undefined;
      try {
        let currencySymbolHandled = false;
        const key = ownedSessionKey('posProfile');
        const cached = !target && key && sessionStorage.getItem(key);
        const storedProfile = cached ? JSON.parse(cached) : null;
        const lastConfirmed = get().lastConfirmedOutlet;
        const previousName = target?.name ?? (lastConfirmed?.owner === owner ? lastConfirmed.name : null)
          ?? get().posProfile?.name ?? storedProfile?.name;
        let reloadOutletData = false;
        let profileName = target?.name;
        const changeOutlet = async (name: string | null, choices?: AvailableOutlet[]) => {
          target = { owner, name };
          ++generation;
          ++tableLoadRequestId;
          if (loadingOutlet?.promise === promise) {
            loadingOutlet.target = target;
            loadingOutlet.generation = generation;
          }
          set({
            ...withdrawOutletProfile(),
            ...(name ? confirmOutlet(get(), owner, name, previousName) : {}),
            outletTarget: target, outletGeneration: generation,
            ...(choices && { availableOutlets: choices, error: null }),
            requiresOutletSelection: !name, profileLoading: Boolean(name), orderLoading: false,
          });
          window.dispatchEvent(new Event('pos:outlet-selection-required'));
          await clearUnscopedProfileRead();
        };
        if (!switchingOutlet && (target || (forceRefresh && previousName))) {
          // Other tabs share the server session. Only an ongoing switch has a confirmed target.
          let selection: Awaited<ReturnType<typeof getLiveOutletSelection>>;
          try {
            selection = await getLiveOutletSelection();
          } catch (error) {
            if (!isCurrent()) return;
            const offline = cachedOfflineProfile(owner);
            if (isLinkDown(error) && offline?.name && offline.name === previousName) {
              const profile = { ...offline, floor_pin_login: false };
              if (key) sessionStorage.setItem(key, JSON.stringify(profile));
              target ??= { owner, name: offline.name };
              set({
                ...confirmOutlet(get(), owner, offline.name),
                ...recoveredProfileState(get(), owner, offline.name, requestId),
                outletTarget: target, posProfile: profile, profileLoading: false,
              });
              syncProfilePairing(profile);
              publishOutletProfile(offline.name);
              if (supersedesStartup) await refreshOutletData(get(), startup);
              return;
            }
            // A failed lookup cannot establish a change of outlet. Keep the identity for
            // retry, but withdraw the unverified profile and its pairing permission.
            if (previousName) {
              target ??= { owner, name: previousName };
              const lookupError = profileErrorMessage(error);
              // The profile read has failed. Retry must not join its pending fallback list.
              if (loadingOutlet?.promise === promise) loadingOutlet = undefined;
              set({ ...withdrawOutletProfile(), outletTarget: target, profileLoading: false,
                requiresOutletSelection: true, profileLoadError: lookupError, error: lookupError, isRetrying: false });
              syncProfilePairing(null);
              window.dispatchEvent(new Event('pos:outlet-selection-required'));
              if (!get().availableOutlets.length && isCurrent()) {
                const fallback = startup ?? { owner, generation: initializationGeneration };
                await get().fetchAvailableOutlets(fallback);
                if (!isCurrent() || !initializationIsCurrent(fallback)) return;
                if (get().availableOutlets.length) {
                  set({ profileLoadError: null, error: null });
                  return;
                }
              }
            }
            throw error;
          }
          if (!isCurrent()) return;
          const live = selection.activeName;
          if (!live) {
            await changeOutlet(null, selection.outlets);
            return;
          }
          liveOutlets = selection.outlets;
          liveTarget = { owner, name: live };
          profileName = live;
          reloadOutletData = live !== previousName || !get().posProfile;
          if (live !== previousName || (target && live !== target.name)) {
            await changeOutlet(live, liveOutlets);
            if (!isCurrent()) return;
          } else if (get().posProfile?.name === live || !get().availableOutlets.length) {
            set({ availableOutlets: liveOutlets });
          }
        }
        if (!profileName && storedProfile) {
          const profile = storedProfile;
          if (profile.country && 'custom_invoice_warning_time' in profile && !profileLacksDefaultCustomerConfig(profile) && profile.enable_payment_without_printing !== undefined) {
            // Stale-while-revalidate: populate state from the cache immediately so
            // the UI stays responsive, then fall through and revalidate against
            // the server so desk configuration changes take effect on reload.
            set({
              // Pairing requires confirmation from the current server response.
              posProfile: { ...profile, floor_pin_login: false },
              profileLoading: false,
              profileLoadError: null,
              error: null,
              currency: profile.currency || siteCurrencyCode() || 'INR'
            });
            get().applyAutoCustomer();
            if (!storage.getItem('currencySymbol')) {
              currencySymbolHandled = true;
              get().fetchCurrencySymbol(startup);
            }
          }
        }

        if (!get().posProfile) {
          set({ profileLoading: true, error: null });
        }
        const bootstrap = typeof getPosProfileOrSelection === 'function'
          ? await getPosProfileOrSelection(switchProfile ?? profileName ?? undefined, forceRefresh, cachedOfflineProfile(owner))
          : { requiresOutletSelection: false, availableOutlets: [], profile: await getCombinedPosProfile() };
        if (!isCurrent()) return;

        if (bootstrap.requiresOutletSelection || !bootstrap.profile) {
          await changeOutlet(null, bootstrap.availableOutlets);
          if (!bootstrap.availableOutlets.length && isCurrent()) await get().fetchAvailableOutlets(startup);
          return;
        }

        const combinedProfile = bootstrap.profile;
        if (target && (combinedProfile.name !== target.name || combinedProfile.pos_profile !== target.name)) {
          throw new Error(t('outlets.switch_failed'));
        }
        if (!target && previousName && combinedProfile.name !== previousName) {
          // A cold boot can resolve a different till after payment reads started from session storage.
          await changeOutlet(combinedProfile.name);
          if (!isCurrent()) return;
          reloadOutletData = true;
        } else if (forceRefresh && !target) {
          target = { owner, name: combinedProfile.name };
          set({ outletTarget: target });
        }
        // The loaded till's ury_offline_capture decides the /pos worker; off unregisters it.
        try {
          await syncOfflineCapture(combinedProfile as { ury_offline_capture?: unknown }, getSessionUser());
        } catch (offlineError) {
          console.error('Offline capture setup failed', offlineError);
        }

        if (!isCurrent()) return;
        const profileStartup = activeInitialization?.profileRequestId === requestId ? activeInitialization : undefined;
        if (key) sessionStorage.setItem(key, JSON.stringify(combinedProfile));
        set({
          ...confirmOutlet(get(), owner, combinedProfile.name, previousName),
          ...recoveredProfileState(get(), owner, combinedProfile.name, requestId),
          ...(liveOutlets && { availableOutlets: liveOutlets }),
          posProfile: combinedProfile,
          requiresOutletSelection: false,
          profileLoading: false,
          currency: combinedProfile.currency || siteCurrencyCode() || 'INR'
        });
        get().applyAutoCustomer();

        syncProfilePairing(combinedProfile);
        if (reloadOutletData) publishOutletProfile(combinedProfile.name);
        if (reloadOutletData || supersedesStartup) {
          await refreshOutletData(get(), profileStartup);
        } else {
          const needsOutletList = forceRefresh && !get().availableOutlets.length;
          await Promise.all([
            needsOutletList && !switchingOutlet && get().fetchAvailableOutlets(profileStartup),
            !currencySymbolHandled && !storage.getItem('currencySymbol') && get().fetchCurrencySymbol(profileStartup),
          ]);
        }
      } catch (error) {
        if (!isCurrent()) return;
        syncProfilePairing(null);
        if (!target && isLinkDown(error) && cachedOfflineProfile(getSessionUser()) && get().posProfile) {
          set({ profileLoading: false, profileLoadError: null, error: null });
          return;
        }
        console.error('Error fetching POS profile:', error);
        const profileLoadError = hasConfirmedProfile(get()) ? null : profileErrorMessage(error);
        set({
          isInitializing: !!activeInitialization && !supersedesStartup,
          profileRetryTarget: get().posProfile ? null : liveTarget,
          profileLoadError,
          error: profileLoadError,
          profileLoading: false
        });
        if (target || rejectOnError) throw error;
      }
    };
    const promise = load();
    if (target) loadingOutlet = { target, generation, forceRefresh, promise };
    try {
      await promise;
      // A switch waiting for its initial profile must also wait for a refresh that superseded it.
      if (target && loadingOutlet?.target === target && loadingOutlet.generation === generation &&
          loadingOutlet.promise !== promise) {
        await loadingOutlet.promise;
      }
    } finally {
      if (loadingOutlet?.promise === promise) loadingOutlet = undefined;
      if (supersedesStartup && activeInitialization === startup) activeInitialization = undefined;
    }
  },

  fetchCurrencySymbol: async (attempt) => {
    const target = get().outletTarget;
    try {
      const currency = get().currency;
      const response = await getCurrencyInfo(currency);
      if (target !== get().outletTarget || !initializationIsCurrent(attempt)) return;
      const symbol = currencyDisplaySymbol(currency, response.symbol);
      
      set({ currencySymbol: symbol });
      storage.setItem('currencySymbol', symbol);
    } catch (error) {
      if (target !== get().outletTarget || !initializationIsCurrent(attempt)) return;
      console.error('Error fetching currency symbol:', error);
      const fb = currencyDisplaySymbol(get().currency);
      set({ currencySymbol: fb });
      storage.setItem('currencySymbol', fb);
    }
  },

  fetchMenuItems: async (attempt) => {
    const { posProfile, selectedRoom, selectedOrderType, selectedCustomer, selectedAggregator } = get();
    if (selectedOrderType === 'Aggregators' && selectedAggregator) {
      return get().fetchAggregatorMenu(selectedAggregator.customer, attempt);
    }
    if (!posProfile?.restaurant) return;
    const version = ++menuRequestVersion;
    if (attempt) attempt.menuRequestId = version;

    try {
      set({ menuLoading: true, menuUnavailableOffline: false, error: get().profileLoadError });
      const payload = Object.prototype.hasOwnProperty.call(menuApi, 'getRestaurantMenuWithMeta')
        ? await menuApi.getRestaurantMenuWithMeta(
            posProfile.name,
            selectedRoom,
            selectedOrderType,
            selectedCustomer?.id || null,
          )
        : {
            items: await menuApi.getRestaurantMenu(posProfile.name, selectedRoom, selectedOrderType),
            active_serving_period: null,
            tax_summary: null,
            price_list: null,
          };
      if (version !== menuRequestVersion) return;
      const items = payload.items || [];
      
      const menuItems: MenuItem[] = items.map((item: any) => ({
        id: item.item,
        name: item.item_name,
        image: item.item_image || null,
        price: typeof item.rate === 'string' ? parseFloat(item.rate) : item.rate || 0,
        item: item.item,
        item_name: item.item_name,
        item_image: item.item_image,
        course: item.course,
        course_label: item.course_label || item.course,
        description: item.description || '',
        special_dish: item.special_dish || 0,
        custom_is_open_priced: Number(item.custom_is_open_priced || 0),
        custom_allow_zero_price: Number(item.custom_allow_zero_price || 0),
        tax_rate: 0,
        unavailable_daypart: Boolean(item.unavailable_daypart),
        daypart_label: item.daypart_label ?? null,
        promo_rate: item.promo_rate != null ? Number(item.promo_rate) : null,
        promo_label: item.promo_label ?? null,
        is_combo_meal: Boolean(item.is_combo_meal),
        product_bundle: item.product_bundle || null,
        bundle_defaults: Array.isArray(item.bundle_defaults) ? item.bundle_defaults : [],
        has_modifiers: Boolean(item.has_modifiers),
        has_required_modifiers: Boolean(item.has_required_modifiers),
        prompt_on_add: Boolean(item.prompt_on_add),
        modifier_groups: Array.isArray(item.modifier_groups) ? item.modifier_groups : [],
      }));

      set((state) => ({
        ...withMenuItems(state, menuItems),
        activeServingPeriod: payload.active_serving_period ?? null,
        activeTaxSummary: payload.tax_summary ?? null,
        activePriceList: payload.price_list ?? null,
      }));
    } catch (error) {
      if (version !== menuRequestVersion) return;
      if (offlineMenuReadFailed(error, posProfile)) {
        set({ menuUnavailableOffline: true });
        return;
      }
      set({ error: get().profileLoadError ?? 'Failed to load menu items' });
      console.error('Error loading menu items:', error);
    } finally {
      if (version === menuRequestVersion) set({ menuLoading: false });
    }
  },

  fetchAggregatorMenu: async (aggregator, attempt) => {
    const version = ++menuRequestVersion;
    if (attempt) attempt.menuRequestId = version;
    try {
      set({ menuLoading: true, menuUnavailableOffline: false, error: get().profileLoadError });
      const items = await menuApi.getAggregatorMenu(aggregator, get().posProfile?.name);
      if (version !== menuRequestVersion) return;
      
      const menuItems: MenuItem[] = items.map((item: any) => ({
        ...item,
        id: item.item,
        name: item.item_name,
        image: item.item_image || null,
        price: typeof item.rate === 'string' ? parseFloat(item.rate) : item.rate || 0,
        category: item.course
      }));

      set((state) => ({ ...withMenuItems(state, menuItems), menuLoading: false }));
    } catch (error) {
      if (version !== menuRequestVersion) return;
      set({ error: get().profileLoadError ?? 'Failed to load aggregator menu', menuLoading: false });
      console.error('Error loading aggregator menu:', error);
    }
  },

  fetchCategories: async (attempt) => {
    const target = get().outletTarget;
    try {
      // Serve the shared cache, then always revalidate: a list cached before the
      // menu had courses would otherwise hide them for the whole session.
      const cached = sessionStorage.getItem('menuCategories');
      if (cached) set({ categories: JSON.parse(cached), categoriesDerived: false });
      let courses: Category[];
      try {
        courses = await getMenuCourses();
      } catch (error) {
        // The category rail can already derive courses from available menu items.
        if (cached || offlineMenuReadFailed(error, get().posProfile)) return;
        throw error;
      }
      if (target !== get().outletTarget || !initializationIsCurrent(attempt)) return;
      sessionStorage.setItem('menuCategories', JSON.stringify(courses));
      const categories = courses.length ? courses : categoriesFromItems(get().menuItems);
      set((state) => ({
        categories, categoriesDerived: !courses.length,
        selectedCategory: keepSelection(state.selectedCategory, categories),
      }));
    } catch (error) {
      if (target !== get().outletTarget || !initializationIsCurrent(attempt)) return;
      set({ error: get().profileLoadError ?? 'Failed to load menu categories' });
      throw error;
    }
  },

  fetchPaymentModes: async (startup, attempt) => {
    const owner = getSessionUser();
    try {
      if (get().lastConfirmedOutlet?.owner !== owner && !get().requiresOutletSelection) {
        await get().fetchPosProfile();
      }
      if (!initializationIsCurrent(attempt)) return;
      const confirmed = get().lastConfirmedOutlet;
      const profile = get().posProfile?.name;
      if (!profile || confirmed?.name !== profile || confirmed.owner !== owner || owner !== getSessionUser()) return;
      const generation = getOutletCacheGeneration();
      const isCurrent = () => initializationIsCurrent(attempt) && generation === getOutletCacheGeneration() && owner === getSessionUser()
        && get().posProfile?.name === profile && get().lastConfirmedOutlet?.owner === owner;
      let details: PaymentModeConfig[] = [];
      let modes: string[] = [];
      try {
        details = await getPaymentModeDetails(profile, startup);
        modes = details.map((row) => row.mode_of_payment);
      } catch {
        if (!isCurrent()) return;
        modes = await getPaymentModes(profile);
      }
      if (!isCurrent()) return;
      const detailsMap: Record<string, PaymentModeConfig> = {};
      for (const row of details) {
        if (row?.mode_of_payment) detailsMap[row.mode_of_payment] = row;
      }
      set({ paymentModes: modes, paymentModeDetails: detailsMap });
    } catch (error) {
      console.error('Failed to fetch payment modes:', error);
    }
  },

  initializeCart: async () => {
    set({ cartId: uuidv4() });
  },

  setActiveSeat: (seat) => set({ activeSeat: seat }),
  setLinePlacement: (id, placement) => set((state) => {
    const parent = state.activeOrders.find((line) => line.uniqueId === id);
    if (!parent || parent.invoiceItemName) return state;
    return { activeOrders: state.activeOrders.map((line) =>
      line === parent || (!!parent.reservationLineKey && line.parentLineKey === parent.reservationLineKey)
        ? { ...line, ...placement } : line,
    ) };
  }),

  addToOrder: async (item: OrderItem) => {
    try {
      if (!item.invoiceItemName && get().selectedOrderType === 'Dine In') {
        item = { ...item, seatNo: item.seatNo ?? get().activeSeat };
      }
      if (!get().validateQuantity(item.quantity)) {
        throw new CartError(`Quantity must be between ${MIN_QUANTITY} and ${MAX_QUANTITY}`);
      }

      const uniqueId = generateUniqueId(item);
      const existingItemIndex = findMergeTarget(get(), item, []);

      if (existingItemIndex !== -1) {
        const existingItem = get().activeOrders[existingItemIndex];
        const newQuantity = Math.round((existingItem.quantity + item.quantity) * 1000) / 1000;

        if (!get().validateQuantity(newQuantity)) {
          throw new CartError(`Cannot add item. Total quantity would exceed ${MAX_QUANTITY}`);
        }

        set({ activeOrders: growLine(get().activeOrders, existingItemIndex, newQuantity) });
      } else {
        const rowId = item.invoiceItemName || (get().activeOrders.some(row => row.uniqueId === uniqueId || row.reservationLineKey === uniqueId) ? uuidv4() : uniqueId);
        const newOrders = [
          ...get().activeOrders,
          // A brand-new cart line owns its identity from creation: the
          // server persists this key on the invoice row and we echo it back
          // on every later sync (see OrderItem.reservationLineKey).
          { ...item, uniqueId: rowId, reservationLineKey: item.reservationLineKey || rowId },
        ];
        set({ activeOrders: newOrders });
      }
    } catch (error) {
      if (error instanceof CartError) {
        set({ error: get().profileLoadError ?? error.message });
      } else {
        set({ error: get().profileLoadError ?? 'Failed to add item to cart' });
      }
    }
  },

  addConfiguredItems: async (parent: OrderItem, children: OrderItem[], replaceParentUniqueId?: string) => {
    try {
      if (!get().validateQuantity(parent.quantity)) {
        throw new CartError(`Quantity must be between ${MIN_QUANTITY} and ${MAX_QUANTITY}`);
      }
      const current = get().activeOrders;
      if (!replaceParentUniqueId) {
        const seat = parent.seatNo ?? (get().selectedOrderType === 'Dine In' ? get().activeSeat : 0);
        const mergeIndex = findMergeTarget(get(), { ...parent, seatNo: seat }, children);
        if (mergeIndex !== -1) {
          const newQuantity = Math.round((current[mergeIndex].quantity + parent.quantity) * 1000) / 1000;
          if (!get().validateQuantity(newQuantity)) {
            throw new CartError(`Cannot add item. Total quantity would exceed ${MAX_QUANTITY}`);
          }
          set({ activeOrders: growLine(current, mergeIndex, newQuantity) });
          return;
        }
      }
      let parentKey = parent.reservationLineKey || parent.uniqueId || uuidv4();
      let parentUniqueId = parent.uniqueId || parentKey;
      let parentInvoiceItemName = parent.invoiceItemName;
      let seatNo = parent.seatNo ?? (get().selectedOrderType === 'Dine In' ? get().activeSeat : 0);
      let courseOverride = parent.courseOverride;
      let heldState = {
        ury_held: parent.ury_held,
        fireAt: parent.fireAt,
        fireConfirmationPending: parent.fireConfirmationPending,
      };
      let oldChildren: OrderItem[] = [];
      let baseOrders = current;
      let insertAt = current.length;

      if (replaceParentUniqueId) {
        const oldIdx = current.findIndex((o) => o.uniqueId === replaceParentUniqueId);
        if (oldIdx !== -1) {
          insertAt = oldIdx;
          const oldParent = current[oldIdx];
          seatNo = oldParent.seatNo ?? seatNo;
          courseOverride = oldParent.courseOverride ?? courseOverride;
          const oldKey = oldParent.reservationLineKey || oldParent.uniqueId;
          parentKey = oldKey || parentKey;
          parentUniqueId = oldParent.uniqueId || parentKey;
          parentInvoiceItemName = oldParent.invoiceItemName ?? parentInvoiceItemName;
          heldState = {
            ury_held: oldParent.ury_held,
            fireAt: oldParent.fireAt,
            fireConfirmationPending: oldParent.fireConfirmationPending,
          };
          oldChildren = oldKey
            ? current.filter((o) => o.uniqueId !== replaceParentUniqueId && o.parentLineKey === oldKey)
            : [];
          baseOrders = current.filter(
            (o) => o.uniqueId !== replaceParentUniqueId && (!oldKey || o.parentLineKey !== oldKey)
          );
        }
      }

      const normalizedParent: OrderItem = {
        ...parent,
        seatNo,
        courseOverride,
        ...heldState,
        uniqueId: parentUniqueId,
        reservationLineKey: parentKey,
        ...(parentInvoiceItemName ? { invoiceItemName: parentInvoiceItemName } : {}),
        isModifier: false,
      };
      const remainingOldChildren = [...oldChildren];
      const normalizedChildren: OrderItem[] = children.map((child, idx) => {
        let matchedIdx = remainingOldChildren.findIndex(
          (prev) =>
            prev.item === child.item &&
            (prev.modifierGroup || '') === (child.modifierGroup || '') &&
            (prev.modifierOption || '') === (child.modifierOption || '')
        );
        if (matchedIdx === -1) {
          matchedIdx = remainingOldChildren.findIndex(
            (prev) => prev.item === child.item && (prev.lineRole || '') === (child.lineRole || '')
          );
        }
        const matchedPrev = matchedIdx !== -1 ? remainingOldChildren.splice(matchedIdx, 1)[0] : undefined;
        const childResKey =
          matchedPrev?.reservationLineKey ||
          child.reservationLineKey ||
          matchedPrev?.uniqueId ||
          child.uniqueId ||
          `${parentKey}-m-${idx + 1}-${uuidv4().slice(0, 6)}`;
        const childUniqueId = matchedPrev?.uniqueId || child.uniqueId || childResKey;
        const childInvoiceItemName = matchedPrev?.invoiceItemName ?? child.invoiceItemName;
        return {
          ...child,
          seatNo,
          courseOverride,
          ...heldState,
          uniqueId: childUniqueId,
          reservationLineKey: childResKey,
          ...(childInvoiceItemName ? { invoiceItemName: childInvoiceItemName } : {}),
          parentLineKey: parentKey,
          isModifier: true,
        };
      });

      const nextOrders = [...baseOrders];
      nextOrders.splice(Math.min(insertAt, nextOrders.length), 0, normalizedParent, ...normalizedChildren);
      set({ activeOrders: nextOrders });
    } catch (error) {
      if (error instanceof CartError) {
        set({ error: get().profileLoadError ?? error.message });
      } else {
        set({ error: get().profileLoadError ?? 'Failed to add configured item to cart' });
      }
    }
  },

  removeFromOrder: async (uniqueId: string) => {
    try {
      const current = get().activeOrders;
      const target = current.find((item) => item.uniqueId === uniqueId);
      const targetKey = target && !target.isModifier ? (target.reservationLineKey || target.uniqueId) : null;
      const newOrders = current.filter(
        (item) => item.uniqueId !== uniqueId && (!targetKey || item.parentLineKey !== targetKey)
      );
      set({ activeOrders: newOrders, pendingErrorCorrects: cartCorrections(get().pendingErrorCorrects,current,newOrders,get().originalSentItems) });
    } catch (error) {
      set({ error: get().profileLoadError ?? 'Failed to remove item from cart' });
    }
  },

  updateQuantity: async (uniqueId: string, quantity: number) => {
    try {
      if (!get().validateQuantity(quantity)) {
        throw new CartError(`Quantity must be between ${MIN_QUANTITY} and ${MAX_QUANTITY}`);
      }

      const current = get().activeOrders;
      const target = current.find((item) => item.uniqueId === uniqueId);
      const targetKey = target && !target.isModifier ? (target.reservationLineKey || target.uniqueId) : null;
      const ratio = target && target.quantity > 0 ? quantity / target.quantity : 1;

      const newOrders = current.map((item) => {
        if (item.uniqueId === uniqueId) {
          return { ...item, quantity };
        }
        if (targetKey && item.parentLineKey === targetKey) {
          const scaled = Math.max(1, Math.round(item.quantity * ratio * 1000) / 1000);
          return { ...item, quantity: Math.min(MAX_QUANTITY, scaled) };
        }
        return item;
      });
      set({ activeOrders: newOrders, pendingErrorCorrects: cartCorrections(get().pendingErrorCorrects,current,newOrders,get().originalSentItems) });
    } catch (error) {
      if (error instanceof CartError) {
        set({ error: get().profileLoadError ?? error.message });
      } else {
        set({ error: get().profileLoadError ?? 'Failed to update quantity' });
      }
    }
  },

  updateItemComment: (uniqueId: string, comment: string) => {
    const newOrders = get().activeOrders.map(item =>
      item.uniqueId === uniqueId ? { ...item, comment } : item
    );
    set({ activeOrders: newOrders });
  },

  setItemHeld: (uniqueId, held) => {
    if (navigator.onLine === false || !get().posProfile?.ury_enable_hold_fire) throw new Error(t('hold_fire.offline'));
    const items = get().activeOrders;
    const target = items.find(item => item.uniqueId === uniqueId);
    if (!target || target.invoiceItemName || target.parentLineKey) return;
    const key = target.reservationLineKey || uniqueId;
    set({ activeOrders: items.map(item =>
      !item.invoiceItemName && (item === target || item.parentLineKey === key)
        ? { ...item, ury_held: held ? 1 : 0 }
        : item
    ) });
  },

  clearOrder: async () => {
    try {
      set({ activeOrders: [], pendingErrorCorrects: cartCorrections(get().pendingErrorCorrects,get().activeOrders,[],get().originalSentItems) });
    } catch (error) {
      set({ error: get().profileLoadError ?? 'Failed to clear cart' });
    }
  },

  setSelectedCategory: (category) => set({ selectedCategory: category }),
  setSearchQuery: (query) => set({ searchQuery: query }),
  setSelectedCustomer: (customer) => set({ selectedCustomer: customer, customerSource: 'manual' }),
  applyAutoCustomer: () => {
    const { isUpdatingOrder, customerSource, selectedOrderType, posProfile } = get();
    if (isUpdatingOrder || customerSource !== 'auto') return;
    set({ selectedCustomer: resolveDefaultCustomer(selectedOrderType, posProfile) });
  },
  setSelectedTable: (table: string | null, room: string | null, doNotLoadOrder: boolean = false) => {
    if (doNotLoadOrder && table !== get().selectedTable) {
      ++tableLoadRequestId;
      set({ orderLoading: false });
    }
    set((state) => ({ selectedTable: table, selectedRoom: room, activeSeat: state.selectedTable === table ? state.activeSeat : 0 }));
    if (table ) {
      if (!doNotLoadOrder) 
        get().loadTableOrder(table);
    } else {
      get().clearTableOrder();
    }
    if (room) {
      get().fetchMenuItems();
    }
  },
  setSelectedOrderType: (type) => {
    const { fetchMenuItems, isUpdatingOrder, customerSource, posProfile } = get();

    // Re-resolve the default customer only while it is auto-set on a new order.
    // A manual pick, a customer loaded from an existing order, and any customer
    // on an order being updated are never touched. Aggregators resolve to null
    // (the aggregator flow owns its customer).
    const followDefault = !isUpdatingOrder && customerSource === 'auto';

    ++tableLoadRequestId;
    set({
      orderLoading: false,
      activeOrders: [],
      selectedOrderType: type,
      seatNames: {},
      loadedSeatNames: {},
      dirtySeatNames: {},
      activeSeat: 0,
      isUpdatingOrder: false,
      editCustomer: null,
      pendingErrorCorrects: [],
      orderId: null,
      ...(type !== 'Dine In' ? { selectedTable: null, selectedRoom: null } : {}),
      ...(followDefault ? { selectedCustomer: resolveDefaultCustomer(type, posProfile) } : {}),
    });
    
    if (type !== 'Aggregators') {
      fetchMenuItems();
    }
  },
  setQuickFilter: (filter) => set({ quickFilter: filter }),
  setSelectedItem: (item) => set({ selectedItem: item }),
  setSelectedAggregator: (aggregator) => set({ selectedAggregator: aggregator }),
  setOrderComment: (comment: string) => set({ orderComment: comment }),
  loadOfflineSeatNames: (names) => {
    ++tableLoadRequestId;
    const loadedSeatNames = Object.fromEntries(Object.entries(names).map(([seat, name]) => [seat, name.trim()]));
    set({ orderLoading: false, seatNames: loadedSeatNames, loadedSeatNames, dirtySeatNames: {} });
  },
  setSeatName: (seat, name) => set((state) => {
    const dirtySeatNames = { ...state.dirtySeatNames };
    const normalized = name.trim();
    if (normalized === (state.loadedSeatNames[seat] ?? '')) delete dirtySeatNames[seat];
    else dirtySeatNames[seat] = normalized;
    return { seatNames: { ...state.seatNames, [seat]: name }, dirtySeatNames };
  }),
  setGuestLabel: (label: string) => set({ guestLabel: label }),
  setNoOfPax: (pax: number) => set({ noOfPax: normalizeCovers(pax) }),
  setShowVoluntaryClosing: (show: boolean) => set({ showVoluntaryClosing: show }),

  processPayment: async (paymentMode: string, amount: number) => {
    try {
      const { cartId, selectedCustomer, selectedOrderType } = get();
      
      const order: Order = {
        id: uuidv4(),
        cartId: cartId!,
        customerId: selectedCustomer?.id,
        paymentModeId: paymentMode,
        paymentMode,
        orderType: selectedOrderType,
        status: 'paid',
        totalAmount: amount,
        paidAmount: amount,
        createdAt: new Date().toISOString(),
        updatedAt: new Date().toISOString()
      };

      const newOrders = [...get().orders, order];
      set({ orders: newOrders });
      
      await get().clearOrder();
    } catch (error) {
      set({ error: get().profileLoadError ?? (error as Error).message });
    }
  },

  updateOrderStatus: async (orderId: string, status: Order['status']) => {
    try {
      const newOrders = get().orders.map(order => 
        order.id === orderId 
          ? { ...order, status, updatedAt: new Date().toISOString() }
          : order
      );
      set({ orders: newOrders });
    } catch (error) {
      set({ error: get().profileLoadError ?? (error as Error).message });
    }
  },

  fetchCustomerGroups: async () => {
    const owner = getSessionUser();
    const key = ownedSessionKey('customerGroups');
    const cached = key && sessionStorage.getItem(key);
    if (cached) {
      set({ customerGroups: JSON.parse(cached) });
      return;
    }
    const groups = await getCustomerGroups();
    const names = groups.map((g: any) => g.name);
    if (owner !== getSessionUser()) return;
    set({ customerGroups: names });
    if (key) sessionStorage.setItem(key, JSON.stringify(names));
  },

  fetchTerritories: async () => {
    const owner = getSessionUser();
    const key = ownedSessionKey('territories');
    const cached = key && sessionStorage.getItem(key);
    if (cached) {
      set({ territories: JSON.parse(cached) });
      return;
    }
    const terrs = await getCustomerTerritories();
    const names = terrs.map((t: any) => t.name);
    if (owner !== getSessionUser()) return;
    set({ territories: names });
    if (key) sessionStorage.setItem(key, JSON.stringify(names));
  },

  getCartTotals: (): CartTotals => {
    const items = get().activeOrders;
    const itemCount = items.reduce((sum, item) => sum + item.quantity, 0);
    
    const subtotal = items.reduce((sum, item) => {
      const itemPrice = calculateItemPrice(item);
      return sum + (itemPrice * item.quantity);
    }, 0);

    const tax = items.reduce((sum, item) => {
      const itemPrice = calculateItemPrice(item);
      const taxRate = item.tax_rate || 0;
      return sum + (itemPrice * item.quantity * (taxRate / 100));
    }, 0);

    return {
      subtotal,
      tax,
      total: subtotal + tax,
      itemCount
    };
  },

  itemExistsInCart: (uniqueId: string): boolean => {
    return get().activeOrders.some(item => item.uniqueId === uniqueId);
  },

  validateQuantity: (quantity: number): boolean => {
    return !isNaN(quantity) && quantity >= MIN_QUANTITY && quantity <= MAX_QUANTITY;
  },

  getItemPrice: (item: OrderItem): number => {
    return calculateItemPrice(item);
  },

  getItemQuantityFromCart: (item: MenuItem): number => {
    const uniqueId = generateUniqueId(item as OrderItem);
    const cartItem = get().activeOrders.find(orderItem => orderItem.uniqueId === uniqueId);
    return cartItem?.quantity || 0;
  },

  loadTableOrder: async (table: string, throwOnError = false) => {
    const requestId = ++tableLoadRequestId;
    const read = beginOpenTableRead(getSessionUser());
    const stale = () => requestId !== tableLoadRequestId || (read ? !openTableReadCurrent(read, getSessionUser()) : !!getSessionUser());
    try {
      set({ orderLoading: true, error: get().profileLoadError });
      const response = await getTableOrder(table, true);
      if (stale()) return;
      const order = response.message;
      const loadedSeatNames = parseSeatNames(order?.custom_seat_names);
      if (order && order.name && order.items && order.items.length > 0) {
        const orderItems: OrderItem[] = order.items.map(item => {
          const orderItem = {
            id: item.item_code,
            name: item.item_name,
            price: item.rate,
            quantity: item.qty,
            amount: item.amount,
            image: item.image || null,
            item: item.item_code,
            item_name: item.item_name,
            item_image: null,
            course: item.custom_course || '',
            seatNo: item.custom_seat_no || 0,
            courseOverride: item.custom_course || undefined,
            invoiceItemName: item.name,
            ury_held: item.ury_held || 0,
            fireAt: item.fire_at,
            fireConfirmationPending: !!item.fire_confirmation_pending,
            description: item.description || '',
            special_dish: 0 as 0 | 1,
            tax_rate: 0,
            comment: item.comment || '',
            parentLineKey: item.custom_parent_line_key || null,
            lineRole: item.custom_line_role || 'Standard',
            isModifier: Number(item.custom_is_modifier || 0) === 1,
            modifierPrefix: item.custom_modifier_prefix || null,
            modifierGroup: item.custom_modifier_group || null,
            modifierOption: item.custom_modifier_option || null,
            selectedModifiers: parseJsonArray<SelectedModifier>(item.custom_modifiers_json),
            bundleOverrides: parseJsonArray<BundleOverride>(item.custom_bundle_overrides_json),
            inheritParentRouting: item.custom_inherit_parent_routing !== 0,
            hideUnpricedOnReceipt: Number(item.custom_hide_unpriced_on_receipt || 0) === 1,
            uom: item.uom,
            stock_uom: item.stock_uom,
            discount_percentage: item.discount_percentage,
            discount_amount: item.discount_amount,
            custom_price_overridden: item.custom_price_overridden,
            custom_is_complimentary: item.custom_is_complimentary,
            custom_is_open_item: item.custom_is_open_item,
            custom_kitchen_anchor: item.custom_kitchen_anchor,
            is_free_item: item.is_free_item,
          };
          const uniqueId = item.name || generateUniqueId(orderItem as OrderItem);
          return {
            ...orderItem,
            uniqueId,
            // Prefer the key the server already persisted for this row, so
            // the identity survives the round trip byte-for-byte. Only a
            // legacy row saved before the key was persisted falls back to
            // the locally regenerated uniqueId (the server then adopts it —
            // see ury_order.py::_backfill_previous_line_keys).
            reservationLineKey: item.reservation_line_key || uniqueId,
          } as OrderItem;
        });

        if (read && order.ury_client_order_id) {
          rememberOpenTableCheck(read.user, {
            table, clientOrderId: order.ury_client_order_id, invoice: order.name,
            grandTotal: order.grand_total, customer: order.customer, orderType: order.order_type,
            noOfPax: order.no_of_pax, room: order.custom_restaurant_room,
          });
        }
        set({
          tableOrder: response,
          activeOrders: orderItems,
          selectedCustomer: order.customer ? {
            id: order.customer,
            name: order.customer_name,
            phone: order.mobile_number,
          } : null,
          customerSource: 'order',
          isUpdatingOrder: true,
          pendingErrorCorrects: get().orderId === order.name ? get().pendingErrorCorrects : [],
          orderId: order.name,
          originalSentItems: order.items.map((item) => ({
            invoice_item_name: item.name,
            item_code: item.item_code,
            item_name: item.item_name,
            reservation_line_key: item.reservation_line_key || '',
            qty: Number(item.qty || 0),
            rate: Number(item.rate || 0),
            comment: item.comment || '',
            ury_held: Number(item.ury_held || 0),
          })),
          noOfPax: checkCovers(order),
          lastModifiedTime: order.modified || null,
          orderComment: order.custom_comments || '',
          seatNames: loadedSeatNames,
          loadedSeatNames,
          dirtySeatNames: {},
          guestLabel: order.custom_guest_label || '',
        });
      } else {
        const state = get();
        if (read && !order?.name) forgetOpenTableCheck(read.user, table);
        const orderCustomer = order && order.customer ? {
          id: order.customer,
          name: order.customer_name || order.customer,
          phone: order.mobile_number || '',
        } : null;
        // Entering an empty table: a saved (empty) order keeps its own customer, otherwise
        // preselect the default for the current order type (entering a table always reset
        // the customer before, so a previous table's pick never carries over).
        set({
          tableOrder: order ? response : null,
          activeOrders: [],
          ...(orderCustomer
            ? { selectedCustomer: orderCustomer, customerSource: 'order' as CustomerSource }
            : {
                selectedCustomer: resolveDefaultCustomer(state.selectedOrderType, state.posProfile),
                customerSource: 'auto' as CustomerSource,
              }),
          isUpdatingOrder: false,
          pendingErrorCorrects: get().orderId === (order?.name || null) ? get().pendingErrorCorrects : [],
          orderId: order?.name || null,
          noOfPax: checkCovers(order),
          lastModifiedTime: order?.modified || null,
          orderComment: order?.custom_comments || '',
          seatNames: loadedSeatNames,
          loadedSeatNames,
          dirtySeatNames: {},
          guestLabel: order?.custom_guest_label || '',
        });
      }
    } catch (error) {
      if (stale()) return;
      const down = isLinkDown(error) && offlineCaptureEnabled(get().posProfile);
      set({
        error: get().profileLoadError ?? (down ? null : 'Failed to load table order'),
        tableOrder: null,
        activeOrders: [],
        selectedCustomer: null,
        customerSource: 'auto',
        isUpdatingOrder: false,
        editCustomer: null,
        pendingErrorCorrects: [],
        orderId: null,
        noOfPax: 1,
        lastModifiedTime: null,
        orderComment: '',
        seatNames: {},
        loadedSeatNames: {},
        dirtySeatNames: {},
        guestLabel: '',
      });
      if (throwOnError && !down) throw error;
    } finally {
      if (requestId === tableLoadRequestId) set({ orderLoading: false });
    }
  },

  clearTableOrder: () => {
    const { selectedOrderType, posProfile } = get();
    ++tableLoadRequestId;
    set({
      orderLoading: false,
      tableOrder: null,
      activeOrders: [],
      selectedCustomer: resolveDefaultCustomer(selectedOrderType, posProfile),
      customerSource: 'auto',
      isUpdatingOrder: false,
      editCustomer: null,
      pendingErrorCorrects: [],
      orderId: null,
      noOfPax: 1,
      lastModifiedTime: null,
      orderComment: '',
      seatNames: {},
      loadedSeatNames: {},
      dirtySeatNames: {},
      guestLabel: '',
    });
  },

  setOrderForUpdate: (orderId, customer, modified, originalItems, loadedOrder) => {
    const requestId = ++tableLoadRequestId;
    set({
      orderLoading: false,
      editCustomer: orderId && customer ? { invoice: orderId, customer } : null,
      lastModifiedTime: modified ?? null,
      pendingErrorCorrects: get().orderId === orderId ? get().pendingErrorCorrects : [],
      isUpdatingOrder: orderId !== null,
      orderId,
      originalSentItems: originalItems ?? [],
      tableOrder: loadedOrder ?? null,
      ...(loadedOrder?.message && {
        orderComment: loadedOrder.message.custom_comments || '',
        noOfPax: checkCovers(loadedOrder.message),
      }),
      seatNames: {},
      loadedSeatNames: {},
      dirtySeatNames: {},
    });
    if (orderId && get().selectedOrderType === 'Dine In') {
      const user = getSessionUser();
      void getCheckSeatNames(orderId).then((names) => {
        if (requestId === tableLoadRequestId && get().orderId === orderId && getSessionUser() === user) {
          set((state) => ({
            loadedSeatNames: names,
            seatNames: { ...names, ...state.seatNames },
            dirtySeatNames: Object.fromEntries(Object.entries(state.seatNames)
              .filter(([seat, name]) => name.trim() !== (names[Number(seat)] ?? ''))
              .map(([seat, name]) => [seat, name.trim()])),
          }));
        }
      }).catch(() => { /* Offline edits submit only the seats entered locally. */ });
    }
  },

  resetOrderState: () => {
    const { fetchMenuItems, posProfile } = get();
    
    ++tableLoadRequestId;
    set({
      selectedCustomer: resolveDefaultCustomer(DEFAULT_ORDER_TYPE, posProfile),
      customerSource: 'auto',
      selectedTable: null,
      selectedRoom: null,
      selectedAggregator: null,
      isUpdatingOrder: false,
      editCustomer: null,
      pendingErrorCorrects: [],
      orderId: null,
      originalSentItems: [],
      activeOrders: [],
      selectedItem: null,
      orderLoading: false,
      menuItems: [],
      error: get().profileLoadError,
      selectedOrderType: DEFAULT_ORDER_TYPE,
      orderComment: '',
      seatNames: {},
      loadedSeatNames: {},
      dirtySeatNames: {},
      guestLabel: '',
      noOfPax: 1,
      lastModifiedTime: null,
    });

    fetchMenuItems();
  },

  isMenuInteractionDisabled: () => {
    const state = get();
    return state.menuLoading || state.profileLoading;
  },

  isOrderInteractionDisabled: () => {
    const state = get();
    return state.orderLoading;
  }
}));

// Emptied, sent or replaced by a saved bill: the next order is another order.
usePOSStore.subscribe(({ activeOrders, isUpdatingOrder, orderId }) => {
  if (!activeOrders.length || (isUpdatingOrder && orderId)) forgetUnsentOrder();
});

onProfilePairing(update => {
  const { posProfile, lastConfirmedOutlet, latestShift } = usePOSStore.getState();
  const owner = lastConfirmedOutlet?.owner;
  const retained = update(posProfile, owner);
  const shiftProfile = latestShift?.profile === posProfile ? retained : update(latestShift?.profile ?? null, owner);
  if (retained !== posProfile || (latestShift && shiftProfile !== latestShift.profile)) {
    usePOSStore.setState({
      posProfile: retained,
      ...(latestShift && shiftProfile ? { latestShift: { ...latestShift, profile: shiftProfile } } : {}),
    });
  }
});
