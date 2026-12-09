import { describe, expect, it } from 'vitest';
import { validateClosing, type ClosingValidationInput } from './pos-closing-validation';

const defaults: ClosingValidationInput = {
  rowsCount: 1, soloCloseOther: false, closeOtherReason: null, cashierLabel: 'Ana',
  overShortRequired: false, overShortReason: '', overShortToleranceLabel: '$5',
  requireTipDeclaration: false, tipUsers: [], touchedTipUsers: new Set(),
  zeroRowsWithActivity: false,
  t: (key, params) => [key, ...Object.values(params ?? {})].join(' '),
};
const check = (changes: Partial<ClosingValidationInput>) => validateClosing({ ...defaults, ...changes });

describe('closing validation', () => {
  it('accepts a count without input issues', () => {
    expect(check({})).toEqual({ isValid: true, blockingIssues: [], warningMessage: null });
  });
  it('requests the audit reason for the named cashier', () => {
    expect(check({ soloCloseOther: true }).blockingIssues[0]).toMatchObject({
      fieldId: 'pos-closing-close-other-reason', message: 'pos_closing.close_other_reason_required Ana',
    });
  });
  it('treats a whitespace reason as missing', () => {
    expect(check({ soloCloseOther: true, closeOtherReason: '  ' }).isValid).toBe(false);
  });
  it('targets the first untouched tip input', () => {
    expect(check({ requireTipDeclaration: true, tipUsers: ['a','b','c'], touchedTipUsers: new Set(['a']) })
      .blockingIssues[0].fieldId).toBe('pos-closing-tip-cash-1');
  });
  it('reports the applicable variance tolerance and accepts an explanation', () => {
    for (const tolerance of ['$5', '$20']) {
      expect(check({ overShortRequired: true, overShortToleranceLabel: tolerance }).blockingIssues[0].message)
        .toBe('pos_closing.over_short_reason_required ' + tolerance);
      expect(check({ overShortRequired: true, overShortReason: 'Count verified' }).isValid).toBe(true);
    }
  });
  const allIssues = () => check({ soloCloseOther: true, requireTipDeclaration: true, tipUsers: ['a'], overShortRequired: true }).blockingIssues;
  it('reports issues in form order', () => {
    expect(allIssues().map(i => i.section)).toEqual(['till_context', 'tips', 'variance']);
  });
  it('keeps zero-count activity advisory', () => {
    expect(check({ zeroRowsWithActivity: true })).toEqual({
      isValid: true, blockingIssues: [], warningMessage: 'pos_closing.validation_zero_row_warning',
    });
  });
  it('uses separate summary and field messages', () => {
    for (const issue of allIssues()) expect(issue.fieldMessage).not.toBe(issue.message);
  });
});
