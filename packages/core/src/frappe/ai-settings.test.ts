import { expect, it } from "vitest";
import { AI_SETTINGS_READER_ROLES, canReadAiSettings } from "../index";

it("permits only AI settings readers", () => {
  const readers = ["URY Manager", "URY Admin", "Manager", "System Manager"];
  expect(AI_SETTINGS_READER_ROLES).toEqual(readers);
  for (const role of readers) expect(canReadAiSettings(["URY Cashier", role])).toBe(true);
  for (const roles of [[], ["URY Cashier"], ["URY Captain"]]) expect(canReadAiSettings(roles)).toBe(false);
});

it("recognizes Administrator by session identity", () => {
  expect(canReadAiSettings([], "Administrator")).toBe(true);
});

it("denies a staff session with only the Administrator role", () => {
  expect(canReadAiSettings(["Administrator"], "staff")).toBe(false);
});
