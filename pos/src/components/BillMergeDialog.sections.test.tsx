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

import { showToast } from '@ury/ui';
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

it('reminds the cashier to reprint a previously printed primary', async () => {
  const info = vi.spyOn(showToast, 'info');
  getLinkedMergeSecondariesMock.mockResolvedValue([]);
  getMergeBillCandidatesMock.mockResolvedValue({data:[],hasMore:false});
  mergeBillsMock.mockResolvedValue({name:'A'});
  const loadSiblings = vi.fn().mockResolvedValue(['A','B'].map(name => ({
    name, invoice_printed:name === 'A' ? 1 : 0, docstatus:0, order_type:'Dine In',
  })));
  render(<BillMergeDialog open mode="recombine" invoiceName="A" loadSiblings={loadSiblings} onConfirm={vi.fn()} onOpenChange={vi.fn()}/>);
  await screen.findByRole('checkbox',{name:/B/});
  await userEvent.click(screen.getByRole('button',{name:'bill_merge.merge_confirm'}));
  expect(info).toHaveBeenCalledWith('bill_merge.reprint_needed');
});

it('orders other checks by table and disables incompatible order types', async () => {
  getLinkedMergeSecondariesMock.mockResolvedValue([]);
  getMergeBillCandidatesMock.mockResolvedValue({data:[
    {name:'OTHER', restaurant_table:'T-02', order_type:'Dine In'},
    {name:'SAME', restaurant_table:'T-01', order_type:'Dine In'},
    {name:'TAKEAWAY', order_type:'Take Away'},
  ],hasMore:false});
  render(<BillMergeDialog open invoiceName="A" table="T-01" orderType="Dine In" onConfirm={vi.fn()} onOpenChange={vi.fn()}/>);
  const boxes = await screen.findAllByRole('checkbox');
  expect(boxes[0]).toHaveTextContent('SAME');
  expect(screen.getByRole('checkbox',{name:/TAKEAWAY/})).toBeDisabled();
});

it('separates the paid status from the guest name in the sibling section', async () => {
  getLinkedMergeSecondariesMock.mockResolvedValue([]);
  getMergeBillCandidatesMock.mockResolvedValue({data:[],hasMore:false});
  const loadSiblings = vi.fn().mockResolvedValue([
    {name:'A', docstatus:0}, {name:'B', docstatus:1, custom_guest_label:'Mary Jones'},
  ]);
  render(<BillMergeDialog open invoiceName="A" loadSiblings={loadSiblings} onConfirm={vi.fn()} onOpenChange={vi.fn()} />);
  const box = await screen.findByRole('checkbox', {name:/Mary Jones/});
  expect(box.closest('label')).toHaveTextContent('Mary Jones · bill_split.paid_bill');
});
