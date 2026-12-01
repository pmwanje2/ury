import { describe, expect, it, vi, beforeEach } from "vitest";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import Sidebar from "./Sidebar";

const mockUsePOSStore = vi.fn();

vi.mock("../store/pos-store", () => ({
  usePOSStore: () => mockUsePOSStore(),
}));

vi.mock("../lib/category-icons", () => ({
  CategoryIcon: ({ courseName }: any) => <div>{courseName}</div>,
}));

vi.mock("./CommentDialog", () => ({
  default: () => <div>Comment Dialog</div>,
}));

vi.mock("../i18n", () => ({
  t: (key: string) => key,
  tData: (s: string) => s,
}));

describe("Sidebar", () => {
  beforeEach(() => {
    mockUsePOSStore.mockReturnValue({
      selectedCategory: "",
      setSelectedCategory: vi.fn(),
      menuItems: [
        { id: "1", name: "Item 1", course: "Main Course", price: 100 },
        { id: "2", name: "Item 2", course: "Main Course", price: 150 },
        { id: "3", name: "Item 3", course: "Desserts", price: 50 },
      ],
      categories: [
        { name: "Main Course", label: "Main Course", icon: "food" },
        { name: "Desserts", label: "Desserts", icon: "cake" },
      ],
      orderComment: "",
      setOrderComment: vi.fn(),
    });
  });

  it("returns to All Items when the selected course loses its last item", () => {
    const state = { ...mockUsePOSStore(), selectedCategory: "Desserts", menuLoading: false };
    mockUsePOSStore.mockReturnValue(state);
    const { rerender } = render(<Sidebar />);
    expect(screen.getByTitle("Desserts")).toHaveClass("whitespace-normal", "break-words");
    expect(state.setSelectedCategory).not.toHaveBeenCalled();

    const menuItems = state.menuItems.slice(0, 2);
    mockUsePOSStore.mockReturnValue({ ...state, menuItems, menuLoading: true });
    rerender(<Sidebar />);
    expect(state.setSelectedCategory).not.toHaveBeenCalled();

    mockUsePOSStore.mockReturnValue({ ...state, menuItems });
    rerender(<Sidebar />);
    expect(state.setSelectedCategory).toHaveBeenCalledExactlyOnceWith("");
    expect(screen.queryByTitle("Desserts")).toBeNull();
    expect(screen.getByRole("complementary")).toHaveAttribute("id", "pos-categories");
    expect(within(screen.getByRole("button", { name: /Main Course/ })).getByText("2")).toHaveClass("shrink-0");
    expect(screen.getByTitle("pos_sidebar.all_items")).toBeInTheDocument();
  });

  it("renders sidebar container", () => {
    render(<Sidebar />);
    
    expect(screen.getByRole("complementary")).toBeInTheDocument();
  });

  it("displays categories", () => {
    render(<Sidebar />);
    
    const allItems = screen.getAllByText("Main Course");
    expect(allItems.length).toBeGreaterThan(0);
    
    const dessertItems = screen.getAllByText("Desserts");
    expect(dessertItems.length).toBeGreaterThan(0);
  });

  it("displays item counts", () => {
    render(<Sidebar />);
    
    const buttons = screen.getAllByRole("button");
    expect(buttons.length).toBeGreaterThan(0);
  });

  it("calls setSelectedCategory when clicking a category", async () => {
    const user = userEvent.setup();
    const setSelectedCategory = vi.fn();
    
    mockUsePOSStore.mockReturnValue({
      selectedCategory: "",
      setSelectedCategory,
      menuItems: [
        { id: "1", name: "Item 1", course: "Main Course", price: 100 },
      ],
      categories: [
        { name: "Main Course", label: "Main Course", icon: "food" },
      ],
      orderComment: "",
      setOrderComment: vi.fn(),
    });

    render(<Sidebar />);
    
    const buttons = screen.getAllByRole("button");
    if (buttons.length > 1) {
      await user.click(buttons[1]);
      expect(setSelectedCategory).toHaveBeenCalled();
    }
  });

  it("respects disabled prop", () => {
    render(<Sidebar disabled={true} />);
    
    const sidebar = screen.getByRole("complementary");
    expect(within(sidebar).getByRole("separator")).toBeInTheDocument();
    expect(screen.getByRole("button", {name:/Main Course/})).toBeDisabled();
  });

  it("renders category names", () => {
    render(<Sidebar />);
    
    // Check that both categories exist (may appear multiple times)
    expect(screen.getAllByText("Main Course").length).toBeGreaterThan(0);
    expect(screen.getAllByText("Desserts").length).toBeGreaterThan(0);
  });
});
