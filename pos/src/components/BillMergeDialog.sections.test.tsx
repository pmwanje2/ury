import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, it, vi } from "vitest";

const getLinkedMergeSecondariesMock = vi.fn();
const getMergeBillCandidatesMock = vi.fn();
const mergeBillsMock = vi.fn();

vi.mock("../lib/invoice-api", () => ({
  getLinkedMergeSecondaries: (...args: unknown[]) => getLinkedMergeSecondariesMock(...args),
  getMergeBillCandidates: (...args: unknown[]) => getMergeBillCandidatesMock(...args),
  mergeBills: (...args: unknown[]) => mergeBillsMock(...args),
}));

vi.mock("../i18n", () => ({
  t: (key: string) => key,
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
