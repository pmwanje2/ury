import { describe, it, expect } from 'vitest';
import en from './locales/en.json';
import ar from './locales/ar.json';
import es from './locales/es.json';
import fr from './locales/fr.json';
import { ORDER_TYPES, orderTypeLabel } from '../data/order-types';

type Tree = { [k: string]: string | Tree };

function flatten(tree: Tree, prefix = ''): Record<string, string> {
  const out: Record<string, string> = {};
  for (const [k, v] of Object.entries(tree)) {
    if (k === '_meta') continue;
    if (typeof v === 'string') out[prefix + k] = v;
    else Object.assign(out, flatten(v, `${prefix}${k}.`));
  }
  return out;
}

const placeholders = (s: string) => (s.match(/\{\{\w+\}\}/g) ?? []).sort().join(',');

describe('Arabic locale', () => {
  const enFlat = flatten(en as Tree);
  const arFlat = flatten(ar as Tree);

  it('has every English key', () => {
    const missing = Object.keys(enFlat).filter((k) => !(k in arFlat));
    expect(missing).toEqual([]);
  });

  it('has no empty values', () => {
    const empty = Object.entries(arFlat).filter(([, v]) => !v.trim()).map(([k]) => k);
    expect(empty).toEqual([]);
  });

  it('keeps interpolation placeholders identical to English', () => {
    const bad = Object.keys(enFlat).filter((k) => k in arFlat && placeholders(enFlat[k]) !== placeholders(arFlat[k]));
    expect(bad).toEqual([]);
  });

  it('declares right-to-left direction', () => {
    expect((ar as { _meta: { direction: string } })._meta.direction).toBe('rtl');
    expect((en as { _meta?: { direction?: string } })._meta?.direction ?? 'ltr').toBe('ltr');
  });

  it('translates every order type while stored values stay English', () => {
    expect(ORDER_TYPES.map(({ value }) => value).sort()).toEqual(
      ['Dine In', 'Take Away', 'Delivery', 'Phone In', 'Aggregators', 'Room Service'].sort(),
    );
    for (const { value } of ORDER_TYPES) {
      expect(orderTypeLabel(value)).toBeTruthy();
      const key = value.toLowerCase().replace(/ /g, '_');
      expect(arFlat[`order_types.${key}`]).toBeTruthy();
    }
  });
});

describe('PIN approval locale parity', () => {
  it.each([['en', en], ['fr', fr], ['es', es], ['ar', ar]] as const)(
    'ships the refresh notice and matches English approval keys in %s',
    (_locale, catalog) => {
      const strings = flatten(catalog as Tree);
      const english = flatten(en as Tree);
      const approvalKeys = (entries: Record<string, string>) =>
        Object.keys(entries).filter((k) => /^(?:manager_approval|approval_pin)\./.test(k)).sort();

      expect(strings['manager_approval.error_refresh']?.trim()).toBeTruthy();
      expect(approvalKeys(strings)).toEqual(approvalKeys(english));
      for (const key of approvalKeys(english)) {
        expect(strings[key].trim()).toBeTruthy();
        expect(placeholders(strings[key])).toBe(placeholders(english[key]));
      }
    },
  );
});

it.each([en,fr,es,ar])('provides pane controls and check actions', catalog => {
  for (const key of ['side_pane.collapse','side_pane.expand','side_pane.resize','checks.sort','checks.mode86','checks.send']) {
    expect(flatten(catalog as Tree)[key]).toBeTruthy();
  }
});

it.each([['en', en], ['fr', fr], ['es', es], ['ar', ar]] as const)(
  'explains check action refusals and 86 mode in %s', (_locale, catalog) => {
    const strings = flatten(catalog as Tree);
    for (const key of [
      'session_notice', 'closed_notice', 'branch_notice', 'cart_notice', 'load_notice',
      'split_notice', 'mode86_active', 'exit86', 'confirm_sold_out',
    ]) {
      expect(strings[`checks.${key}`]?.trim(), key).toBeTruthy();
    }
  },
);

import { initI18n, t } from './index';
it('uses the Arabic dual for exactly two checks', async () => {
  await initI18n('ar');
  expect(t('bill_split.check_count', {count:2})).toContain('فاتورتان');
  expect(t('bill_split.check_count', {count:3})).toContain('فواتير');
  await initI18n('en');
});

it.each(Object.entries({en, fr, es, ar}))('has all guided bill settlement labels in %s', (_, locale) => {
  for (const key of ['checking_bill', 'print_and_settle', 'print_before_settle', 'bill_not_delivered', 'retry_policy',
    'bill_pending', 'check_print_status', 'bill_job_failed', 'bill_superseded', 'bill_job_expired']) {
    expect(flatten(locale as Tree)[`payment.${key}`]?.trim(), key).toBeTruthy();
  }
  expect(locale.order.print_bill.trim()).toBeTruthy();
});

it.each(Object.entries({en, fr, es, ar}))('has matching close recovery labels and placeholders in %s', (_, locale) => {
  const keys = ["existing_failed_title","existing_queued_title","existing_queued_body","existing_submitted_title","existing_submitted_by","existing_status","existing_status_failed","existing_status_queued","existing_status_submitted","existing_invoices","existing_counted","existing_total","existing_retry_note","retry_consolidation","retrying","refresh_status","retry_failed","retry_needs_manager","discard_and_recount","discard_summary","done","on_account"];
  const strings = flatten(locale as Tree);
  const english = flatten(en as Tree);
  for (const key of keys) {
    const path = 'pos_closing.' + key;
    expect(strings[path]?.trim(), path).toBeTruthy();
    expect(placeholders(strings[path])).toBe(placeholders(english[path]));
  }
});

it.each([en, fr, es, ar])('localizes close validation and preserves placeholders', catalog => {
  const keys = ['go_to_field', 'more_issues', 'field_required', 'close_other_solo_notice',
    'close_other_reason_placeholder', 'close_other_reason_hint', 'close_other_reason_required', 'tip_amount_required'];
  const strings = flatten(catalog.pos_closing);
  const english = flatten(en.pos_closing);
  for (const key of keys) {
    expect(strings[key]?.trim(), key).toBeTruthy();
    expect(placeholders(strings[key])).toBe(placeholders(english[key]));
  }
});

it.each([['en', en], ['fr', fr], ['es', es], ['ar', ar]] as const)(
  'localizes every breakfast line status and the tip note in %s', (_locale, catalog) => {
    const strings = flatten(catalog as Tree);
    for (const key of ['covered', 'partial', 'group', 'alcohol', 'outlet', 'used', 'other', 'tip']) {
      const value = strings[`payment.bb_line_${key}`];
      expect(value?.trim(), key).toBeTruthy();
      expect(placeholders(value)).toBe(key === 'partial' ? '{{amount}}' : '');
    }
  },
);
