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
    ["URY Cashier", 0], ["URY Captain", 0], ["URY Manager", 1], ["URY Admin", 1],
    ["Manager", 1], ["System Manager", 1], ["Administrator", 1],
] as const)("requests AI settings for %s the expected number of times", async (role, calls) => {
  vi.stubGlobal("frappe", { boot: { user: { name: "staff", roles: [role] } } });
  const errors = vi.spyOn(console, "error");
  await act(async () => { render(<App />); });
  expect(errors).not.toHaveBeenCalled();
  errors.mockRestore();
  expect(get).toHaveBeenCalledTimes(calls);
  if (calls) expect(get).toHaveBeenCalledWith("ury.ury.api.ury_ai_settings.get_ai_settings");
});
