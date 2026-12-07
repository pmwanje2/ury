import { beforeEach, describe, expect, it, vi } from "vitest";
import { flushPromises, mount } from "@vue/test-utils";
import { reactive } from "vue";
import ProductionDashboard from "./ProductionDashboard.vue";
import { productionScopeKey } from "../../composables/productionScope";

const db = vi.hoisted(() => ({ getDocList: vi.fn(), getCount: vi.fn(), list: vi.fn() }));
vi.mock("frappe-js-sdk", () => ({ FrappeApp: class { db() { return db; } call() { return { get: db.list, post: async () => ({ message: {} }) }; } } }));

beforeEach(() => {
  vi.resetAllMocks();
  sessionStorage.clear();
  localStorage.clear();
  db.getCount.mockResolvedValue(0);
});

function mountDashboard(scope) {
  return mount(ProductionDashboard, {
    global: { provide: { [productionScopeKey]: scope } },
  });
}

describe("ProductionDashboard filtering", () => {
  it("filters by company and branch, then permits all branches within that company", async () => {
    const scope = reactive({ ready: true, company: "URY UAE", branch: "URY JVC", loading: false });
    db.list.mockResolvedValue({ message: [{ name: "Kitchen JVC", enabled: 1 }, { name: "Bar JVC", enabled: 0 }] });
    const wrapper = mountDashboard(scope);
    await flushPromises();
    db.list.mockResolvedValue({ message: [{ name: "Legacy Kitchen", enabled: 1 }] });
    scope.branch = "all";
    await flushPromises();
    expect(db.list).toHaveBeenLastCalledWith("ury.ury.api.ury_kot_display.get_production_units", {
      company: "URY UAE", branch: null,
    });
    expect(wrapper.text()).toContain("Legacy Kitchen");
    wrapper.unmount();
  });

  it("ignores late results from the previous branch", async () => {
    let finishOldRequest;
    db.list.mockReturnValueOnce(new Promise((resolve) => { finishOldRequest = resolve; }))
      .mockResolvedValueOnce({ message: [{ name: "Kitchen Barsha", enabled: 1 }] });
    const scope = reactive({ ready: true, company: "URY UAE", branch: "URY JVC", loading: false });
    const wrapper = mountDashboard(scope);
    scope.branch = "URY Barsha";
    await flushPromises();
    finishOldRequest({ message: [{ name: "Kitchen JVC", enabled: 1 }] });
    await flushPromises();
    expect(wrapper.text()).toContain("Kitchen Barsha");
    expect(wrapper.text()).not.toContain("Kitchen JVC");
    wrapper.unmount();
  });

  it("shows an empty state for a scope with no units", async () => {
    db.list.mockResolvedValue({ message: [] });
    const wrapper = mountDashboard(reactive({ ready: true, company: "all", branch: "all", loading: false }));
    await flushPromises();
    expect(db.list).toHaveBeenLastCalledWith("ury.ury.api.ury_kot_display.get_production_units", { company: null, branch: null });
    expect(wrapper.text()).toContain("No production units");
    wrapper.unmount();
  });
});
