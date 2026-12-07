import { render, screen } from "@testing-library/react";
import { expect, it } from "vitest";
import { CheckList, Receipt } from "./ClosedCheck";

it.each([["9:02:14", "09:02"], ["14:05:00", "14:05"]])(
  "formats %s in the check list and receipt", (posting_time, expected) => {
    const bill = {
      name: "INV-1", posting_date: "2026-01-02", posting_time, status: "Paid",
      customer: "Guest", currency: "UGX", restaurant_table: "", pos_profile: "",
      consolidated_invoice: null, grand_total: 0, rounded_total: 0, outstanding_amount: 0,
      total_taxes_and_charges: 0, items: [], payments: [], taxes: [],
    };
    render(<><CheckList rows={[bill]} selected={null} busy={false} pick={() => {}} /><Receipt bill={bill} /></>);
    expect(screen.getByText(expected)).toBeVisible();
    expect(screen.getByText(bill.posting_date + " " + expected)).toBeVisible();
  },
);
