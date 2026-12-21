import { describe, expect, it } from 'vitest';
import {
  DEFAULT_ITEM_CONSOLIDATION_MODE,
  cartMergeKey,
  consolidateOrderPreviewItems,
  isMergeEligible,
  resolveItemConsolidationMode,
  sentQtyFor,
} from './cart-merge';

// SAP CCO `aggregateItems` / Oracle Simphony round-aware consolidation: two
// cart lines may share one row only when every commercial, kitchen and
// financial attribute matches.

const juice = (extra: Record<string, unknown> = {}) => ({
  id: 'WJ', item: 'WJ', name: 'Watermelon juice', price: 8000, quantity: 1, course: 'Drinks', ...extra,
});

describe('cartMergeKey', () => {
  it('is identical for two taps of the same plain item', () => {
    expect(cartMergeKey(juice())).toBe(cartMergeKey(juice({ quantity: 3 })));
  });

  it('separates a kitchen note and ignores surrounding whitespace', () => {
    expect(cartMergeKey(juice({ comment: 'No ice' }))).not.toBe(cartMergeKey(juice()));
    expect(cartMergeKey(juice({ comment: ' No ice ' }))).toBe(cartMergeKey(juice({ comment: 'No ice' })));
    expect(cartMergeKey(juice({ comment: '' }))).toBe(cartMergeKey(juice({ comment: undefined })));
  });

  it('keys on the effective unit rate: variant, then promo, then list price', () => {
    expect(cartMergeKey(juice({ price: 9000 }))).not.toBe(cartMergeKey(juice()));
    expect(cartMergeKey(juice({ promo_rate: 6000 }))).toBe(cartMergeKey(juice({ price: 6000 })));
    expect(cartMergeKey(juice({ promo_rate: null }))).toBe(cartMergeKey(juice()));
    const large = { id: 'L', name: 'Large', price: 12000 };
    expect(cartMergeKey(juice({ selectedVariant: large }))).not.toBe(cartMergeKey(juice()));
    expect(cartMergeKey(juice({ selectedVariant: large }))).not.toBe(
      cartMergeKey(juice({ selectedVariant: { ...large, id: 'XL' } })),
    );
  });

  it('keeps a non-default selling unit apart and treats the stock unit as the default', () => {
    expect(cartMergeKey(juice({ uom: 'Glass', stock_uom: 'Glass' }))).toBe(cartMergeKey(juice()));
    expect(cartMergeKey(juice({ uom: 'Bottle', stock_uom: 'Glass' }))).not.toBe(cartMergeKey(juice()));
  });

  it('canonicalises add-ons, modifiers and bundle overrides regardless of order', () => {
    const fries = { id: 'FRIES', name: 'Fries', price: 3000 };
    const salad = { id: 'SALAD', name: 'Salad', price: 2000 };
    expect(cartMergeKey(juice({ selectedAddons: [fries, salad] }))).toBe(
      cartMergeKey(juice({ selectedAddons: [salad, fries] })),
    );
    expect(cartMergeKey(juice({ selectedAddons: [fries] }))).not.toBe(cartMergeKey(juice()));

    const rare = { group: 'Doneness', option_code: 'RARE', label: 'Medium rare' };
    const well = { group: 'Doneness', option_code: 'WELL', label: 'Well done' };
    const noSalt = { group: 'Prep', option_code: 'SALT', label: 'Salt', prefix: 'No' };
    expect(cartMergeKey(juice({ selectedModifiers: [rare, noSalt] }))).toBe(
      cartMergeKey(juice({ selectedModifiers: [noSalt, { ...rare, label: 'Rare (display copy)' }] })),
    );
    expect(cartMergeKey(juice({ selectedModifiers: [rare] }))).not.toBe(
      cartMergeKey(juice({ selectedModifiers: [well] })),
    );
    expect(cartMergeKey(juice({ selectedModifiers: [noSalt] }))).not.toBe(
      cartMergeKey(juice({ selectedModifiers: [{ ...noSalt, prefix: 'Extra' }] })),
    );

    const side = { group: 'Side', slot_item: 'FRIES', chosen_item: 'SALAD', label: 'Salad', qty: 1 };
    expect(cartMergeKey(juice({ bundleOverrides: [side] }))).not.toBe(cartMergeKey(juice()));
    expect(cartMergeKey(juice({ bundleOverrides: [side] }))).toBe(
      cartMergeKey(juice({ bundleOverrides: [{ ...side, label: 'Side salad' }] })),
    );
  });

  it('compares linked modifier children per unit of the parent', () => {
    const pepper = (quantity: number, price = 2000) => ({
      id: 'PEPPER', item: 'PEPPER', name: 'Pepper sauce', price, quantity, isModifier: true,
      lineRole: 'Modifier', modifierGroup: 'Sauce', modifierOption: 'PEPPER',
    });
    const one = cartMergeKey(juice(), [pepper(1)]);
    expect(cartMergeKey(juice({ quantity: 2 }), [pepper(2)])).toBe(one);
    expect(cartMergeKey(juice(), [pepper(2)])).not.toBe(one);
    expect(cartMergeKey(juice(), [pepper(1, 2500)])).not.toBe(one);
    expect(cartMergeKey(juice(), [])).not.toBe(one);
  });

  it('keys on seat, course, hold and fire time', () => {
    expect(cartMergeKey(juice({ seatNo: 0 }))).toBe(cartMergeKey(juice()));
    expect(cartMergeKey(juice({ seatNo: 2 }))).not.toBe(cartMergeKey(juice()));
    expect(cartMergeKey(juice({ courseOverride: 'Desserts' }))).not.toBe(cartMergeKey(juice()));
    expect(cartMergeKey(juice({ courseOverride: 'Drinks' }))).toBe(cartMergeKey(juice()));
    expect(cartMergeKey(juice({ ury_held: 1 }))).not.toBe(cartMergeKey(juice()));
    expect(cartMergeKey(juice({ ury_held: 0 }))).toBe(cartMergeKey(juice()));
    expect(cartMergeKey(juice({ fireAt: '2026-12-21 20:00:00' }))).not.toBe(cartMergeKey(juice()));
    expect(cartMergeKey(juice({ fireAt: null }))).toBe(cartMergeKey(juice()));
  });

  it('never matches a different item code', () => {
    expect(cartMergeKey(juice({ id: 'RIBS', item: 'RIBS' }))).not.toBe(cartMergeKey(juice()));
  });

  it('never merges lines whose item fields disagree, and treats a missing item as the id', () => {
    expect(cartMergeKey(juice({ item: 'CAKE' }))).not.toBe(cartMergeKey(juice()));
    expect(cartMergeKey(juice({ item: undefined }))).toBe(cartMergeKey(juice()));
  });
});

describe('isMergeEligible', () => {
  it('admits a plain line', () => {
    expect(isMergeEligible(juice())).toBe(true);
    expect(isMergeEligible(juice({ discount_percentage: 0, discount_amount: 0, is_free_item: 0 }))).toBe(true);
  });

  it.each([
    ['line discount percentage', { discount_percentage: 10 }],
    ['line discount amount', { discount_amount: 500 }],
    ['price override', { custom_price_overridden: 1 }],
    ['complimentary', { custom_is_complimentary: 1 }],
    ['open item', { custom_is_open_item: 1 }],
    ['pricing-rule free item', { is_free_item: 1 }],
    ['shared split kitchen line', { custom_kitchen_anchor: 'ROW-ANCHOR' }],
    ['modifier child', { isModifier: true }],
  ])('excludes a %s', (_label, extra) => {
    expect(isMergeEligible(juice(extra))).toBe(false);
  });
});

describe('sentQtyFor', () => {
  const sent = [
    { invoice_item_name: 'ROW-1', item_code: 'WJ', item_name: 'Watermelon juice', reservation_line_key: 'K1', qty: 2, rate: 8000, comment: '' },
    { invoice_item_name: 'ROW-2', item_code: 'RIBS', item_name: 'Ribs', reservation_line_key: 'K2', qty: 1, rate: 30000, comment: '' },
  ];

  it('reads the sent quantity by invoice row name', () => {
    expect(sentQtyFor(juice({ invoiceItemName: 'ROW-1', quantity: 3 }), sent)).toBe(2);
  });

  it('falls back to the stable line key', () => {
    expect(sentQtyFor(juice({ invoiceItemName: 'ROW-REGENERATED', reservationLineKey: 'K2', quantity: 4 }), sent)).toBe(1);
  });

  it('is zero for a line that was never sent', () => {
    expect(sentQtyFor(juice({ reservationLineKey: 'NEW-KEY', quantity: 2 }), sent)).toBe(0);
    expect(sentQtyFor(juice({ quantity: 2 }), [])).toBe(0);
  });

  it('treats an unrecorded saved row as fully sent so reductions stay governed', () => {
    expect(sentQtyFor(juice({ invoiceItemName: 'ROW-UNKNOWN', quantity: 3 }), sent)).toBe(3);
  });
});

describe('resolveItemConsolidationMode', () => {
  it('defaults to consolidating matching lines', () => {
    expect(DEFAULT_ITEM_CONSOLIDATION_MODE).toBe('Consolidate Matching Lines');
    for (const value of [undefined, null, '', 'Bogus', 1]) {
      expect(resolveItemConsolidationMode(value)).toBe('Consolidate Matching Lines');
    }
  });

  it('accepts each venue mode', () => {
    for (const mode of ['Consolidate Matching Lines', 'Unfired Only', 'Separate Per Round']) {
      expect(resolveItemConsolidationMode(mode)).toBe(mode);
    }
  });
});

describe('consolidateOrderPreviewItems', () => {
  type PreviewRow = { item_name: string; qty: number; item_code: string; rate: number; comment?: string; custom_split_share?: boolean };
  const row = (item_name: string, qty: number, extra: Record<string, unknown> = {}): PreviewRow => ({
    item_name, qty, item_code: item_name.toUpperCase().replace(/ /g, '-'), rate: 8000, ...extra,
  });

  it('shows a legacy multi-round check (THI00285) as one line per dish', () => {
    const rows = [row('Watermelon juice', 2), row('Ribs', 1, { rate: 30000 }), row('Watermelon juice', 1), row('Watermelon juice', 1)];
    expect(consolidateOrderPreviewItems(rows).map((r) => [r.item_name, r.qty])).toEqual([
      ['Watermelon juice', 4],
      ['Ribs', 1],
    ]);
  });

  it('does not mutate the source rows', () => {
    const rows = [row('Watermelon juice', 2), row('Watermelon juice', 1)];
    consolidateOrderPreviewItems(rows);
    expect(rows.map((r) => r.qty)).toEqual([2, 1]);
  });

  it('keeps notes, comps, rates and shared portions apart', () => {
    const rows = [
      row('Watermelon juice', 1),
      row('Watermelon juice', 1, { comment: 'No ice' }),
      row('Watermelon juice', 1, { custom_is_complimentary: 1 }),
      row('Watermelon juice', 1, { rate: 6000 }),
      row('Watermelon juice', 0.5, { custom_split_share: true }),
      row('Watermelon juice', 1),
    ];
    const shared = (r: { custom_split_share?: boolean }) => Boolean(r.custom_split_share);
    expect(consolidateOrderPreviewItems(rows, shared).map((r) => [r.qty, r.comment ?? '', r.rate])).toEqual([
      [2, '', 8000],
      [1, 'No ice', 8000],
      [1, '', 8000],
      [1, '', 6000],
      [0.5, '', 8000],
    ]);
  });

  it('leaves modifier rows and their parent lines exactly where they are', () => {
    const rows = [
      row('Steak', 1, { reservation_line_key: 'P1', rate: 40000 }),
      row('Pepper sauce', 1, { custom_is_modifier: 1, custom_parent_line_key: 'P1', rate: 2000 }),
      row('Steak', 1, { reservation_line_key: 'P2', rate: 40000 }),
      row('Steak', 1, { reservation_line_key: 'P3', rate: 40000 }),
    ];
    expect(consolidateOrderPreviewItems(rows).map((r) => [r.item_name, r.qty])).toEqual([
      ['Steak', 1],
      ['Pepper sauce', 1],
      ['Steak', 2],
    ]);
  });
});
