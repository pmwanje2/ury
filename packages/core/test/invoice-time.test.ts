import { afterEach, expect, it, vi } from "vitest";
import { formatInvoiceTime } from "../src/format";

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllEnvs();
});

it("preserves invoice wall-clock times during the New York spring-forward gap", () => {
  vi.stubEnv("TZ", "America/New_York");
  vi.useFakeTimers();
  vi.setSystemTime(new Date("2026-03-08T12:00:00-04:00"));
  expect(formatInvoiceTime("02:15:00")).toBe("02:15");
  expect(formatInvoiceTime("9:02:14")).toBe("09:02");
});

it.each(["24:00:00", "12:60:00"])("leaves invalid time %s unchanged", (time) => {
  expect(formatInvoiceTime(time)).toBe(time);
});
