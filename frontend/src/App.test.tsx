import { act, render } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import App from "./App";

const get = vi.hoisted(() => vi.fn().mockResolvedValue({ message: { enabled: false } }));
vi.mock("@ury/core", async (importOriginal) => ({
  ...await importOriginal<typeof import("@ury/core")>(),
  call: { get },
}));
vi.mock("react-router-dom", async (importOriginal) => ({
  ...await importOriginal<typeof import("react-router-dom")>(),
  Routes: () => null,
}));

afterEach(() => {
  get.mockClear();
  vi.unstubAllGlobals();
});

it.each([
  ["staff", ["URY Cashier"], 0],
  ["staff", ["URY Captain"], 0],
  ["staff", ["URY Manager"], 1],
  ["staff", ["URY Admin"], 1],
  ["staff", ["Manager"], 1],
  ["staff", ["System Manager"], 1],
  ["staff", ["Administrator"], 0],
  ["Administrator", [], 1],
] as const)("checks AI settings access for %s with roles %j", async (name, roles, calls) => {
  vi.stubGlobal("frappe", { boot: { user: { name, roles } } });
  const errors = vi.spyOn(console, "error");
  await act(async () => { render(<App />); });
  expect(errors).not.toHaveBeenCalled();
  errors.mockRestore();
  expect(get).toHaveBeenCalledTimes(calls);
  if (calls) expect(get).toHaveBeenCalledWith("ury.ury.api.ury_ai_settings.get_ai_settings");
});
