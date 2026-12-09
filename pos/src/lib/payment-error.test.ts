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

  it.each([
    ['ValidationError', '[URY-PRINT-REQUIRED] Print first'],
    ['PermissionError', 'Room is marked No Post'],
    ['MandatoryError', 'Select a guest'],
  ])('reads the detailed refusal from exc when the SDK supplies bare %s', (type, reason) => {
    expect(format({ exception: type, exc: traceback(`frappe.exceptions.${type}: ${reason}`) })).toBe(reason);
  });

  it.each(['en', 'fr', 'es', 'ar'])('uses %s technical guidance for a KeyError containing an invoice ID', async language => {
    const locale = await loadLocale(language);
    const copy = locale.payment as Record<string, string>;
    expect(copy.system_validation_error).toBeTruthy();
    for (const detail of ["KeyError: 'POS-INV-00042'", 'KeyError: POS-INV-00042']) {
      expect(paymentError({ exc: traceback(detail) }, 'Payment failed', copy.system_validation_error))
        .toBe(copy.system_validation_error);
    }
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

describe('titled Frappe server messages', () => {
  const paymentMessages = (...bodies: string[]) => ({
    _server_messages: JSON.stringify(bodies.map(message => JSON.stringify({ title: 'Payment', message }))),
  });

  describe.each(['en', 'fr', 'es', 'ar'])('%s', language => {
    it.each(['KeyError', 'TypeError', 'AttributeError', 'FrappeTypeError'])(
      'uses localized recovery guidance for a titled %s containing an invoice ID', async type => {
        const locale = await loadLocale(language);
        const { system_validation_error: recovery } = locale.payment as Record<string, string>;
        expect(recovery).toBeTruthy();
        expect(paymentError(paymentMessages(`${type}: POS-INV-00042`), 'Payment failed', recovery)).toBe(recovery);
      },
    );
  });

  it('preserves the title and wording of a genuine business refusal', () => {
    expect(format(paymentMessages('POS-001: Shift closed'))).toBe('Payment: POS-001: Shift closed');
  });

  it('keeps only the actionable titled refusal in a mixed response', () => {
    expect(format(paymentMessages('KeyError: POS-INV-00042', 'POS-001: Shift closed')))
      .toBe('Payment: POS-001: Shift closed');
  });
});
