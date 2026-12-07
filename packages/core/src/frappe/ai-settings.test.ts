import { expect, it } from "vitest";
import { AI_SETTINGS_READER_ROLES, canReadAiSettings } from "../index";

it("permits only AI settings readers", () => {
  const readers = ["URY Manager", "URY Admin", "Manager", "System Manager", "Administrator"];
  expect(AI_SETTINGS_READER_ROLES).toEqual(readers);
  for (const role of readers) expect(canReadAiSettings(["URY Cashier", role])).toBe(true);
  for (const roles of [[], ["URY Cashier"], ["URY Captain"]]) expect(canReadAiSettings(roles)).toBe(false);
});
