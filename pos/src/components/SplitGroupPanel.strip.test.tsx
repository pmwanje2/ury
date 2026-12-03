import { expect, it, vi } from "vitest";
import { render, screen } from "@testing-library/react";
import SplitGroupPanel from "./SplitGroupPanel";
import { getSplitGroup, type SplitGroupInvoice } from "../lib/invoice-api";

// Ported from the fork (guest-label-carry-through.test.tsx, M03): split checks
// on one walk-in customer are told apart by their guest label.

vi.mock("../lib/invoice-api", () => ({ getSplitGroup: vi.fn() }));
vi.mock("@ury/ui", () => ({
  Button: ({ children, ...props }: any) => <button {...props}>{children}</button>,
  Spinner: ({ message }: any) => <div>{message}</div>,
  cn: (...args: any[]) => args.filter(Boolean).join(" "),
}));
vi.mock("@ury/core", () => ({ formatCurrency: (n: number) => String(n) }));

const check = (name: string, label: string | null, index: number) => ({
  name, invoice_printed: 1, rounded_total: 100, grand_total: 100, customer: "Walk In",
  customer_name: "Walk In", status: "Draft", custom_split_group: "SG-1",
  custom_split_from: index === 1 ? null : "INV-A", split_index: index, split_total: 2,
  is_original: index === 1, docstatus: 0, custom_guest_label: label,
}) as unknown as SplitGroupInvoice;

it('marks the active check and offers recombine', async () => {
  vi.mocked(getSplitGroup).mockResolvedValue({current:'A', group:'G', invoices:[check('A','Mary',1),check('B','Jane',2)]});
  const onRecombine = vi.fn();
  render(<SplitGroupPanel invoiceName="B" onOpenInvoice={vi.fn()} onRecombine={onRecombine}/>);
  const chip = await screen.findByRole('button',{name:/Jane/});
  expect(chip).toHaveAttribute('aria-current','true');
  (await screen.findByRole('button',{name:/recombine/i})).click();
  expect(onRecombine).toHaveBeenCalledWith({primary:'A', secondaries:['B']});
});
