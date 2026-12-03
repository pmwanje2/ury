import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, it, vi } from "vitest";

const getLinkedMergeSecondariesMock = vi.fn();
const getMergeBillCandidatesMock = vi.fn();
const mergeBillsMock = vi.fn();

vi.mock("../lib/invoice-api", () => ({
  getLinkedMergeSecondaries: (...args) => getLinkedMergeSecondariesMock(...args),
  getMergeBillCandidates: (...args) => getMergeBillCandidatesMock(...args),
  mergeBills: (...args) => mergeBillsMock(...args),
}));

vi.mock("@ury/ui", () => {
  return {
    Dialog: ({ open, children }) => open ? <div>{children}</div> : null,
    DialogContent: ({ children }) => <div>{children}</div>,
    DialogDescription: ({ children }) => <div>{children}</div>,
    DialogFooter: ({ children }) => <div>{children}</div>,
    DialogHeader: ({ children }) => <div>{children}</div>,
    DialogTitle: ({ children }) => <div>{children}</div>,
    Button: ({ children, onClick, disabled }) => (
      <button onClick={onClick} disabled={disabled}>{children}</button>
    ),
    Spinner: ({ message }) => <div>{message}</div>,
    cn: (...args) => args.filter(Boolean).join(" "),
    showToast: { success: vi.fn(), error: vi.fn() },
  };
});

vi.mock("@ury/core", () => ({
  formatCurrency: (amount) => `Rs. ${amount}`,
}));

vi.mock("../i18n", () => ({
  t: (key) => key,
}));

import BillMergeDialog from "./BillMergeDialog";

it('preselects open siblings and excludes paid siblings from recombine', async () => {
  getLinkedMergeSecondariesMock.mockResolvedValue([]);
  getMergeBillCandidatesMock.mockResolvedValue({data:[],hasMore:false});
  const loadSiblings = vi.fn().mockResolvedValue(['A','B','C','D'].map((name,i) => ({
    name, split_index:i+1, docstatus:i===3?1:0, order_type:'Dine In', is_original:i===0,
  })));
  render(<BillMergeDialog open mode="recombine" invoiceName="A" loadSiblings={loadSiblings} onConfirm={vi.fn()} onOpenChange={vi.fn()}/>);
  expect(await screen.findByRole('checkbox',{name:/B/})).toBeChecked();
  expect(screen.getByRole('checkbox',{name:/D/})).toBeDisabled();
  await userEvent.click(screen.getByRole('button',{name:'bill_merge.merge_confirm'}));
  expect(mergeBillsMock).toHaveBeenCalledWith('A',['B','C'],undefined);
});
