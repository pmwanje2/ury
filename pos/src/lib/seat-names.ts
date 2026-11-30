import { call } from '@ury/core';

export function parseSeatNames(raw?: string | null): Record<number, string> {
  if (!raw) return {};
  try {
    const names: unknown = JSON.parse(raw);
    if (!names || typeof names !== 'object' || Array.isArray(names)) return {};
    return Object.fromEntries(Object.entries(names).filter(([seat, name]) =>
      /^[1-9][0-9]?$/.test(seat) && typeof name === 'string',
    ).map(([seat, name]) => [seat, (name as string).trim()]));
  } catch {
    return {};
  }
}

export async function getCheckSeatNames(invoice: string): Promise<Record<number, string>> {
  const response = await call.get<{ message?: { custom_seat_names?: string } }>('frappe.client.get_value', {
    doctype: 'POS Invoice', filters: { name: invoice }, fieldname: 'custom_seat_names',
  });
  return parseSeatNames(response.message?.custom_seat_names);
}
