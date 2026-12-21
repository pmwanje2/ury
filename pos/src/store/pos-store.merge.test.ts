import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { renderHook } from '@testing-library/react';
import { IDBFactory } from 'fake-indexeddb';
import { call } from '@ury/core';
import { usePOSStore, type OrderItem } from './pos-store';
import { cashierOutbox } from '../offline/cashier';
import { useOutbox } from '../offline/use-outbox';

// Round-aware item consolidation (SAP CCO `aggregateItems` / Oracle Simphony):
// unfired lines merge on the full merge key, and a matching sent line grows in
// place so the kitchen engine fires only the +delta for its stable line key.

vi.mock('@ury/core', async (original) => ({ ...await original<object>(), call: { get: vi.fn(), post: vi.fn() } }));

type Mode = 'Consolidate Matching Lines' | 'Unfired Only' | 'Separate Per Round';

const menuJuice = (extra: Partial<OrderItem> = {}) => ({
  id: 'WJ', item: 'WJ', name: 'Watermelon juice', item_name: 'Watermelon juice', image: null,
  price: 8000, quantity: 1, course: 'Drinks', promo_rate: null, ...extra,
}) as unknown as OrderItem;

const menuCola = (extra: Partial<OrderItem> = {}) => ({
  id: 'COLA', item: 'COLA', name: 'Cola', item_name: 'Cola', image: null,
  price: 5000, quantity: 1, course: 'Drinks', promo_rate: null, ...extra,
}) as unknown as OrderItem;

// A row exactly as loadTableOrder / editOrder hydrate it from POS Invoice Item.
const sentRow = (name: string, key: string, base: OrderItem, quantity: number, extra: Record<string, unknown> = {}) => ({
  ...base, quantity, uniqueId: name, invoiceItemName: name, reservationLineKey: key,
  courseOverride: base.course, seatNo: 0, comment: '', ury_held: 0, fireAt: null,
  lineRole: 'Standard', isModifier: false, selectedModifiers: [], bundleOverrides: [], ...extra,
}) as unknown as OrderItem;

const sentRecord = (row: OrderItem) => ({
  invoice_item_name: row.invoiceItemName!, item_code: row.id, item_name: row.name,
  reservation_line_key: row.reservationLineKey!, qty: row.quantity, rate: row.price,
  comment: row.comment || '', ury_held: Number(row.ury_held || 0),
});

function seed(rows: OrderItem[], mode?: Mode, sent: OrderItem[] = rows.filter((row) => row.invoiceItemName)) {
  usePOSStore.setState({
    activeOrders: rows,
    originalSentItems: sent.map(sentRecord),
    pendingErrorCorrects: [],
    orderId: sent.length ? 'INV-1' : null,
    isUpdatingOrder: sent.length > 0,
    selectedOrderType: 'Dine In',
    activeSeat: 0,
    error: null,
    profileLoadError: null,
    posProfile: { name: 'POS A', ...(mode ? { item_consolidation_mode: mode } : {}) } as never,
  });
}

const rows = () => usePOSStore.getState().activeOrders;
const add = (item: OrderItem) => usePOSStore.getState().addToOrder(item);

beforeEach(() => {
  vi.stubGlobal('indexedDB', new IDBFactory());
  vi.spyOn(navigator, 'onLine', 'get').mockReturnValue(true);
  vi.mocked(call.get).mockReset();
  seed([]);
});
afterEach(() => {
  usePOSStore.setState(usePOSStore.getInitialState(), true);
  sessionStorage.clear();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

describe('unfired consolidation (priority 1)', () => {
  it('keeps a kitchen note on its own line and merges the next plain tap into the plain line', async () => {
    await add(menuJuice());
    await add(menuJuice({ comment: 'No ice' }));
    await add(menuJuice());
    expect(rows().map((row) => [row.comment || '', row.quantity])).toEqual([['', 2], ['No ice', 1]]);
  });

  it('merges two identical configured items and scales their modifier children', async () => {
    const steak = (key: string, option = 'RARE') => ({
      id: 'STEAK', item: 'STEAK', name: 'Steak', item_name: 'Steak', image: null, price: 45000, quantity: 1,
      course: 'Mains', uniqueId: key, reservationLineKey: key, isModifier: false, lineRole: 'Standard',
      selectedModifiers: [{ group: 'Doneness', option_code: option, label: option }],
    }) as unknown as OrderItem;
    const pepper = (parentKey: string) => ({
      id: 'PEPPER', item: 'PEPPER', name: 'Pepper sauce', item_name: 'Pepper sauce', image: null, price: 2000,
      quantity: 1, course: 'Mains', isModifier: true, lineRole: 'Modifier', modifierGroup: 'Sauce',
      modifierOption: 'PEPPER', parentLineKey: parentKey,
    }) as unknown as OrderItem;

    await usePOSStore.getState().addConfiguredItems(steak('P1'), [pepper('P1')]);
    await usePOSStore.getState().addConfiguredItems(steak('P2'), [pepper('P2')]);
    expect(rows().map((row) => [row.name, row.quantity, row.isModifier])).toEqual([
      ['Steak', 2, false], ['Pepper sauce', 2, true],
    ]);
    expect(rows()[1].parentLineKey).toBe(rows()[0].reservationLineKey);

    await usePOSStore.getState().addConfiguredItems(steak('P3', 'WELL'), [pepper('P3')]);
    expect(rows().filter((row) => !row.isModifier).map((row) => row.quantity)).toEqual([2, 1]);
  });

  it('rounds a fractional merge to 3 decimals instead of accumulating float drift', async () => {
    await add(menuJuice({ quantity: 0.1 }));
    await add(menuJuice({ quantity: 0.2 }));
    expect(rows().map((row) => row.quantity)).toEqual([0.3]);

    const soup = (key: string, quantity: number) => ({
      id: 'SOUP', item: 'SOUP', name: 'Soup', item_name: 'Soup', image: null, price: 3000, quantity,
      course: 'Starters', uniqueId: key, reservationLineKey: key, isModifier: false, lineRole: 'Standard',
    }) as unknown as OrderItem;
    await usePOSStore.getState().addConfiguredItems(soup('S1', 0.1), []);
    await usePOSStore.getState().addConfiguredItems(soup('S2', 0.2), []);
    expect(rows().map((row) => [row.id, row.quantity])).toEqual([['WJ', 0.3], ['SOUP', 0.3]]);
  });

  it('never merges hydrated invoice rows into each other (editOrder replays them one by one)', async () => {
    await add(sentRow('ROW-1', 'K1', menuJuice(), 2));
    await add(sentRow('ROW-2', 'K2', menuJuice(), 1));
    expect(rows().map((row) => [row.invoiceItemName, row.quantity])).toEqual([['ROW-1', 2], ['ROW-2', 1]]);
  });
});

describe('post-KOT round consolidation (priority 2)', () => {
  it('grows the matching sent line in place instead of creating a duplicate row', async () => {
    seed([sentRow('ROW-1', 'K1', menuJuice(), 2)]);
    await add(menuJuice());
    expect(rows()).toHaveLength(1);
    expect(rows()[0]).toMatchObject({ quantity: 3, invoiceItemName: 'ROW-1', reservationLineKey: 'K1', uniqueId: 'ROW-1' });
    expect(usePOSStore.getState().originalSentItems[0].qty).toBe(2);
  });

  it('grows a sent configured line and its modifier children together', async () => {
    const parent = sentRow('ROW-P', 'KP', {
      id: 'STEAK', item: 'STEAK', name: 'Steak', item_name: 'Steak', image: null, price: 45000, quantity: 1, course: 'Mains',
    } as unknown as OrderItem, 1, { selectedModifiers: [{ group: 'Doneness', option_code: 'RARE', label: 'Rare' }] });
    const child = sentRow('ROW-C', 'KC', {
      id: 'PEPPER', item: 'PEPPER', name: 'Pepper sauce', item_name: 'Pepper sauce', image: null, price: 2000, quantity: 1, course: 'Mains',
    } as unknown as OrderItem, 1, { isModifier: true, lineRole: 'Modifier', modifierGroup: 'Sauce', modifierOption: 'PEPPER', parentLineKey: 'KP' });
    seed([parent, child]);

    await usePOSStore.getState().addConfiguredItems(
      { id: 'STEAK', item: 'STEAK', name: 'Steak', item_name: 'Steak', image: null, price: 45000, quantity: 1, course: 'Mains',
        uniqueId: 'NEW', reservationLineKey: 'NEW', isModifier: false, lineRole: 'Standard',
        selectedModifiers: [{ group: 'Doneness', option_code: 'RARE', label: 'Rare' }] } as unknown as OrderItem,
      [{ id: 'PEPPER', item: 'PEPPER', name: 'Pepper sauce', item_name: 'Pepper sauce', image: null, price: 2000, quantity: 1,
        course: 'Mains', isModifier: true, lineRole: 'Modifier', modifierGroup: 'Sauce', modifierOption: 'PEPPER',
        parentLineKey: 'NEW' } as unknown as OrderItem],
    );
    expect(rows().map((row) => [row.invoiceItemName, row.reservationLineKey, row.quantity])).toEqual([
      ['ROW-P', 'KP', 2], ['ROW-C', 'KC', 2],
    ]);
  });

  it('hydrates authoritative line state from the table order and gates merges on it', async () => {
    vi.mocked(call.get).mockResolvedValue({ message: { name: 'INV-1', customer: 'Walk-in', items: [
      { name: 'ROW-1', item_code: 'WJ', item_name: 'Watermelon juice', qty: 2, rate: 8000, uom: 'Glass', stock_uom: 'Glass',
        custom_course: 'Drinks', reservation_line_key: 'K1', comment: '', discount_percentage: 0, discount_amount: 0 },
      { name: 'ROW-2', item_code: 'COLA', item_name: 'Cola', qty: 1, rate: 5000, uom: 'Bottle', stock_uom: 'Bottle',
        custom_course: 'Drinks', reservation_line_key: 'K2', comment: '', discount_percentage: 10, discount_amount: 500,
        custom_price_overridden: 1, custom_is_complimentary: 1, custom_is_open_item: 1, is_free_item: 1,
        custom_kitchen_anchor: 'ROW-A' },
    ] } });
    await usePOSStore.getState().loadTableOrder('T-1');
    expect(rows()[1]).toMatchObject({
      uom: 'Bottle', stock_uom: 'Bottle', discount_percentage: 10, discount_amount: 500, custom_price_overridden: 1,
      custom_is_complimentary: 1, custom_is_open_item: 1, is_free_item: 1, custom_kitchen_anchor: 'ROW-A',
    });

    await add(menuJuice());
    await add(menuCola());
    expect(rows().map((row) => [row.id, row.invoiceItemName ?? null, row.quantity])).toEqual([
      ['WJ', 'ROW-1', 3], ['COLA', 'ROW-2', 1], ['COLA', null, 1],
    ]);
  });

  it.each([
    ['line discount percentage', { discount_percentage: 10 }],
    ['line discount amount', { discount_amount: 500 }],
    ['price override', { custom_price_overridden: 1 }],
    ['complimentary', { custom_is_complimentary: 1 }],
    ['open item', { custom_is_open_item: 1 }],
    ['pricing-rule free item', { is_free_item: 1 }],
    ['shared split kitchen line', { custom_kitchen_anchor: 'ROW-A' }],
    ['held line', { ury_held: 1 }],
    ['serving-period price change', { price: 6000 }],
  ])('starts a new line instead of merging into a sent %s', async (_label, extra) => {
    seed([sentRow('ROW-1', 'K1', menuJuice(), 2, extra), sentRow('ROW-2', 'K2', menuCola(), 1)]);
    await add(menuJuice());
    await add(menuCola());
    expect(rows().map((row) => [row.id, row.invoiceItemName ?? null, row.quantity])).toEqual([
      ['WJ', 'ROW-1', 2], ['COLA', 'ROW-2', 2], ['WJ', null, 1],
    ]);
  });

  it('never grows a sent line that carries a scheduled fire time, but still merges the unfired round', async () => {
    const fireAt = '2026-12-21 20:00:00';
    seed([sentRow('ROW-1', 'K1', menuJuice(), 2, { fireAt })]);
    await add(menuJuice({ fireAt }));
    expect(rows().map((row) => [row.invoiceItemName ?? null, row.quantity])).toEqual([['ROW-1', 2], [null, 1]]);

    await add(menuJuice({ fireAt }));
    expect(rows().map((row) => [row.invoiceItemName ?? null, row.quantity])).toEqual([['ROW-1', 2], [null, 2]]);

    usePOSStore.setState({ activeOrders: [sentRow('ROW-1', 'K1', menuJuice(), 2, { fireAt })] });
    await usePOSStore.getState().addConfiguredItems(menuJuice({ fireAt, uniqueId: 'NEW', reservationLineKey: 'NEW' }), []);
    expect(rows().map((row) => [row.invoiceItemName ?? null, row.quantity])).toEqual([['ROW-1', 2], [null, 1]]);
  });

  it('records a free pre-send error correct when delta units come back off a sent line', async () => {
    seed([sentRow('ROW-1', 'K1', menuJuice(), 2)]);
    await add(menuJuice());
    await add(menuJuice());
    await usePOSStore.getState().updateQuantity('ROW-1', 3);
    expect(rows()[0].quantity).toBe(3);
    expect(usePOSStore.getState().pendingErrorCorrects).toEqual([{ item_code: 'WJ', qty: 1, rate: 8000 }]);

    await usePOSStore.getState().updateQuantity('ROW-1', 2);
    expect(usePOSStore.getState().pendingErrorCorrects).toEqual([
      { item_code: 'WJ', qty: 1, rate: 8000 }, { item_code: 'WJ', qty: 1, rate: 8000 },
    ]);

    // Below the sent floor is a void (Manager PIN + reason), never an error correct.
    await usePOSStore.getState().updateQuantity('ROW-1', 1);
    expect(usePOSStore.getState().pendingErrorCorrects).toHaveLength(2);
  });
});

describe('offline append=1 safety', () => {
  it('never mutates a sent row offline and merges offline taps into one unsent row', async () => {
    seed([sentRow('ROW-1', 'K1', menuJuice(), 2)]);
    await add(menuJuice());
    expect(rows()[0].quantity).toBe(3);

    vi.spyOn(navigator, 'onLine', 'get').mockReturnValue(false);
    await add(menuJuice());
    await add(menuJuice());
    expect(rows().map((row) => [row.invoiceItemName ?? null, row.quantity])).toEqual([['ROW-1', 3], [null, 2]]);
    expect(rows()[1].reservationLineKey).not.toBe('K1');
  });

  // The browser still reports onLine while the gateway is down, or while a
  // provisional (offline-admitted) session waits to be verified. The outbox
  // is offline either way, so the next send is an append=1 capture.
  it.each([
    ['the gateway is unreachable', false],
    ['the session is provisional', true],
  ] as const)('never grows a sent row while the outbox is offline because %s', async (_label, provisional) => {
    seed([sentRow('ROW-1', 'K1', menuJuice(), 2)]);
    const profile = usePOSStore.getState().posProfile!;
    const user = { name: 'cashier@example.test', roles: ['Cashier'], ...(provisional ? { provisional: true } : {}) };
    if (!provisional) cashierOutbox(profile as never, user).reachable = false;
    const { result } = renderHook(() => useOutbox(profile as never, user));
    expect(navigator.onLine).toBe(true);
    expect(result.current.offline).toBe(true);

    await add(menuJuice());
    expect(rows().map((row) => [row.invoiceItemName ?? null, row.quantity])).toEqual([['ROW-1', 2], [null, 1]]);
    expect(rows()[1].reservationLineKey).not.toBe('K1');

    usePOSStore.setState({ activeOrders: [sentRow('ROW-1', 'K1', menuJuice(), 2)] });
    await usePOSStore.getState().addConfiguredItems(menuJuice({ uniqueId: 'NEW', reservationLineKey: 'NEW' }), []);
    expect(rows().map((row) => [row.invoiceItemName ?? null, row.quantity])).toEqual([['ROW-1', 2], [null, 1]]);
    expect(rows()[1].reservationLineKey).not.toBe('K1');
  });
});

describe('venue consolidation mode', () => {
  it('Unfired Only merges within the round but keeps each round on its own row', async () => {
    seed([sentRow('ROW-1', 'K1', menuJuice(), 2)], 'Unfired Only');
    await add(menuJuice());
    await add(menuJuice({ comment: 'No ice' }));
    await add(menuJuice());
    expect(rows().map((row) => [row.invoiceItemName ?? null, row.comment || '', row.quantity])).toEqual([
      ['ROW-1', '', 2], [null, '', 2], [null, 'No ice', 1],
    ]);
  });

  it('Separate Per Round preserves a separate line for every tap', async () => {
    seed([sentRow('ROW-1', 'K1', menuJuice(), 2)], 'Separate Per Round');
    await add(menuJuice());
    await add(menuJuice());
    expect(rows().map((row) => [row.invoiceItemName ?? null, row.quantity])).toEqual([['ROW-1', 2], [null, 1], [null, 1]]);
    expect(new Set(rows().map((row) => row.uniqueId)).size).toBe(3);
  });
});
