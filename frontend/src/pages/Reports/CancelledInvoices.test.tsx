import { describe, expect, it, vi, beforeEach } from "vitest";
import { cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { CancelledInvoices } from "./CancelledInvoices";

vi.mock("../../context/BranchContext", () => ({
  useBranchContext: () => ({ activeBranchId: "Kozhikode" }),
}));

const mockCall = vi.fn();
vi.mock("@ury/core", async (importOriginal) => {
  const actual = await importOriginal<typeof import('@ury/core')>();
  return {
    ...actual,
    call: (...args: unknown[]) => mockCall(...args),
    formatCurrency: (amount: number) => "Rs. " + amount,
  };
});

vi.mock("../../components/DeskLink", () => ({
  DeskLink: ({ name }: { name: string }) => <span>{name}-link</span>,
}));

describe("CancelledInvoices", () => {
  beforeEach(() => { history.replaceState(null, "", "?tab=cancelled_checks"); cleanup(); mockCall.mockReset(); });

  it("renders header", async () => {
    mockCall.mockResolvedValue({
      message: {
        invoices: [],
        summary: { total_count: 0, total_amount: 0, unique_cancellers: 0, avg_amount: 0 },
        pagination: { page: 1, page_size: 50, total: 0, total_pages: 0 },
      },
    });
    render(<CancelledInvoices />);
    expect(screen.getByText("Voids & Cancellations")).toBeInTheDocument();
  });

  it("displays invoice KPI", async () => {
    mockCall.mockResolvedValue({
      message: {
        invoices: [],
        summary: { total_count: 5, total_amount: 2500, unique_cancellers: 2, avg_amount: 500 },
        pagination: { page: 1, page_size: 50, total: 5, total_pages: 1 },
      },
    });
    render(<CancelledInvoices />);
    await waitFor(() => {
      expect(screen.getByText("Total Cancelled")).toBeInTheDocument();
      expect(screen.getByText("5")).toBeInTheDocument();
    });
  });

  it("displays cancelled invoices table", async () => {
    mockCall.mockResolvedValue({
      message: {
        invoices: [
          { date: "2026-09-01", time: "10:30", invoice: "INV-001", amount: 500, cancelled_by: "john", cancellation_reason: "Customer request" },
        ],
        summary: { total_count: 1, total_amount: 500, unique_cancellers: 1, avg_amount: 500 },
        pagination: { page: 1, page_size: 50, total: 1, total_pages: 1 },
      },
    });
    render(<CancelledInvoices />);
    await waitFor(() => {
      expect(screen.getByText("INV-001-link")).toBeInTheDocument();
      expect(screen.getByRole("link", {name:"INV-001"})).toHaveAttribute("href","/pos/orders/settled?status=cancelled&check=INV-001");
      expect(screen.getByText("john")).toBeInTheDocument();
    });
  });

  it("handles pagination", async () => {
    mockCall.mockResolvedValue({
      message: {
        invoices: [{ date: "2026-09-01", time: "10:30", invoice: "INV-001", amount: 500, cancelled_by: "john", cancellation_reason: null }],
        summary: { total_count: 1, total_amount: 500, unique_cancellers: 1, avg_amount: 500 },
        pagination: { page: 1, page_size: 50, total: 100, total_pages: 2 },
      },
    });
    render(<CancelledInvoices />);
    await waitFor(() => {
      expect(screen.getByRole("button", { name: /Next/ })).toBeInTheDocument();
    });
  });

  it("navigates to next page", async () => {
    mockCall.mockResolvedValue({
      message: {
        invoices: [],
        summary: { total_count: 0, total_amount: 0, unique_cancellers: 0, avg_amount: 0 },
        pagination: { page: 1, page_size: 50, total: 100, total_pages: 2 },
      },
    });
    render(<CancelledInvoices />);
    const nextBtn = await screen.findByRole("button", { name: /Next/ });
    await userEvent.click(nextBtn);
    await waitFor(() => {
      expect(mockCall).toHaveBeenCalledWith(expect.anything(), expect.objectContaining({ page: 2 }));
    });
  });
});

it('selects the void lines tab from the URL and labels reconstructed waste', async () => {
  cleanup();
  history.replaceState(null, '', '?tab=voided_items');
  mockCall.mockResolvedValue({message: {rows: [{invoice: 'A', void_type: 'Item Void', is_waste: 1, reconstructed: true}], summary: {}, pagination: {total_pages: 1}}});
  render(<CancelledInvoices />);
  expect(await screen.findByRole('tab', {name: 'Voided items'})).toHaveAttribute('aria-selected', 'true');
  expect(screen.getByRole('tab', {name: 'Cancelled checks'})).toBeInTheDocument();
  for (const label of ['VOID', 'WASTE', 'RECONSTRUCTED']) expect(await screen.findByText(label)).toBeInTheDocument();
});

it('renders void lineage, quantities and approval evidence and debounces search', async () => {
  cleanup(); mockCall.mockClear();
  history.replaceState(null, '', '?tab=voided_items');
  mockCall.mockResolvedValue({message:{rows:[{name:'VOID-1', invoice:'A', void_type:'Item Void', authorisation_log:'LOG-1',
    item_name:'Soup', qty_voided:2, approval_mode:'Manager PIN', after_served:1}],options:{requester:['Alice'],approver:['Bob']},
    summary:{},pagination:{total_pages:1}}});
  render(<CancelledInvoices />);
  expect(await screen.findByRole('link',{name:'A'})).toHaveAttribute('href','/pos/orders/settled?status=with_voids&check=A');
  for(const label of ['VOID-1-link','LOG-1-link','−2','PIN','Served']) expect(screen.getByText(label)).toBeInTheDocument();
  expect(screen.queryByText('→')).toBeNull();
  expect(screen.getByText('Soup')).toHaveClass('line-through');
  expect(screen.getByRole('combobox',{name:'Requester'})).toBeInTheDocument();
  mockCall.mockClear();
  await userEvent.type(screen.getByLabelText('Search'),'Soup');
  expect(mockCall).not.toHaveBeenCalled();
  await waitFor(()=>expect(mockCall).toHaveBeenCalledTimes(1));
});

it('shows the Own privilege approval pill on a voided item', async () => {
  cleanup();
  history.replaceState(null, '', '?tab=voided_items');
  mockCall.mockResolvedValue({message: {
    rows: [{invoice: 'A', void_type: 'Item Void', approval_mode: 'Own Privilege'}],
    summary: {}, pagination: {total_pages: 1},
  }});
  render(<CancelledInvoices />);
  expect(await screen.findByText('Own privilege')).toBeVisible();
  expect(screen.queryByText('PIN')).toBeNull();
});
