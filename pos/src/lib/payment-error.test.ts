import { describe, expect, it } from 'vitest';
import { loadLocale } from '../i18n/loader';
import { paymentError } from './payment-error';

const guidance = 'Please try another payment method.';
const format = (error: unknown) => paymentError(error, 'Payment failed', guidance);
const traceback = (lastLine: string) =>
  `Traceback (most recent call last):\n  File "billing.py", line 7\n    settle()\n${lastLine}`;
const messages = (...lines: string[]) => ({
  _server_messages: JSON.stringify(lines.map(message => JSON.stringify({ message }))),
});

describe('cashier payment errors', () => {
  it.each(['ValidationError', 'PermissionError', 'MandatoryError'])('preserves a %s refusal in a traceback', type => {
    expect(format(traceback(`frappe.exceptions.${type}: Room is marked No Post`))).toBe('Room is marked No Post');
  });

  it('keeps actionable server messages in order while suppressing technical messages', () => {
    expect(format(messages('POS-001: Shift closed', traceback('KeyError: docname'), 'Select an open shift')))
      .toBe('POS-001: Shift closed\nSelect an open shift');
    expect(format(messages('POS-001: Shift closed', 'TypeError: unsupported operand'))).toBe('POS-001: Shift closed');
  });

  it('uses guidance when every server message is technical', () => {
    expect(format(messages('OperationalError: connection lost', 'FrappeTypeError: invalid input'))).toBe(guidance);
  });

  it.each(['en', 'fr', 'es', 'ar'])('uses %s guidance for exc paired with exc_type', async language => {
    const locale = await loadLocale(language);
    const copy = locale.payment as Record<string, string>;
    expect(copy.system_validation_error).toBeTruthy();
    expect(paymentError({ exc: traceback('TypeError: unsupported operand'), exc_type: 'TypeError' },
      'Payment failed', copy.system_validation_error)).toBe(copy.system_validation_error);
  });
});
