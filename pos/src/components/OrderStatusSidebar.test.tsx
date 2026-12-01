import { describe, expect, it, vi } from "vitest";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import OrderStatusSidebar from "./OrderStatusSidebar";

vi.mock("../store/pos-store", () => ({
  usePOSStore: () => ({
    posProfile: {
      view_all_status: false,
      paid_limit: 30,
    },
  }),
}));

vi.mock("../i18n", () => ({
  t: (key: string) => key,
}));

describe("OrderStatusSidebar", () => {
  it("renders the status sidebar with title", () => {
    const setSelectedStatus = vi.fn();
    render(
      <OrderStatusSidebar
        selectedStatus="Draft"
        setSelectedStatus={setSelectedStatus}
      />
    );

    expect(screen.getByText("orders.status_title")).toBeInTheDocument();
  });

  it("renders status buttons based on configuration", () => {
    const setSelectedStatus = vi.fn();
    render(
      <OrderStatusSidebar
        selectedStatus="Draft"
        setSelectedStatus={setSelectedStatus}
      />
    );

    const buttons = screen.getAllByRole("button");
    expect(buttons.length).toBeGreaterThan(0);
  });

  it("calls setSelectedStatus when a status is clicked", async () => {
    const setSelectedStatus = vi.fn();
    render(
      <OrderStatusSidebar
        selectedStatus="Draft"
        setSelectedStatus={setSelectedStatus}
      />
    );

    await userEvent.click(screen.getByRole("button", {name:/order_status_types.outstanding/}));
    expect(setSelectedStatus).toHaveBeenCalled();
  });

  it("applies disabled state when disabled prop is true", () => {
    const setSelectedStatus = vi.fn();
    render(
      <OrderStatusSidebar
        selectedStatus="Draft"
        setSelectedStatus={setSelectedStatus}
        disabled={true}
      />
    );

    expect(screen.getByRole("button", {name:/order_status_types.draft/})).toBeDisabled();
    expect(screen.getByRole("button", {name:"side_pane.collapse"})).toBeEnabled();
  });

  it("highlights the selected status", () => {
    const setSelectedStatus = vi.fn();
    render(
      <OrderStatusSidebar
        selectedStatus="Draft"
        setSelectedStatus={setSelectedStatus}
      />
    );

    const buttons = screen.getAllByRole("button");
    const activeButton = buttons.find((btn) =>
      btn.getAttribute("aria-current") === "true"
    );
    expect(activeButton).toBeInTheDocument();
  });
});
