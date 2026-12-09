import { parseFrappeError, parseFrappeServerMessages } from '@ury/core';

const technicalError = /Argument ['"][^'"]+['"] in ['"][^'"]+['"] should be of type|\bNoneType\b|\b(?:AttributeError|TypeError|KeyError|OperationalError|FrappeTypeError)(?=:|$)/i;
const businessCode = /\b(?:HSP|POS|SAL|KMR|DOA|URY)-[A-Z0-9-]+\b/i;
const traceback = 'Traceback (most recent call last)';
const exceptionLine = /^(?:[\w.]+\.)?(\w+Error):\s*([\s\S]*)$/;

function tracebackReason(message: string): string {
  // Frappe can serialize exc as a JSON list of Python tracebacks.
  if (message.trimStart().startsWith('[')) {
    try {
      const traces: unknown = JSON.parse(message);
      if (Array.isArray(traces) && typeof traces[traces.length - 1] === 'string') {
        message = traces[traces.length - 1];
      }
    } catch { /* Plain-text exception with a bracketed prefix. */ }
  }
  const lines = message.slice(message.lastIndexOf(traceback)).trimEnd().split('\n');
  for (let i = lines.length - 1; i > 0; i--) {
    if (exceptionLine.test(lines[i])) return lines.slice(i).join('\n');
  }
  const lastLine = lines[lines.length - 1];
  return businessCode.test(lastLine) && !/^\s/.test(lastLine) ? lastLine : '';
}

function cashierMessage(message: string): string {
  const hasTrace = message.includes(traceback);
  const terminal = hasTrace ? tracebackReason(message) : message;
  const exception = exceptionLine.exec(terminal);
  const reason = exception?.[2] ?? terminal;
  if (exception && technicalError.test(exception[1])) return '';
  if (businessCode.test(reason)) return reason;
  if (technicalError.test(terminal)) return '';
  if (exception && /^(Validation|Permission|Mandatory)Error$/.test(exception[1])) return reason;
  return hasTrace ? '' : terminal;
}

export function paymentError(error: unknown, fallback: string, validationMessage: string): string {
  if (error && typeof error === 'object') {
    const response = error as Record<string, unknown>;
    if (response._server_messages || response.response) {
      const messages = parseFrappeServerMessages(response);
      if (messages.length) return messages.map(cashierMessage).filter(Boolean).join('\n') || validationMessage;
    }

    // Inspect the exception before the shared parser removes its type or formats exc_type.
    const exception = response.exception;
    if (typeof exception === 'string' && /^(?:\w+\.)*\w+Error$/.test(exception.trim())) {
      if (technicalError.test(exception.trim())) return validationMessage;
      if (typeof response.exc === 'string' && response.exc.trim()) {
        return cashierMessage(response.exc.trim()) || validationMessage;
      }
    }
    const detail = exception || response.exc;
    if (typeof detail === 'string' && (detail.includes(traceback) || technicalError.test(detail))) {
      return cashierMessage(detail) || validationMessage;
    }
    if (typeof response.exc_type === 'string' && technicalError.test(response.exc_type) && !response.message) {
      return validationMessage;
    }
  }
  return cashierMessage(parseFrappeError(error, fallback)) || validationMessage;
}
