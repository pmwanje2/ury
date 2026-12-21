// Vitest port of the fork's node test runner file: same node:assert assertions, harness re-pointed to v16.
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { onTestFinished, test, vi } from "vitest";
import * as Vue from "vue";
import { compile } from "@vue/compiler-dom";
import { parse } from "@vue/compiler-sfc";
import { renderToString } from "@vue/server-renderer";
import i18n, { isRTL, t as translate } from "../i18n";
import AvailabilityDrawer from "./AvailabilityDrawer.vue";

const onTestFinishedRealTimers = () => onTestFinished(() => { vi.useRealTimers(); });
const here = dirname(fileURLToPath(import.meta.url));
const source = await readFile(join(here, "kot.vue"), "utf8");
// Modules this theme adds load lazily so each test fails on its own assertion before they exist.
const optional = name => import(/* @vite-ignore */ `./${name}`).catch(error => {
  if (/Failed to (?:load|fetch)|Cannot find module|does not exist/i.test(String(error?.message))) return {};
  throw error;
});
const stationExports = await optional("station-print.js");
const stationModule = stationExports.createStationPrinter ? stationExports : null;
const kitchenActions = await optional("kitchen-actions.js");

function requireStationModule() {
  assert.ok(stationModule, "Mosaic station printing is not implemented");
  return stationModule;
}

function storage(initial = {}) {
  const values = new Map(Object.entries(initial));
  return {
    getItem: key => values.has(key) ? values.get(key) : null,
    setItem: (key, value) => values.set(key, String(value)),
    removeItem: key => values.delete(key),
  };
}

function qzDouble({ print = async () => {}, active = true, installed = ["KITCHEN-RAW", "BAR-RAW"] } = {}) {
  const calls = { configs: [], prints: [], security: {}, finds: [] };
  const qz = {
    security: {
      setCertificatePromise: callback => { calls.security.certificate = callback; },
      setSignatureAlgorithm: algorithm => { calls.security.algorithm = algorithm; },
      setSignaturePromise: callback => { calls.security.signature = callback; },
    },
    websocket: {
      isActive: () => active,
      connect: async () => { calls.connected = true; },
    },
    configs: {
      create: config => { calls.configs.push(config); return config; },
    },
    printers: {
      find: async (...args) => { calls.finds.push(args); return installed; },
    },
    print: async (config, data) => {
      calls.prints.push({ config, data });
      return print(config, data);
    },
  };
  return { qz, calls };
}

function ticket(name, production = "Kitchen", creation = "2026-10-01T12:01:00.000Z") {
  return {
    name, production, creation, type: "New Order", invoice: `INV-${name}`,
    tableortakeaway: "T-01", order_no: 1, kot_items: [],
  };
}

function callDouble({ html = "<div>Kitchen ticket</div>", signature = "signed" } = {}) {
  const calls = [];
  return {
    calls,
    get: async (method, args) => {
      calls.push({ method, args });
      if (method === "ury.ury.api.ury_kot_display.is_cloud_output_dispatched") return { message: { cloud_output_installed: true, dispatched: false } };
      if (method === "frappe.www.printview.get_html_and_style") return { message: { html } };
      if (method === "ury.ury.api.ury_print.qz_certificate") return { message: "-----BEGIN CERTIFICATE-----\ndGVzdA==\n-----END CERTIFICATE-----" };
      return { message: {} };
    },
    post: async (method, args) => {
      calls.push({ method, args });
      if (method === "ury.ury.api.ury_print.signature_promise") return { message: signature };
      return { message: {} };
    },
  };
}

function settings(overrides = {}) {
  return {
    enabled: true,
    enabledAt: "2026-10-01T12:00:00.000Z",
    host: "192.0.2.10",
    port: 9100,
    printFormat: "Restaurant Kitchen Ticket 80mm",
    ...overrides,
  };
}

async function makePrinter(overrides = {}) {
  const call = overrides.call || callDouble();
  const qzDoubleValue = overrides.qzDouble || qzDouble();
  const printer = requireStationModule().createStationPrinter({
    production: "Kitchen",
    user: "chef@example.test",
    call,
    qz: qzDoubleValue.qz,
    storage: overrides.storage || storage({
      "ury:mosaic:station-print:Kitchen:settings": JSON.stringify(settings()),
    }),
    fetch: overrides.fetch || (async () => ({ ok: true, text: async () => "CERTIFICATE" })),
    document: overrides.document || { createElement: () => ({}) },
    ...overrides,
  });
  return { printer, call, qz: qzDoubleValue, storage: overrides.storage };
}

test("prints one new KOT for this unit and ignores duplicates, other units, and pre-enabledAt tickets", async () => {
  const { printer, qz } = await makePrinter();

  const results = await Promise.all([
    printer.process(ticket("NEW")),
    printer.process(ticket("NEW")),
    printer.process(ticket("BAR", "Bar")),
    printer.process(ticket("OLD", "Kitchen", "2026-10-01T11:59:00.000Z")),
  ]);

  assert.equal(results.filter(result => result.printed).length, 1);
  assert.equal(qz.calls.prints.length, 1);
  assert.deepEqual(printer.failed(), []);
});

test("QZ failure writes a failed comment while the caller can keep the ticket displayed", async () => {
  const call = callDouble();
  const { printer } = await makePrinter({
    call,
    qzDouble: qzDouble({ print: async () => { throw new Error("QZ is unavailable"); } }),
  });

  const result = await printer.process(ticket("FAIL"));

  assert.deepEqual(result, { printed: false, code: "QZ_UNAVAILABLE" });
  assert.deepEqual(printer.failed(), ["FAIL"]);
  assert.ok(call.calls.some(({ method, args }) => method === "frappe.desk.form.utils.add_comment" && args.content === "[KOT-PRINT-FAILED] QZ_UNAVAILABLE"));
});

test("a stalled printer writes PRINTER_TIMEOUT and does not reject the display update", async () => {
  vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
  onTestFinishedRealTimers();
  const { printer, call } = await makePrinter({
    qzDouble: qzDouble({ print: () => new Promise(() => {}) }),
  });
  const pending = printer.process(ticket("TIMEOUT"));
  await new Promise(setImmediate);
  vi.advanceTimersByTime(30000);

  assert.deepEqual(await pending, { printed: false, code: "PRINTER_TIMEOUT" });
  assert.ok(call.calls.some(({ method, args }) => method === "frappe.desk.form.utils.add_comment" && args.content === "[KOT-PRINT-FAILED] PRINTER_TIMEOUT"));
});

test("missed tickets print once after reconnect and the job targets host:port with ESC/POS cut", async () => {
  const { printer, qz, call } = await makePrinter();
  await printer.process(ticket("SEEN"));
  await printer.process(ticket("SEEN"));
  await printer.process(ticket("MISSED", "Kitchen", "2026-10-01T12:02:00.000Z"));

  assert.equal(qz.calls.prints.length, 2);
  assert.deepEqual(qz.calls.configs[1], { host: "192.0.2.10", port: 9100 });
  assert.deepEqual(qz.calls.prints[1].data[0], {
    type: "raw", format: "html", flavor: "plain", data: "<div>Kitchen ticket</div>",
    options: { language: "ESCPOS", pageWidth: 576, dotDensity: "double" },
  });
  assert.equal(qz.calls.prints[1].data[1].type, "raw");
  assert.match(qz.calls.prints[1].data[1].data, /\u001dV/);
  await new Promise((resolve, reject) => qz.calls.security.certificate(resolve, reject));
  const signatureHandler = qz.calls.security.signature("payload");
  await new Promise((resolve, reject) => signatureHandler(resolve, reject));
  assert.equal(qz.calls.security.algorithm, "SHA512");
  assert.ok(call.calls.some(({ method }) => method === "ury.ury.api.ury_print.qz_certificate"));
  assert.ok(call.calls.some(({ method, args }) => method === "ury.ury.api.ury_print.signature_promise" && args.toSign === "payload"));
});

test("an installed printer name is the QZ config and the job keeps the ESC/POS cut", async () => {
  const device = storage({
    "ury:mosaic:station-print:Kitchen:settings": JSON.stringify(settings({ host: "", printer: "KITCHEN-RAW" })),
  });
  const { printer, qz } = await makePrinter({ storage: device });

  assert.deepEqual(await printer.process(ticket("USB")), { printed: true });

  assert.deepEqual(qz.calls.configs, ["KITCHEN-RAW"]);
  assert.equal(qz.calls.prints[0].config, "KITCHEN-RAW");
  assert.match(qz.calls.prints[0].data[1].data, /\u001dV/);
});

// QZ 2.3.0 rasterises raw HTML at pageWidth dots; without it the ticket is an 8-dot blank strip.
test("the HTML raw element carries pageWidth 576 for saved settings without a paper width and 384 for 58 mm", async () => {
  const { printer, qz } = await makePrinter();
  assert.equal(printer.settings.pageWidth, 576);
  await printer.process(ticket("WIDE"));
  assert.equal(qz.calls.prints[0].data[0].format, "html");
  assert.equal(qz.calls.prints[0].data[0].options.pageWidth, 576);

  printer.configure({ ...printer.settings, pageWidth: 384 });
  await printer.process(ticket("NARROW", "Kitchen", "2026-10-01T12:02:00.000Z"));
  assert.deepEqual(qz.calls.prints[1].data[0].options, { language: "ESCPOS", pageWidth: 384, dotDensity: "double" });
  assert.equal(qz.calls.prints[1].data[1].options, undefined);
});

test("configure keeps 576 or 384 dots and rejects any other paper width", async () => {
  const device = storage();
  const { printer } = await makePrinter({ storage: device });

  assert.equal(printer.configure(settings()).pageWidth, 576);
  assert.equal(printer.configure(settings({ pageWidth: 384 })).pageWidth, 384);
  for (const pageWidth of [0, 80, 58, 500, 577, "576", "58 mm"]) {
    assert.throws(() => printer.configure(settings({ pageWidth })), { message: "Choose a paper width: 80 mm or 58 mm." });
  }
  assert.equal(printer.settings.pageWidth, 384);
  const reloaded = await makePrinter({ storage: device });
  assert.equal(reloaded.printer.settings.pageWidth, 384);
});

// Generic ESC/POS clones can mishandle ESC * images; GS v 0 raster is near-universal.
// QZ 2.3.0 selects the encoder per raw HTML element with options.imageEncoding (EscPos.ImageEncoding).
test("saved settings without a command mode print Standard: double-density ESC * and no imageEncoding", async () => {
  const { printer, qz } = await makePrinter();
  assert.equal(printer.settings.commandMode, "standard");
  await printer.process(ticket("STANDARD"));
  assert.deepEqual(qz.calls.prints[0].data[0].options, { language: "ESCPOS", pageWidth: 576, dotDensity: "double" });
  assert.equal("imageEncoding" in qz.calls.prints[0].data[0].options, false);
});

test("Raster mode sends imageEncoding GS_V_0 without dotDensity and keeps the paper width and cut", async () => {
  const { printer, qz } = await makePrinter();
  printer.configure({ ...printer.settings, commandMode: "raster" });
  await printer.process(ticket("RASTER"));
  assert.deepEqual(qz.calls.prints[0].data[0].options, { language: "ESCPOS", pageWidth: 576, imageEncoding: "GS_V_0" });
  assert.equal(qz.calls.prints[0].data[1].data, "\n\n\n\x1dV\x00");

  printer.configure({ ...printer.settings, pageWidth: 384 });
  await printer.process(ticket("RASTER-58", "Kitchen", "2026-10-01T12:02:00.000Z"));
  assert.deepEqual(qz.calls.prints[1].data[0].options, { language: "ESCPOS", pageWidth: 384, imageEncoding: "GS_V_0" });

  printer.configure({ ...printer.settings, commandMode: "standard" });
  await printer.process(ticket("BACK", "Kitchen", "2026-10-01T12:03:00.000Z"));
  assert.deepEqual(qz.calls.prints[2].data[0].options, { language: "ESCPOS", pageWidth: 384, dotDensity: "double" });
});

test("configure keeps standard or raster and rejects any other command mode", async () => {
  const device = storage();
  const { printer } = await makePrinter({ storage: device });

  assert.equal(printer.configure(settings()).commandMode, "standard");
  assert.equal(printer.configure(settings({ commandMode: "raster" })).commandMode, "raster");
  assert.equal(printer.configure(settings({ pageWidth: 384 })).commandMode, "raster");
  for (const commandMode of ["", "Raster", "RASTER", "GS_V_0", "ESC_ASTERISK", "GS_L", "escpos", 1, true]) {
    assert.throws(() => printer.configure(settings({ commandMode })), { message: "Choose a printer command mode: Standard (ESC *) or Raster (GS v 0)." });
  }
  assert.equal(printer.settings.commandMode, "raster");
  const reloaded = await makePrinter({ storage: device });
  assert.equal(reloaded.printer.settings.commandMode, "raster");
});

test("configure requires exactly one of an installed printer or a network host", async () => {
  const { printer } = await makePrinter({ storage: storage() });

  assert.throws(
    () => printer.configure(settings({ printer: "KITCHEN-RAW", host: "192.0.2.10" })),
    { message: "Choose an installed printer or a network host, not both." },
  );
  assert.throws(
    () => printer.configure(settings({ printer: "", host: "" })),
    { message: "Choose an installed printer or enter a network host and port." },
  );
  assert.throws(
    () => printer.configure(settings({ printer: "   ", host: undefined })),
    { message: "Choose an installed printer or enter a network host and port." },
  );
  assert.equal(printer.settings.enabled, false);

  const saved = printer.configure(settings({ printer: " KITCHEN-RAW ", host: "", port: "" }));
  assert.equal(saved.printer, "KITCHEN-RAW");
  assert.equal(saved.host, "");
  assert.equal(saved.enabled, true);
  const network = printer.configure(settings({ printer: "" }));
  assert.equal(network.printer, "");
  assert.equal(network.host, "192.0.2.10");
});

test("a fresh device saves with printing disabled and no target, but never with both targets", async () => {
  const { printer } = await makePrinter({ storage: storage() });

  const saved = printer.configure({ ...printer.settings, enabled: false });
  assert.equal(saved.enabled, false);
  assert.equal(saved.printer, "");
  assert.equal(saved.host, "");
  assert.throws(
    () => printer.configure(settings({ enabled: false, printer: "KITCHEN-RAW", host: "192.0.2.10" })),
    { message: "Choose an installed printer or a network host, not both." },
  );
  assert.throws(
    () => printer.configure(settings({ printer: "", host: "" })),
    { message: "Choose an installed printer or enter a network host and port." },
  );
});

test("listPrinters returns the printers the OS has installed through qz.printers.find()", async () => {
  const { printer, qz } = await makePrinter();

  assert.deepEqual(await printer.listPrinters(), ["KITCHEN-RAW", "BAR-RAW"]);
  assert.deepEqual(qz.calls.finds, [[]]);
});

test("a missing installed printer writes PRINTER_NOT_FOUND and stays retryable", async () => {
  const call = callDouble();
  let missing = true;
  const device = storage({
    "ury:mosaic:station-print:Kitchen:settings": JSON.stringify(settings({ host: "", printer: "KITCHEN-RAW" })),
  });
  const { printer } = await makePrinter({
    call, storage: device,
    qzDouble: qzDouble({ print: async () => { if (missing) throw Error('Cannot find printer with name "KITCHEN-RAW"'); } }),
  });

  assert.deepEqual(await printer.process(ticket("UNPLUGGED")), { printed: false, code: "PRINTER_NOT_FOUND" });
  assert.deepEqual(printer.failed(), ["UNPLUGGED"]);
  assert.ok(call.calls.some(({ method, args }) => method === "frappe.desk.form.utils.add_comment" && args.content === "[KOT-PRINT-FAILED] PRINTER_NOT_FOUND"));

  missing = false;
  await printer.retry();
  assert.deepEqual(printer.failed(), []);
});

test("render failure writes RENDER_FAILED without marking the KOT printed", async () => {
  const call = callDouble({ html: undefined });
  call.get = async (method, args) => {
    call.calls.push({ method, args });
    if (method === "frappe.www.printview.get_html_and_style") throw new Error("render failed");
    return { message: {} };
  };
  const { printer } = await makePrinter({ call });

  assert.deepEqual(await printer.process(ticket("RENDER")), { printed: false, code: "RENDER_FAILED" });
  assert.deepEqual(printer.failed(), ["RENDER"]);
});

const componentSource = source.split("<script>")[1].split("</script>")[0];
const templateCode = compile(parse(source).descriptor.template.content, { mode: "function", prefixIdentifiers: true }).code;
const render = new Function("Vue", templateCode)(Vue);

function componentDefinition() {
  const module = stationModule || {};
  return new Function(
    "FrappeApp", "window", "navigator", "localStorage", "fetch", "io", "console",
    "createStationPrinter", "isPrintPermissionDenied", "kitchenErrorMessage", "t", "isRTL", "AvailabilityDrawer",
    componentSource.replace(/^import .*;\s*$/gm, "").replace("export default", "return"),
  )(
    class { call() { return callDouble(); } auth() { return { getLoggedInUser: async () => "chef@example.test" }; } },
    { location: { hostname: "synthetic.test", protocol: "https:", port: "", origin: "https://synthetic.test" }, addEventListener() {}, removeEventListener() {} },
    { onLine: true }, storage(), async () => ({ json: async () => ({ message: { site_name: "synthetic.test" } }) }),
    () => ({ connected: true, on() {}, off() {} }), { log() {}, error() {} },
    module.createStationPrinter, module.isPrintPermissionDenied, kitchenActions.kitchenErrorMessage, translate, isRTL, AvailabilityDrawer,
  );
}

test("each KOT card has Print, failures show the retry banner, and managers can open settings", async () => {
  const component = componentDefinition();
  const app = Vue.createSSRApp({
    ...component, props: [],
    data: () => ({
      ...component.data(), production: "Kitchen", loadingKots: false,
      kot: [ticket("VISIBLE")], failedPrints: [ticket("MISSED")],
      showPrintSettings: true, canManagePrintSettings: true,
      stationSettings: settings(), socketStale: false,
    }),
    render,
  }).use(i18n);
  const html = await renderToString(app);

  assert.match(html, /1 tickets not printed — Retry/);
  assert.match(html, />Print</);
  assert.match(html, /Manager station printing settings/);
  assert.match(html, /Printer host/);
});

async function renderSettings(stationSettings, installedPrinters) {
  const component = componentDefinition();
  const app = Vue.createSSRApp({
    ...component, props: [],
    data: () => ({
      ...component.data(), production: "Kitchen", loadingKots: false, kot: [],
      showPrintSettings: true, canManagePrintSettings: true,
      stationSettings, installedPrinters, socketStale: false,
    }),
    render,
  }).use(i18n);
  return renderToString(app);
}

test("the settings dialog offers installed printers plus a manual network host option", async () => {
  const html = await renderSettings(settings({ host: "", printer: "KITCHEN-RAW" }), ["KITCHEN-RAW", "BAR-RAW"]);

  assert.match(html, /Download QZ Certificate \(\.pem\)/);
  assert.match(html, /<select[^>]*>/);
  // Vue SSR writes an empty value as a bare attribute and has no SSR props for v-model selection.
  assert.match(html, /<option value>Network printer \(host and port\)<\/option>/);
  assert.match(html, /<option value="KITCHEN-RAW"[^>]*>KITCHEN-RAW<\/option>/);
  assert.match(html, /<option value="BAR-RAW"[^>]*>BAR-RAW<\/option>/);
  assert.doesNotMatch(html, /Printer host/);

  const manual = await renderSettings(settings({ printer: "" }), ["KITCHEN-RAW"]);
  assert.match(manual, /Printer host/);
  assert.match(manual, /Printer port/);
});

test("the settings dialog offers Printer command mode Standard (ESC *) and Raster (GS v 0)", async () => {
  const html = await renderSettings(settings({ host: "", printer: "KITCHEN-RAW", pageWidth: 576, commandMode: "standard" }), ["KITCHEN-RAW"]);

  assert.match(html, /Printer command mode/);
  assert.match(html, /<option value="standard"[^>]*>Standard \(ESC \*\)<\/option>/);
  assert.match(html, /<option value="raster"[^>]*>Raster \(GS v 0\)<\/option>/);
});

test("the settings dialog offers Paper width 80 mm (576 dots) and 58 mm (384 dots)", async () => {
  const html = await renderSettings(settings({ host: "", printer: "KITCHEN-RAW", pageWidth: 576 }), ["KITCHEN-RAW"]);

  assert.match(html, /Paper width/);
  assert.match(html, /<option value="576"[^>]*>80 mm<\/option>/);
  assert.match(html, /<option value="384"[^>]*>58 mm<\/option>/);
});

test("a saved printer missing from the installed list stays selectable as saved, not found", async () => {
  const html = await renderSettings(settings({ host: "", printer: "OLD-KITCHEN" }), ["KITCHEN-RAW"]);

  assert.match(html, /<option value="OLD-KITCHEN"[^>]*>OLD-KITCHEN \(saved, not found\)<\/option>/);
  assert.match(html, /<option value="KITCHEN-RAW"[^>]*>KITCHEN-RAW<\/option>/);
  assert.doesNotMatch(html, /Printer host/);
  assert.equal(html.match(/<option value="OLD-KITCHEN"/g).length, 1);

  const installed = await renderSettings(settings({ host: "", printer: "KITCHEN-RAW" }), ["KITCHEN-RAW"]);
  assert.doesNotMatch(installed, /saved, not found/);
  assert.equal(installed.match(/<option value="KITCHEN-RAW"/g).length, 1);

  const network = await renderSettings(settings({ printer: "" }), ["KITCHEN-RAW"]);
  assert.doesNotMatch(network, /saved, not found/);
});

test("opening settings lists installed printers and saving a printer clears the host", async () => {
  const component = componentDefinition();
  const configured = [];
  const vm = {
    ...component.data(), production: "Kitchen", loggeduser: "Administrator",
    call: { get: async () => ({ message: { roles: [] } }), post: async () => ({ message: {} }) },
    stationPrinter: {
      settings: settings(),
      listPrinters: async () => ["KITCHEN-RAW"],
      configure: next => { configured.push(next); return next; },
    },
  };
  for (const [name, method] of Object.entries(component.methods)) vm[name] = method.bind(vm);

  await vm.openPrintSettings();
  await new Promise(setImmediate);
  assert.deepEqual(vm.installedPrinters, ["KITCHEN-RAW"]);
  assert.equal(vm.showPrintSettings, true);

  vm.stationSettings = { ...vm.stationSettings, printer: "KITCHEN-RAW" };
  vm.savePrintSettings();
  assert.equal(configured[0].printer, "KITCHEN-RAW");
  assert.equal(configured[0].host, "");
  assert.equal(vm.stationSettingsError, "");
});

test("qz.printers.find() rejecting shows printerListError and changes no ticket state", async () => {
  const qzValue = qzDouble();
  qzValue.qz.printers.find = async () => { throw Error("Unable to establish connection with QZ"); };
  const call = callDouble();
  const changes = [];
  const { printer } = await makePrinter({ call, qzDouble: qzValue, onChange: state => changes.push(state) });

  await assert.rejects(printer.listPrinters(), { message: "Unable to establish connection with QZ" });
  assert.deepEqual(changes, []);
  assert.deepEqual(printer.failed(), []);
  assert.equal(call.calls.some(({ method }) => method === "frappe.desk.form.utils.add_comment"), false);

  const component = componentDefinition();
  const failedPrints = [ticket("WAITING")];
  const vm = {
    ...component.data(), production: "Kitchen", loggeduser: "Administrator",
    call: { get: async () => ({ message: { roles: [] } }), post: async () => ({ message: {} }) },
    stationPrinter: printer, failedPrints, printingKots: ["PENDING"], printedKots: ["DONE"],
  };
  for (const [name, method] of Object.entries(component.methods)) vm[name] = method.bind(vm);

  await vm.openPrintSettings();
  await new Promise(setImmediate);

  assert.equal(vm.showPrintSettings, true);
  assert.equal(vm.printerListError, "Unable to establish connection with QZ");
  assert.deepEqual(vm.installedPrinters, []);
  assert.equal(vm.printError, "");
  assert.equal(vm.failedPrints, failedPrints);
  assert.deepEqual(vm.printingKots, ["PENDING"]);
  assert.deepEqual(vm.printedKots, ["DONE"]);

  const app = Vue.createSSRApp({
    ...component, props: [],
    data: () => ({
      ...component.data(), production: "Kitchen", loadingKots: false, kot: [],
      showPrintSettings: true, canManagePrintSettings: true, stationSettings: settings(),
      installedPrinters: [], printerListError: vm.printerListError, socketStale: false,
    }),
    render,
  }).use(i18n);
  assert.match(await renderToString(app), /Unable to establish connection with QZ/);
});

test("Kitchen and Bar each print only to their own installed printer", async () => {
  const device = storage({
    "ury:mosaic:station-print:Kitchen:settings": JSON.stringify(settings({ host: "", printer: "KITCHEN-RAW" })),
    "ury:mosaic:station-print:Bar:settings": JSON.stringify(settings({ host: "", printer: "BAR-RAW" })),
  });
  const kitchenQz = qzDouble();
  const barQz = qzDouble();
  const kitchen = await makePrinter({ storage: device, qzDouble: kitchenQz });
  const bar = await makePrinter({ storage: device, qzDouble: barQz, production: "Bar" });
  const food = ticket("FOOD", "Kitchen");
  const drink = ticket("DRINK", "Bar");

  for (const station of [kitchen.printer, bar.printer]) {
    await station.process(food);
    await station.process(drink);
  }

  assert.deepEqual(kitchenQz.calls.configs, ["KITCHEN-RAW"]);
  assert.deepEqual(kitchenQz.calls.prints.map(({ config }) => config), ["KITCHEN-RAW"]);
  assert.deepEqual(barQz.calls.configs, ["BAR-RAW"]);
  assert.deepEqual(barQz.calls.prints.map(({ config }) => config), ["BAR-RAW"]);
  const rendered = ({ call }) => call.calls
    .filter(({ method }) => method === "frappe.www.printview.get_html_and_style")
    .map(({ args }) => args.name);
  assert.deepEqual(rendered(kitchen), ["FOOD"]);
  assert.deepEqual(rendered(bar), ["DRINK"]);
  assert.equal(kitchen.printer.settings.printer, "KITCHEN-RAW");
  assert.equal(bar.printer.settings.printer, "BAR-RAW");
});

test("a URY Manager without System Manager opens settings from session roles", async () => {
  const requests = [];
  const call = {
    get: async (method, args) => {
      requests.push({ method, args });
      if (method === "frappe.client.get") throw Object.assign(Error("User read is not permitted"), { exc_type: "PermissionError" });
      if (method === "ury.ury.doctype.ury_order.ury_order.get_captain_context") {
        return { message: { user: "manager@example.test", roles: ["URY Manager"] } };
      }
      return { message: {} };
    },
    post: async () => ({ message: {} }),
  };
  const component = componentDefinition();
  const vm = {
    ...component.data(), production: "Kitchen", loggeduser: "manager@example.test", call,
    ...component.methods,
  };
  for (const [name, method] of Object.entries(component.methods)) vm[name] = method.bind(vm);

  await vm.openPrintSettings();

  assert.equal(vm.canManagePrintSettings, true);
  assert.equal(vm.showPrintSettings, true);
  assert.equal(vm.printError, "");
  assert.ok(requests.some(({ method }) => method === "ury.ury.doctype.ury_order.ury_order.get_captain_context"));
  assert.equal(requests.some(({ method }) => method === "frappe.client.get"), false);
});

test("successful jobs persist the printed set across reloads and record the KOT and unit", async () => {
  const device = storage({ "ury:mosaic:station-print:Kitchen:settings": JSON.stringify(settings()) });
  const first = await makePrinter({ storage: device });
  await first.printer.process(ticket("PERSISTED"));
  const second = await makePrinter({ storage: device });
  await second.printer.process(ticket("PERSISTED"));
  assert.equal(second.qz.calls.prints.length, 0);
  assert.ok(first.call.calls.some(({ method, args }) =>
    method === "frappe.desk.form.utils.add_comment" &&
    args.reference_doctype === "URY KOT" && args.reference_name === "PERSISTED" &&
    args.content === "[KOT-PRINTED] Kitchen",
  ));
});

test("failed jobs do not repeat on duplicate events but Retry submits once and clears the banner state", async () => {
  let broken = true;
  const { printer, qz } = await makePrinter({
    qzDouble: qzDouble({ print: async () => { if (broken) throw Error("offline"); } }),
  });
  await printer.process(ticket("RETRY"));
  await printer.process(ticket("RETRY"));
  assert.equal(qz.calls.prints.length, 1);
  broken = false;
  await printer.retry();
  await printer.retry();
  assert.equal(qz.calls.prints.length, 2);
  assert.deepEqual(printer.failed(), []);
});

test("device settings start disabled and enabling sets a durable cutoff without resetting it on host edits", async () => {
  const device = storage();
  const { printer, qz } = await makePrinter({ storage: device, now: () => Date.parse("2026-10-01T12:00:00Z") });
  await printer.process(ticket("DISABLED"));
  assert.equal(qz.calls.prints.length, 0);
  printer.configure(settings({ enabledAt: "1900-01-01" }));
  assert.equal(printer.settings.enabledAt, "2026-10-01T12:00:00.000Z");
  printer.configure({ ...printer.settings, host: "192.0.2.11" });
  const reloaded = await makePrinter({ storage: device });
  assert.equal(reloaded.printer.settings.enabledAt, "2026-10-01T12:00:00.000Z");
  assert.equal(reloaded.printer.settings.host, "192.0.2.11");
});

test("permission-checked rendering includes the selected format and its CSS", async () => {
  const call = callDouble();
  call.get = async (method, args) => {
    call.calls.push({ method, args });
    if (method === "ury.ury.api.ury_kot_display.is_cloud_output_dispatched") return { message: { cloud_output_installed: true, dispatched: false } };
    return { message: { html: "<div>Ticket</div>", style: ".ticket { color: black; }" } };
  };
  const { printer, qz } = await makePrinter({ call });
  await printer.process(ticket("STYLE"));
  assert.deepEqual(call.calls.find(({ method }) => method === "frappe.www.printview.get_html_and_style").args, {
    doc: "URY KOT", name: "STYLE", print_format: "Restaurant Kitchen Ticket 80mm",
  });
  assert.match(qz.calls.prints[0].data[0].data, /<style>\.ticket \{ color: black; \}<\/style><div>Ticket<\/div>/);
});

test("QZ loads only Frappe's existing copy without a new npm dependency", async () => {
  const module = requireStationModule();
  const scripts = [];
  const browser = {};
  const document = {
    createElement: tag => ({ tag }),
    head: { appendChild(script) { scripts.push(script); browser.qz = qzDouble().qz; script.onload(); } },
  };
  const loaded = await module.loadQz({ window: browser, document });
  assert.equal(loaded, browser.qz);
  assert.equal(scripts[0].src, "/assets/frappe/node_modules/qz-tray/qz-tray.js");
  const dependencies = JSON.parse(await readFile(join(here, "../../package.json"), "utf8")).dependencies;
  assert.equal(dependencies["qz-tray"], undefined);
});

// QZ 2.3.0 defaults ESC/POS images to 24-dot single density (ESC * 32), which prints every column twice as wide:
// a 576-dot ticket comes out 1152 dots wide and loses its right half (seen live, 20 Nov). Double density
// (ESC * 33) prints one dot per column, as QZ's ESC/POS example does.
test("the HTML raw element asks QZ for double-density ESC/POS images so an 80 mm ticket is not stretched", async () => {
  const { printer, qz } = await makePrinter();
  await printer.process(ticket("DENSE"));
  assert.equal(qz.calls.prints[0].data[0].format, "html");
  assert.equal(qz.calls.prints[0].data[0].options.dotDensity, "double");
});

test("G28: hydrateFromServer replaces the local backup target with the server backup target, and settings dialog exposes backup host/port", async () => {
  const device = storage({
    "ury:mosaic:station-print:Kitchen:settings": JSON.stringify(settings({ backupPrinter: "LOCAL-BAK", backupHost: "" })),
  });
  const { printer } = await makePrinter({ storage: device });
  const hydrated = printer.hydrateFromServer({ backupPrinter: "", backupHost: "192.0.2.55", backupPort: 9100 });
  assert.equal(hydrated.backupPrinter, "");
  assert.equal(hydrated.backupHost, "192.0.2.55");

  const htmlWithNetBackup = await renderSettings(
    settings({ printer: "KITCHEN-RAW", host: "", backupPrinter: "", backupHost: "192.0.2.55", backupPort: 9101 }),
    ["KITCHEN-RAW"],
  );
  assert.match(htmlWithNetBackup, /Backup printer host/);
  assert.match(htmlWithNetBackup, /Backup printer port/);
});

test("a stalled first connection reports a trust timeout without dispatching", async () => {
  vi.useFakeTimers();
  onTestFinishedRealTimers();
  const bridge = qzDouble({ active: false });
  bridge.qz.websocket.connect = () => new Promise(() => {});
  const { printer } = await makePrinter({ qzDouble: bridge });
  const result = printer.process(ticket("TRUST"));
  await vi.advanceTimersByTimeAsync(60000);
  assert.deepEqual(await result, { printed: false, code: "QZ_TRUST_TIMEOUT" });
  assert.equal(bridge.calls.prints.length, 0);
});

test("hostless Mosaic connections always request TLS", async () => {
  const bridge = qzDouble({ active: false });
  bridge.qz.websocket.connect = vi.fn();
  const { printer } = await makePrinter({ qzDouble: bridge });
  await printer.listPrinters();
  assert.deepEqual(bridge.qz.websocket.connect.mock.calls, [[{ usingSecure: true }]]);
});

test("a timed-out certificate cannot connect late or block the next attempt", async () => {
  vi.useFakeTimers();
  onTestFinishedRealTimers();
  const bridge = qzDouble({ active: false });
  bridge.qz.websocket.connect = vi.fn();
  const call = callDouble();
  const get = call.get;
  let release;
  let acquisitions = 0;
  call.get = (method, args) => {
    if (method.endsWith("qz_certificate") && ++acquisitions === 1) {
      return new Promise(resolve => { release = resolve; });
    }
    return get(method, args);
  };
  const { printer } = await makePrinter({ call, qzDouble: bridge });
  const first = printer.process(ticket("CERT-STALL"));
  await vi.advanceTimersByTimeAsync(60000);
  assert.equal((await first).code, "QZ_TRUST_TIMEOUT");
  const second = printer.retry();
  await vi.advanceTimersByTimeAsync(0);
  assert.equal(acquisitions, 2);
  assert.equal((await second)[0].printed, true);
  release({ message: "-----BEGIN CERTIFICATE-----late" });
  await vi.advanceTimersByTimeAsync(0);
  assert.equal(bridge.qz.websocket.connect.mock.calls.length, 1);
});

test("invalid site certificate reports QZ_CERT_ERROR before opening a socket", async () => {
  const call = callDouble();
  const original = call.get;
  call.get = (method, args) => method.endsWith("qz_certificate")
    ? Promise.resolve({ message: null }) : original(method, args);
  const { printer } = await makePrinter({ call, qzDouble: qzDouble({ active: false }) });
  assert.equal((await printer.process(ticket("BAD-CERT"))).code, "QZ_CERT_ERROR");
});

test.each([
  { enabled: false },
  { enabled: true, output_queue: "KITCHEN-Q" },
  { enabled: true, custom_output_queue: "KITCHEN-Q" },
])("server cutover settings %j suppress stale QZ configuration even offline", async serverSettings => {
  const device = storage({
    "ury:mosaic:station-print:Kitchen:settings": JSON.stringify(settings({ printer: "KOT Printer" })),
  });
  const call = callDouble();
  const get = call.get;
  call.get = (method, args) => {
    if (method.endsWith("is_cloud_output_dispatched")) throw Error("offline");
    return get(method, args);
  };
  const { printer, qz } = await makePrinter({ storage: device, call, serverSettings });
  await printer.process(ticket("CUTOVER"));
  assert.equal(qz.calls.prints.length, 0);
  assert.equal(printer.settings.enabled, false);
});

test.each([
  ["cloud-owned", { cloud_output_installed: true, dispatched: true }, 0],
  ["unclaimed", { cloud_output_installed: true, dispatched: false }, 1],
  ["legacy site", { cloud_output_installed: false, dispatched: false }, 1],
  ["network failure", Error("Network Error"), 0],
])("%s checks ownership before QZ", async (_, response, prints) => {
  const call = callDouble();
  const get = call.get;
  const ownership = vi.fn(async () => {
    if (response instanceof Error) throw response;
    return { message: response };
  });
  call.get = (method, args) => method === "ury.ury.api.ury_kot_display.is_cloud_output_dispatched"
    ? ownership(args) : get(method, args);
  const { printer, qz } = await makePrinter({ call, serverSettings: settings() });
  await printer.process(ticket("KOT-7"));
  await printer.process(ticket("KOT-7"));
  assert.equal(ownership.mock.calls.length, prints ? 2 : 1);
  for (const [args] of ownership.mock.calls) assert.deepEqual(args, { name: "KOT-7", production_unit: "Kitchen" });
  assert.equal(qz.calls.prints.length, prints);
});

test("a cloud takeover after a primary failure fences the backup printer", async () => {
  const call = callDouble();
  const get = call.get;
  let claimed = false;
  call.get = (method, args) => method.endsWith("is_cloud_output_dispatched")
    ? { message: { cloud_output_installed: true, dispatched: claimed } } : get(method, args);
  const { printer, qz } = await makePrinter({
    call, serverSettings: settings({ backupPrinter: "Backup" }),
    qzDouble: qzDouble({ print: async () => { claimed = true; throw Error("offline"); } }),
  });
  await printer.process(ticket("FAILOVER"));
  assert.equal(qz.calls.prints.length, 1);
  assert.deepEqual(printer.failed(), []);
});

const dispatchMethod = "ury.ury.api.ury_kot_display.is_cloud_output_dispatched";
test.each([
  ["HTTP 417", { httpStatus: 417 }, "FAILED"],
  ["HTTP 404", { httpStatus: 404 }, "FAILED"],
  ["HTTP 500", { httpStatus: 500 }, "OFFLINE"],
  ["SDK network error", { httpStatus: 0 }, "OFFLINE"],
  ["fetch failure", TypeError("Failed to fetch"), "OFFLINE"],
  ["HTTP 403", { httpStatus: 403 }, "PERMISSION"],
  ["axios forbidden", { response: { status: 403 } }, "PERMISSION"],
  ["Frappe exception", { exception: "frappe.exceptions.PermissionError: denied" }, "PERMISSION"],
  ["Frappe type", { exc_type: "PermissionError" }, "PERMISSION"],
  ["missing response", null, "INVALID"],
  ["missing installed flag", { dispatched: false }, "INVALID"],
  ["missing dispatch flag", { cloud_output_installed: false }, "INVALID"],
  ["non-boolean installed flag", { cloud_output_installed: 1, dispatched: false }, "INVALID"],
  ["non-boolean dispatch flag", { cloud_output_installed: true, dispatched: 0 }, "INVALID"],
  ["inconsistent legacy status", { cloud_output_installed: false, dispatched: true }, "INVALID"],
])("%s from the URY probe keeps the ticket retryable", async (label, response, expected) => {
  const call = callDouble();
  const get = call.get;
  call.get = (method, args) => {
    if (method !== dispatchMethod) return get(method, args);
    if (expected !== "INVALID") throw response;
    return response && { message: response };
  };
  const { printer, qz } = await makePrinter({ call });
  const code = `DISPATCH_CHECK_${expected}`;
  assert.deepEqual(await printer.process(ticket("LOOKUP")), { printed: false, code });
  assert.ok(call.calls.some(({ args }) => args.content === `[KOT-PRINT-FAILED] ${code}`));
  assert.equal(qz.calls.prints.length, 0);
  assert.deepEqual(printer.failed(), ["LOOKUP"]);
});

test("cloud ownership acquired during certificate retrieval fences the connected printer", async () => {
  const call = callDouble();
  const get = call.get;
  let release;
  let dispatched = false;
  call.get = async (method, args) => {
    if (method === dispatchMethod) return { message: { cloud_output_installed: true, dispatched } };
    if (method.endsWith("qz_certificate")) await new Promise(resolve => { release = resolve; });
    return get(method, args);
  };
  const { printer, qz } = await makePrinter({ call, qzDouble: qzDouble({ active: false }) });
  const job = printer.process(ticket("CONNECTING"));
  await new Promise(setImmediate);
  assert.equal(typeof release, "function");
  dispatched = true;
  release();
  assert.deepEqual(await job, { printed: false, cloudOwned: true });
  assert.equal(qz.calls.prints.length, 0);
  assert.deepEqual(printer.failed(), []);
});

function managerStation(printer, serverDeviceConfig, call) {
  const component = componentDefinition();
  const vm = {
    ...component.data(), production: "Kitchen", loggeduser: "Administrator",
    stationPrinter: printer, serverDeviceConfig, call, canManagePrintSettings: true,
  };
  for (const [name, method] of Object.entries(component.methods)) vm[name] = method.bind(vm);
  return vm;
}

async function printAlerts(vm) {
  const component = componentDefinition();
  const app = Vue.createSSRApp({
    ...component, props: [], data: () => ({ ...component.data(), loadingKots: false,
      printError: vm.printError, dispatchPermissionDenied: vm.dispatchPermissionDenied }), render,
  }).use(i18n);
  const board = document.createElement("div");
  board.innerHTML = await renderToString(app);
  return [...board.querySelectorAll('[role="alert"]')].map(node => node.textContent).join(" ");
}

test("dispatch permission denial explains how to recover and clears after retry", async () => {
  const call = callDouble();
  const get = call.get;
  call.get = (method, args) => {
    if (method === dispatchMethod) throw { httpStatus: 403 };
    return get(method, args);
  };
  const vm = managerStation(null, settings(), call);
  await vm.printKot(ticket("DENIED"));
  const alerts = await printAlerts(vm);
  assert.match(alerts, /permission/i);
  assert.match(alerts, /manager|administrator/i);
  call.get = (method, args) => method === dispatchMethod
    ? { message: { cloud_output_installed: true, dispatched: true } } : get(method, args);
  await vm.retryFailedPrints();
  assert.doesNotMatch(await printAlerts(vm), /permission/i);
});

test("dispatch denial and a different ticket's recording failure are both visible", async () => {
  const call = callDouble();
  const get = call.get;
  call.get = (method, args) => {
    if (method === dispatchMethod) throw { httpStatus: 403 };
    return get(method, args);
  };
  call.post = async (method, args) => {
    if (args.reference_name === "SECOND") throw Error("offline");
  };
  const vm = managerStation(null, settings(), call);
  await vm.printKot(ticket("FIRST"));
  await vm.printKot(ticket("SECOND"));
  const alerts = await printAlerts(vm);
  assert.match(alerts, /permission/i);
  assert.match(alerts, /Could not record the print outcome for SECOND/);
  call.get = (method, args) => method === dispatchMethod
    ? { message: { cloud_output_installed: true, dispatched: true } } : get(method, args);
  await vm.retryFailedPrints();
  const remaining = await printAlerts(vm);
  assert.doesNotMatch(remaining, /permission/i);
  assert.match(remaining, /Could not record the print outcome for SECOND/);
});

test.each([
  ["HTTP 403", { httpStatus: 403 }],
  ["axios forbidden", { response: { status: 403 } }],
  ["Frappe exception", { exception: "frappe.exceptions.PermissionError: denied" }],
  ["Frappe type", { exc_type: "PermissionError" }],
])("queue polling shows %s until the next successful refresh", async (_, error) => {
  const vm = managerStation(null, settings({ output_queue: "Q" }), {
    get: async () => { throw error; },
  });
  vm.visibleKots = [];
  vm.queueStatus = { queue: "Q", queue_status: "Active" };
  vm.deliveryByKot = { OLD: { status: "PRINTED" } };
  await vm.refreshQueueStatus();
  assert.equal(vm.queueStatusUnavailable, true);
  assert.equal(vm.queueStatus, null);
  assert.deepEqual(vm.deliveryByKot, {});
  vm.call.get = async () => ({ message: { queue: "Q", queue_status: "Active" } });
  await vm.refreshQueueStatus();
  assert.equal(vm.queueStatusUnavailable, false);
});

test("unrelated network errors and stale denials do not flag the current queue", async () => {
  const vm = managerStation(null, settings({ output_queue: "Q" }), {
    get: async () => { throw { httpStatus: 503 }; },
  });
  vm.visibleKots = [];
  await vm.refreshQueueStatus();
  assert.equal(vm.queueStatusUnavailable, false);
  vm.call.get = async () => {
    vm.applyStationDeviceConfig(settings({ output_queue: "NEW" }));
    throw { httpStatus: 403 };
  };
  await vm.refreshQueueStatus();
  assert.equal(vm.queueStatusUnavailable, false);
});

test("board shows an amber queue warning until status becomes readable", async () => {
  const config = settings({ output_queue: "Q" });
  const message = { KOT: [], station_device_config: config, queue_status_unavailable: true,
    queue_status_reason: "permission_denied" };
  const vm = managerStation(null, config, { get: async () => ({ message }) });
  vm.masonryLoading = () => {};
  await vm.fetchKOT();
  const component = componentDefinition();
  const board = () => renderToString(Vue.createSSRApp({
    ...component, props: [], data: () => ({ ...component.data(), queueStatusUnavailable: vm.queueStatusUnavailable,
      serverDeviceConfig: vm.serverDeviceConfig, loadingKots: false }), render,
  }).use(i18n));
  const html = await board();
  assert.match(html, /var\(--am-t\)[^>]*>[^<]*queue status[^<]*permission/i);
  vm.visibleKots = [];
  vm.call.get = async () => ({ message: { queue: "Q", queue_status: "Active" } });
  await vm.refreshQueueStatus();
  assert.doesNotMatch(await board(), /queue status unavailable/i);
});

test("a settings save disables the active printer and the next ticket without a snapshot", async () => {
  const saved = settings({ enabled: false, output_queue: "KITCHEN-Q" });
  const { printer, qz } = await makePrinter({ serverSettings: settings() });
  const vm = managerStation(printer, settings(), { post: async () => ({ message: saved }) });
  vm.stationSettings = settings({ enabled: false });
  await vm.savePrintSettings();
  await vm.printKot(ticket("NEXT"));
  assert.equal(qz.calls.prints.length, 0);
  assert.deepEqual(vm.serverDeviceConfig, saved);
  assert.equal(vm.stationPrinter.settings.outputQueue, "KITCHEN-Q");
});

test("cloud settings dialog skips discovery and direct discovery never touches QZ", async () => {
  const config = settings({ output_queue: "KITCHEN-Q" });
  const { printer, qz } = await makePrinter({ serverSettings: config, qzDouble: qzDouble({ active: false }) });
  const list = vi.spyOn(printer, "listPrinters");
  const vm = managerStation(printer, config, callDouble());
  await vm.openPrintSettings();
  assert.equal(vm.showPrintSettings, true);
  assert.equal(list.mock.calls.length, 0);
  assert.deepEqual(await printer.listPrinters(), []);
  assert.equal(qz.calls.connected, undefined);
  assert.deepEqual(qz.calls.finds, []);
});

test("late enable response cannot undo a newer disable for the same station", async () => {
  const { printer, qz } = await makePrinter({ serverSettings: settings() });
  let releaseEnable;
  const slowEnable = new Promise(resolve => { releaseEnable = resolve; });
  const vm = managerStation(printer, settings(), {
    post: async (_method, { config }) => {
      const saved = JSON.parse(config);
      if (saved.enabled) await slowEnable;
      return { message: saved };
    },
  });
  vm.stationSettings = settings();
  const enable = vm.savePrintSettings();
  vm.stationSettings = settings({ enabled: false });
  const disable = vm.savePrintSettings();
  await new Promise(setImmediate);
  releaseEnable();
  await Promise.all([enable, disable]);
  assert.equal(vm.serverDeviceConfig.enabled, false);
  await vm.printKot(ticket("AFTER-SAVES"));
  assert.equal(qz.calls.prints.length, 0);
});

test("a submitted disable fences tickets through stale snapshots and superseded save responses", async () => {
  const enabled = settings();
  const disabled = settings({ enabled: false });
  const { printer, qz } = await makePrinter({ serverSettings: enabled, now: () => Date.parse(enabled.enabledAt) });
  const replies = [];
  const vm = managerStation(printer, enabled, {
    post: () => new Promise(resolve => replies.push(resolve)),
    get: async () => ({ message: { KOT: [], station_device_config: enabled } }),
  });
  vm.masonryLoading = () => {};
  vm.stationSettings = enabled;
  const enable = vm.savePrintSettings();
  vm.stationSettings = disabled;
  const disable = vm.savePrintSettings();

  await vm.printKot(ticket("JUST-SUBMITTED"));
  await vm.fetchKOT();
  await vm.printKot(ticket("STALE-SNAPSHOT"));
  replies[0]({ message: enabled });
  await enable;
  await vm.printKot(ticket("SUPERSEDED-ENABLE"));
  const enabledWhilePending = printer.settings.enabled;
  await new Promise(setImmediate);
  replies[1]({ message: disabled });
  await disable;

  assert.equal(qz.calls.prints.length, 0);
  assert.equal(enabledWhilePending, false);
  assert.equal(vm.serverDeviceConfig.enabled, false);
});

test.each([false, true])("station saves reach the server in order even when enable fails=%s", async failEnable => {
  const enabled = settings();
  const { printer, qz } = await makePrinter({ serverSettings: enabled, now: () => Date.parse(enabled.enabledAt) });
  let releaseEnable;
  const networkDelay = new Promise(resolve => { releaseEnable = resolve; });
  let persisted = enabled;
  const submissions = [];
  const writes = [];
  let inFlight = 0;
  let peakInFlight = 0;
  const vm = managerStation(printer, enabled, {
    post: async (_method, { config }) => {
      const submitted = JSON.parse(config);
      submissions.push(submitted.enabled);
      inFlight++;
      peakInFlight = Math.max(peakInFlight, inFlight);
      try {
        if (submitted.enabled) {
          await networkDelay;
          if (failEnable) throw Error("Enable request failed");
        }
        persisted = submitted;
        writes.push(persisted.enabled);
        return { message: persisted };
      } finally {
        inFlight--;
      }
    },
    get: async () => ({ message: { KOT: [], station_device_config: persisted } }),
  });
  vm.masonryLoading = () => {};
  vm.stationSettings = enabled;
  const first = vm.savePrintSettings();
  vm.stationSettings = settings({ enabled: false });
  const second = vm.savePrintSettings();
  await new Promise(setImmediate);
  const startedBeforeEnableSettled = [...submissions];
  releaseEnable();
  await Promise.all([first, second]);

  await vm.fetchKOT();
  await vm.printKot(ticket("AFTER-SERVER-REFRESH"));
  assert.deepEqual({
    startedBeforeEnableSettled, peakInFlight, submissions, writes, persisted: persisted.enabled,
    refreshed: vm.serverDeviceConfig.enabled, prints: qz.calls.prints.length,
  }, {
    startedBeforeEnableSettled: [true], peakInFlight: 1, submissions: [true, false],
    writes: failEnable ? [false] : [true, false], persisted: false, refreshed: false, prints: 0,
  });
});

test("an accepted Enable that disconnects before commit cannot undo the acknowledged Disable", async () => {
  const enabled = settings();
  const disabled = settings({ enabled: false });
  const { printer, qz } = await makePrinter({ serverSettings: enabled, now: () => Date.parse(enabled.enabledAt) });
  let persisted = enabled;
  const revisions = new Map();
  const received = [];
  let finishEnable;
  function commit({ config, client_session_id, save_revision }) {
    if (client_session_id && save_revision <= (revisions.get(client_session_id) ?? 0)) {
      return { ...persisted, superseded: true };
    }
    revisions.set(client_session_id, save_revision);
    persisted = JSON.parse(config);
    return persisted;
  }
  const vm = managerStation(printer, enabled, {
    post: async (_method, args) => {
      received.push(args);
      if (received.length === 1) {
        finishEnable = () => commit(args);
        throw Error("Connection lost after request reached worker");
      }
      return { message: commit(args) };
    },
    get: async () => ({ message: { KOT: [], station_device_config: persisted } }),
  });
  vm.masonryLoading = () => {};
  vm.stationSettings = enabled;
  const enable = vm.savePrintSettings();
  vm.stationSettings = disabled;
  const disable = vm.savePrintSettings();
  await Promise.all([enable, disable]);
  const late = finishEnable();
  await vm.fetchKOT();
  await vm.printKot(ticket("AFTER-LATE-COMMIT"));

  assert.equal(qz.calls.prints.length, 0);
  assert.equal(late.superseded, true);
  assert.equal(persisted.enabled, false);
  assert.equal(vm.serverDeviceConfig.enabled, false);
  assert.deepEqual(received.map(request => request.save_revision), [1, 2]);
  assert.ok(typeof received[0].client_session_id === "string" && received[0].client_session_id.length);
  assert.equal(received[1].client_session_id, received[0].client_session_id);
});

test("a superseded save reply cannot re-enable this editor", async () => {
  const { printer, qz } = await makePrinter({ serverSettings: settings() });
  const vm = managerStation(printer, settings(), {
    post: async () => ({ message: { ...settings(), superseded: true } }),
  });
  vm.stationSettings = settings({ enabled: false });
  await vm.savePrintSettings();
  await vm.printKot(ticket("SUPERSEDED-REPLY"));
  assert.equal(qz.calls.prints.length, 0);
  assert.equal(vm.serverDeviceConfig.enabled, false);
});
