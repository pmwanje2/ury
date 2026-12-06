import { afterEach, describe, expect, it, vi } from "vitest";
import { mount } from "@vue/test-utils";
import en from "./locales/en.json";
import ar from "./locales/ar.json";

async function load(lang) {
  vi.resetModules();
  document.documentElement.setAttribute("lang", lang);
  delete window.frappe;
  return import("./i18n");
}

afterEach(() => {
  document.documentElement.setAttribute("lang", "en");
  delete window.frappe;
});

describe("i18n", () => {
  it("returns the English key unchanged by default (identity locale)", async () => {
    const { t, isRTL } = await load("en");
    expect(t("Serve")).toBe("Serve");
    expect(t("No active orders for {0}", "Bar")).toBe("No active orders for Bar");
    expect(isRTL).toBe(false);
    for (const [key, value] of Object.entries(en)) expect(value).toBe(key);
  });

  it("translates and flips direction for Arabic", async () => {
    const { t, isRTL, applyDocumentLocale } = await load("ar");
    expect(t("Serve")).toBe(ar["Serve"]);
    expect(t("Table: {0}", "5")).toContain("5");
    expect(isRTL).toBe(true);
    applyDocumentLocale();
    expect(document.documentElement.getAttribute("dir")).toBe("rtl");
  });

  it("prefers the frappe boot language", async () => {
    vi.resetModules();
    window.frappe = { boot: { lang: "ar-SA" } };
    const { lang } = await import("./i18n");
    expect(lang).toBe("ar");
  });

  it("falls back to the key for unknown strings and languages", async () => {
    const { t } = await load("fr");
    expect(t("Anything new")).toBe("Anything new");
  });

  it("keeps every placeholder of the English key in the Arabic string", () => {
    for (const [k, v] of Object.entries(ar)) {
      const ph = (k.match(/\{\d+\}/g) || []).sort().join();
      expect((v.match(/\{\d+\}/g) || []).sort().join(), k).toBe(ph);
    }
  });

  it("renders Arabic in a component via the __ helper", async () => {
    const { default: plugin } = await load("ar");
    const ProductionCard = (await import("./components/production/ProductionCard.vue")).default;
    const w = mount(ProductionCard, { props: { title: "Kitchen" }, global: { plugins: [plugin] } });
    expect(w.text()).toContain(ar["Production Unit"]);
  });
});

describe("cloud print translations", () => {
  const catalogs = import.meta.glob("./locales/*.json", { eager: true, import: "default" });
  it.each(Object.entries(catalogs))("ships every queue and reprint label in %s", (path, catalog) => {
    const keys = [
      "Cloud Print: {0}", "Online", "Offline", "Paused", "Missing", "Print Attention ({0})",
      "Queued", "Leased", "Printing", "Printed", "Unconfirmed", "Failed", "Dead Letter", "Redirected", "Cancelled",
      "Reprint", "Confirm the printer has finished and cleared. Physically check for printed copies before reprinting.",
      "Could not confirm the reprint. Check the printer before trying again.",
    ];
    for (const key of keys) {
      expect(catalog[key]?.trim(), key).toBeTruthy();
      if (!path.endsWith("/en.json")) expect(catalog[key], key).not.toBe(key);
      expect(catalog[key].match(/\{\d+\}/g), key).toEqual(key.match(/\{\d+\}/g));
    }
  });
});
