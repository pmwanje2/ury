import { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { within } from '@testing-library/react';
import { HoldFireControls } from '../src/components/HoldFireControls';
import { call } from '@ury/core';
import { usePOSStore } from '../src/store/pos-store';
import useTableOrderContext from '../src/captain/hooks/useTableOrderContext';

const order = (quantity: number) => ({
  name: 'POS-INV-1',
  customer: 'Walk In',
  customer_name: 'Walk In',
  mobile_number: '',
  order_type: 'Dine In',
  grand_total: 100 * quantity,
  no_of_pax: 1,
  custom_restaurant_room: 'Dining',
  items: [{
    name: 'ROW-1',
    item_code: 'FOOD',
    item_name: 'Soup',
    qty: quantity,
    amount: 100 * quantity,
    rate: 100,
  }],
});

const context = {
  table: { name: 'T-05', branch: 'Branch A', restaurant_room: 'Dining' },
  order: order(2),
  assignment: { waiter: 'waiter@example.com', is_mine: true },
  permissions: { view: true },
};

let container: HTMLDivElement;
let root: Root;
let reloadOrder: (() => Promise<void>) | undefined;

function Probe({ table = "T-05" }: { table?: string }) {
  const result = useTableOrderContext(table);
  const activeOrders = usePOSStore((state) => state.activeOrders);
  reloadOrder = result.reloadOrder;
  return (
    <output data-testid="reload-state">
      {JSON.stringify({
        ready: result.isOrderReady,
        loading: result.isContextLoading,
        edited: result.hasEditedDetails,
        quantity: activeOrders[0]?.quantity ?? null,
        reductions: result.reductionPendingLines.map((line) => line.delta),
      })}
    </output>
  );
}

function state() {
  return JSON.parse(container.querySelector('[data-testid="reload-state"]')!.textContent!);
}

beforeEach(() => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
  document.cookie = 'user_id=waiter%40example.com';
  usePOSStore.setState({
    selectedOrderType: "Take Away",
    activeOrders: [],
    orderLoading: false,
    selectedTable: null,
    selectedRoom: null,
    tableOrder: null,
    posProfile: null,
  });
  container = document.createElement('div');
  document.body.appendChild(container);
  root = createRoot(container);
});

afterEach(async () => {
  await act(async () => root.unmount());
  container.remove();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  usePOSStore.getState().clearTableOrder();
  usePOSStore.setState({ orderLoading: false, activeOrders: [] });
  sessionStorage.clear();
  document.cookie = 'user_id=; Max-Age=0';
});

describe('useTableOrderContext reloadOrder', () => {
  it('loads the current table order and recaptures its baseline after a split', async () => {
    const orderResponses = [order(2), order(1)];
    const get = vi.spyOn(call, 'get').mockImplementation(async (method: string) => {
      if (method === 'ury.ury.doctype.ury_order.ury_order.get_table_order_context') {
        return { message: context } as never;
      }
      if (method === 'ury.ury.doctype.ury_order.ury_order.get_order_invoice') {
        return { message: orderResponses.shift() } as never;
      }
      throw new Error(`Unexpected HTTP method: ${method}`);
    });

    await act(async () => root.render(<Probe />));
    await vi.waitFor(() => expect(state()).toMatchObject({ ready: true, quantity: 2 }));

    expect(usePOSStore.getState().selectedOrderType).toBe("Dine In");

    await act(async () => {
      await reloadOrder!();
    });

    await vi.waitFor(() => expect(state()).toMatchObject({ ready: true, quantity: 1, reductions: [] }));
    expect(get.mock.calls.filter(([method]) => method === 'ury.ury.doctype.ury_order.ury_order.get_order_invoice')).toHaveLength(2);
  });

  it('keeps the saved check clean after Fire Now confirms a held line', async () => {
    const saved = order(2);
    const held = { ...saved, items: [{ ...saved.items[0], ury_held: 1 }] };
    vi.spyOn(call, 'get').mockImplementation(async (method: string) => {
      if (method.endsWith('.get_table_order_context')) return { message: context } as never;
      if (method.endsWith('.get_order_invoice')) return { message: held } as never;
      throw new Error(`Unexpected HTTP method: ${method}`);
    });
    const post = vi.spyOn(call, 'post').mockResolvedValue({ message: saved } as never);
    usePOSStore.setState({ posProfile: { ury_enable_hold_fire: 1 } as NonNullable<ReturnType<typeof usePOSStore.getState>['posProfile']> });
    await act(async () => root.render(<><Probe /><HoldFireControls lineId="ROW-1" /></>));

    expect(state()).toMatchObject({ ready: true, edited: false });
    await act(async () => within(container).getByRole('button', { name: /fire now/i }).click());
    expect(post).toHaveBeenCalledWith(expect.stringMatching(/\.fire_items$/), expect.objectContaining({ line: 'ROW-1' }));
    expect(usePOSStore.getState().originalSentItems[0].ury_held).toBe(0);
    expect(state().edited).toBe(false);

    await act(async () => usePOSStore.getState().updateItemComment('ROW-1', 'No salt'));
    expect(state().edited).toBe(true);
  });

  it('finishes context loading for a missing table', async () => {
    await act(async () => root.render(<Probe table="" />));
    expect(state().loading).toBe(false);
  });
});
