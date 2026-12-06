import { messageToPlainText } from '@ury/ui'

export function apiErrorMessage(error: unknown, fallback: string, preferred?: RegExp): string {
  if (!error || typeof error !== 'object') return fallback
  const value = error as { _server_messages?: string; message?: string; exception?: string }
  if (value._server_messages) {
    try {
      const entries: unknown = JSON.parse(value._server_messages)
      if (Array.isArray(entries)) {
        let first: string | undefined
        for (const entry of entries) {
          if (typeof entry !== 'string') continue
          try {
            const message = JSON.parse(entry)?.message
            if (typeof message !== 'string') continue
            const plain = messageToPlainText(message)
            if (!preferred || preferred.test(plain)) return plain
            first ??= plain
          } catch {
            // A malformed entry can precede a valid refusal.
          }
        }
        if (first !== undefined) return first
      }
    } catch {
      // Malformed server messages must not hide the original error.
    }
  }
  return messageToPlainText(value.message || value.exception || fallback) || fallback
}
