import { parseFrappeError } from '@ury/core';

const technicalError = /Argument ['"][^'"]+['"] in ['"][^'"]+['"] should be of type|Traceback \(most recent call last\)|\bNoneType\b|\b(?:AttributeError|TypeError|KeyError):/i;
const businessCode = /\b(?:HSP|POS|SAL|KMR|DOA)-[A-Z0-9-]+\b/i;

export function paymentError(error: unknown, fallback: string, validationMessage: string): string {
  const message = parseFrappeError(error, fallback);
  if (message.includes('Traceback (most recent call last)')) {
    const lastLine = message.trim().split('\n').pop() || '';
    return businessCode.test(lastLine)
      ? lastLine.replace(/^[\w.]+Error:\s*/, '')
      : validationMessage;
  }
  if (businessCode.test(message)) return message;
  if (technicalError.test(message)) return validationMessage;

  // Frappe's parser can strip the class from a bare Python exception.
  if (error && typeof error === 'object') {
    const { exception, exc } = error as { exception?: unknown; exc?: unknown };
    for (const detail of [exception, exc]) {
      if (typeof detail !== 'string' || !technicalError.test(detail)) continue;
      if (message === fallback || /^(?:AttributeError|TypeError|KeyError):/.test(detail)
          && detail.slice(detail.indexOf(':') + 1).trim().startsWith(message)) return validationMessage;
    }
  }
  return message;
}
