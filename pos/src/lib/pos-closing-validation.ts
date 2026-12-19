export type ClosingIssueId = 'close_other_reason' | 'tip_declaration' | 'over_short_reason';
export type ClosingIssueSection = 'till_context' | 'tips' | 'variance';
export interface ClosingBlockingIssue {
  id: ClosingIssueId;
  fieldId: string;
  section: ClosingIssueSection;
  message: string;
  fieldMessage: string;
  actionLabel: string;
}
export interface ClosingValidationInput {
  rowsCount: number;
  invoiceCount?: number;
  soloCloseOther: boolean;
  closeOtherReason: string | null;
  cashierLabel: string;
  overShortRequired: boolean;
  overShortReason: string;
  overShortToleranceLabel: string | null;
  requireTipDeclaration: boolean;
  tipUsers: readonly string[];
  touchedTipUsers: ReadonlySet<string>;
  zeroRowsWithActivity: boolean;
  t: (key: string, params?: Record<string, string>) => string;
}
export interface ClosingValidation {
  isValid: boolean;
  blockingIssues: ClosingBlockingIssue[];
  warningMessage: string | null;
}
export const CLOSE_OTHER_REASON_ID = 'pos-closing-close-other-reason';
export const OVER_SHORT_REASON_ID = 'pos-closing-over-short-reason';
export const tipCashInputId = (index: number) => 'pos-closing-tip-cash-' + index;

export function validateClosing(input: ClosingValidationInput): ClosingValidation {
  const { t } = input;
  const blockingIssues: ClosingBlockingIssue[] = [];
  const actionLabel = t('pos_closing.go_to_field');
  if (input.soloCloseOther && !input.closeOtherReason?.trim()) {
    blockingIssues.push({
      id: 'close_other_reason', fieldId: CLOSE_OTHER_REASON_ID, section: 'till_context',
      message: t('pos_closing.close_other_reason_required', { cashier: input.cashierLabel }),
      fieldMessage: t('pos_closing.field_required'), actionLabel,
    });
  }
  if (input.requireTipDeclaration) {
    const index = input.tipUsers.findIndex(user => !input.touchedTipUsers.has(user));
    if (index >= 0) blockingIssues.push({
      id: 'tip_declaration', fieldId: tipCashInputId(index), section: 'tips',
      message: t('pos_closing.tip_declaration_required'),
      fieldMessage: t('pos_closing.tip_amount_required'), actionLabel,
    });
  }
  if (input.overShortRequired && !input.overShortReason.trim()) {
    blockingIssues.push({
      id: 'over_short_reason', fieldId: OVER_SHORT_REASON_ID, section: 'variance',
      message: input.overShortToleranceLabel === null
        ? t('pos_closing.over_short_reason_placeholder')
        : t('pos_closing.over_short_reason_required', { tolerance: input.overShortToleranceLabel }),
      fieldMessage: t('pos_closing.field_required'), actionLabel,
    });
  }
  const hasActivity = input.rowsCount > 0 || (input.invoiceCount ?? 0) > 0;
  return {
    isValid: hasActivity && blockingIssues.length === 0, blockingIssues,
    warningMessage: input.zeroRowsWithActivity ? t('pos_closing.validation_zero_row_warning') : null,
  };
}
