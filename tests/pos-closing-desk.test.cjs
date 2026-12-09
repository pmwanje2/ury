const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const { resolve } = require('node:path');
const { test } = require('node:test');
const vm = require('node:vm');
const { Emitter } = require('@socket.io/component-emitter');

for (const withSubClosing of [false, true]) {
    test(withSubClosing ? 'Sub POS Closing still receives completion before and after closing form cleanup'
        : 'background failure refreshes masked status and detaches when Desk hides the form',
    () => checkRealtime(withSubClosing));
}

async function checkRealtime(withSubClosing) {
    const event = 'closing_process_complete';
    const socket = new Emitter();
    const realtime = { socket, on: (e, fn) => socket.on(e, fn), off: (e, fn) => socket.off(e, fn) };
    const displayed = [];
    const buttons = new Map();
    const requests = [];
    let handlers, reloads = 0, subEvents = 0;
    if (withSubClosing) realtime.on(event, () => { subEvents++; });
    const frm = {
        doc: {name: 'close-A', pos_opening_entry: 'open-A', docstatus: 2, status: 'Queued', error_message: ''},
        set_query() {},
        async reload_doc() { reloads++; this.doc.error_message = 'Private amount 993750'; },
        add_custom_button(label, fn) { buttons.set(label, fn); },
        remove_custom_button(label) { buttons.delete(label); },
        refresh_field() {},
    };
    // ERPNext registers an anonymous listener in its POS Closing Entry onload.
    const nativeLoad = [() => realtime.on(event, async () => {
        await frm.reload_doc();
        displayed.push(frm.doc.error_message);
    })];
    const frappe = {
        realtime, ui: {form: {get_event_handler_list: (_, key) => key === 'onload' ? nativeLoad : [], on: (_, h) => { handlers = h; }}},
        user: {has_role: () => false},
        msgprint: value => displayed.push(value), show_alert: value => displayed.push(value),
        call: async options => {
            requests.push(options);
            const response = {message: {pos_opening_entry: 'open-A', existing_closing: {
                name: 'close-A', status: 'Failed', error_message: 'A manager can review the details.', can_retry: true,
            }}};
            options.callback?.(response);
            return response;
        },
    };
    vm.runInNewContext(readFileSync(resolve(__dirname, '../ury/public/js/pos_closing_entry.js'), 'utf8'),
        {frappe, __: text => text, cur_frm: frm});
    for (const load of nativeLoad) await load(frm);
    await handlers.onload?.(frm);
    await handlers.refresh(frm);
    await handlers.refresh(frm);
    requests.length = 0;
    await Promise.all(socket.listeners(event).map(fn => fn({})));
    assert.equal(reloads, 0);
    assert.equal(requests.length, 1);
    assert.equal(requests[0].method, 'ury.ury_pos.till_controls.get_till_close_status');
    assert.equal(requests[0].type, 'GET');
    assert.equal(requests[0].args.pos_closing_entry, 'close-A');
    assert.equal(requests[0].args.pos_opening_entry, 'open-A');
    assert.equal(frm.doc.status, 'Failed');
    assert.equal(frm.doc.error_message, 'A manager can review the details.');
    assert.ok(buttons.has('Retry'));
    assert.doesNotMatch(JSON.stringify(displayed), /993750/);
    await handlers.on_hide?.(frm);
    assert.equal(subEvents, Number(withSubClosing));
    socket.emit(event);
    assert.equal(subEvents, 2 * Number(withSubClosing));
    assert.equal(socket.listeners(event).length, Number(withSubClosing));
}

for (const canRetry of [false, true]) {
    test(`initial failed form waits for server retry authority (can_retry=${canRetry})`, async () => {
        const buttons = new Map();
        const calls = [];
        const frm = {
            doc: {name: 'close-A', pos_opening_entry: 'open-A', docstatus: 1, status: 'Failed'},
            add_custom_button(label, fn) { buttons.set(label, fn); },
            remove_custom_button(label) { buttons.delete(label); },
            refresh_field() {},
        };
        let handlers;
        const frappe = {
            realtime: {on() {}, off() {}}, ui: {form: {get_event_handler_list: () => [], on: (_, h) => { handlers = h; }}},
            user: {has_role: () => false},
            call(options) { calls.push(options); },
        };
        vm.runInNewContext(readFileSync(resolve(__dirname, '../ury/public/js/pos_closing_entry.js'), 'utf8'),
            {frappe, __: text => text});
        await handlers.onload(frm);
        // ERPNext adds its own button on refresh before the URY handler runs.
        frm.add_custom_button('Retry', () => {});
        await handlers.refresh(frm);
        assert.equal(buttons.has('Retry'), false);
        assert.equal(calls.length, 1);
        assert.equal(calls[0].method, 'ury.ury_pos.till_controls.get_till_close_status');
        assert.equal(calls[0].args.pos_closing_entry, frm.doc.name);
        calls[0].callback({message: {existing_closing: {name: frm.doc.name, status: 'Failed',
            error_message: 'A manager can review the details.', can_retry: canRetry}}});
        assert.equal(buttons.has('Retry'), canRetry);
    });
}

test('a blind Desk draft disables editing and saving on refresh', () => {
    let handlers, readOnly = false, saveDisabled = false;
    const frm = {
        doc: {name: 'close-A', docstatus: 0, __onload: {ury_blind_close_read_only: true}},
        set_read_only() { readOnly = true; }, disable_save() { saveDisabled = true; },
        remove_custom_button() {},
    };
    const frappe = {realtime: {on() {}}, ui: {form: {get_event_handler_list: () => [], on: (_, h) => { handlers = h; }}}};
    vm.runInNewContext(readFileSync(resolve(__dirname, '../ury/public/js/pos_closing_entry.js'), 'utf8'),
        {frappe, __: text => text});
    handlers.refresh(frm);
    assert.ok(readOnly && saveDisabled);
});

for (const blind of [true, false]) {
    test(`new Desk opening selection waits for financial-read authority (blind=${blind})`, async () => {
        let resolvePolicy;
        const reads = [];
        const fields = ['pos_invoices', 'sales_invoices', 'payment_reconciliation', 'taxes'];
        const doc = {__islocal: 1, pos_opening_entry: 'OPEN', pos_profile: 'Till'};
        for (const field of fields) doc[field] = [{amount: 4200}];
        let readOnly = false, saveDisabled = false;
        const frm = {
            doc, is_new: () => true,
            clear_table(field) { doc[field] = []; }, refresh_field() {},
            set_read_only() { readOnly = true; }, disable_save() { saveDisabled = true; },
        };
        const events = {pos_opening_entry: [() => reads.push('opening balances', 'invoice payments')]};
        const form = {
            get_event_handler_list: (_, event) => events[event] ||= [],
            on(_, handlers) {
                for (const [event, fn] of Object.entries(handlers)) (events[event] ||= []).push(fn);
            },
        };
        const frappe = {ui: {form}, call(options) {
            assert.equal(options.method, 'ury.ury.class_overrides.pos_closing_entry.is_new_closing_read_only');
            assert.equal(options.args.pos_opening_entry, 'OPEN');
            return new Promise(resolve => {
                resolvePolicy = () => {
                    options.callback?.({message: blind});
                    resolve({message: blind});
                };
            });
        }};
        vm.runInNewContext(readFileSync(resolve(__dirname, '../ury/public/js/pos_closing_entry.js'), 'utf8'),
            {frappe, __: text => text});
        const pending = events.pos_opening_entry.map(fn => fn(frm));
        assert.deepEqual(reads, []);
        resolvePolicy();
        await Promise.all(pending);
        assert.deepEqual(reads, blind ? [] : ['opening balances', 'invoice payments']);
        if (blind) {
            for (const field of fields) assert.equal(doc[field].length, 0);
            assert.ok(readOnly && saveDisabled);
        }
    });
}
