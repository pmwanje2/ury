import { beforeEach, expect, it, vi } from "vitest";
import { createProductionScope } from "./productionScope";

const { get, getDocList } = vi.hoisted(() => ({ get: vi.fn(), getDocList: vi.fn() }));
vi.mock("frappe-js-sdk", () => ({ FrappeApp: class {
  db() { return { getDocList }; }
  call() { return { get }; }
} }));

beforeEach(() => {
  vi.resetAllMocks();
  sessionStorage.clear();
  localStorage.clear();
});

it("restores selection and filters assigned branches locally when company changes", async () => {
  sessionStorage.setItem("ury_active_company_id", "C2");
  sessionStorage.setItem("ury_active_branch_id", "B1");
  get.mockResolvedValue({ message: {
    companies: [{ name: "C1" }, { name: "C2" }],
    branches: [{ name: "B1", company: "C1" }, { name: "B2", company: "C2" }],
  } });
  const { scope, initialize } = createProductionScope();
  await initialize();
  expect(scope.ready).toBe(true);
  expect(scope.branch).toBe("B2");
  expect(sessionStorage.getItem("ury_active_branch_id")).toBe("B2");
  scope.company = "C1";
  expect(scope.branch).toBe("B1");
  expect(get).toHaveBeenCalledExactlyOnceWith("ury.ury.api.ury_kot_display.get_production_scope");
  expect(getDocList).not.toHaveBeenCalled();
});

it("reports an empty assignment", async () => {
  get.mockResolvedValue({ message: { companies: [], branches: [] } });
  const { scope, initialize } = createProductionScope();
  await initialize();
  expect(scope.ready).toBe(false);
  expect(scope.error).toBe("You are not assigned to a kitchen branch — ask a manager");
});

it("surfaces the server error", async () => {
  get.mockRejectedValue(new Error("Service unavailable"));
  const { scope, initialize } = createProductionScope();
  await initialize();
  expect(scope.ready).toBe(false);
  expect(scope.error).toBe("Service unavailable");
});
