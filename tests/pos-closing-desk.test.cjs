const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const { resolve } = require('node:path');
const { test } = require('node:test');
const vm = require('node:vm');
const { Emitter } = require('@socket.io/component-emitter');

test('background failure refreshes masked status and detaches when Desk hides the form', async () => {
    const event = 'closing_process_complete';
    const socket = new Emitter();
    const realtime = { socket, on: (e, fn) => socket.on(e, fn), off: (e, fn) => socket.off(e, fn) };
    const displayed = [];
    const buttons = new Map();
    const requests = [];
    let handlers, reloads = 0;
    const frm = {
        doc: {name: 'close-A', pos_opening_entry: 'open-A', docstatus: 2, status: 'Queued', error_message: ''},
        async reload_doc() { reloads++; this.doc.error_message = 'Private amount 993750'; },
        add_custom_button(label, fn) { buttons.set(label, fn); },
        remove_custom_button(label) { buttons.delete(label); },
        refresh_field() {},
    };
    // ERPNext registers an anonymous listener in its POS Closing Entry onload.
    realtime.on(event, async () => {
        await frm.reload_doc();
        displayed.push(frm.doc.error_message);
    });
    const frappe = {
        realtime, ui: {form: {on: (_, h) => { handlers = h; }}},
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
    assert.equal(socket.listeners(event).length, 0);
});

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
            realtime: {on() {}, off() {}}, ui: {form: {on: (_, h) => { handlers = h; }}},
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
    const frappe = {realtime: {on() {}}, ui: {form: {on: (_, h) => { handlers = h; }}}};
    vm.runInNewContext(readFileSync(resolve(__dirname, '../ury/public/js/pos_closing_entry.js'), 'utf8'),
        {frappe, __: text => text});
    handlers.refresh(frm);
    assert.ok(readOnly && saveDisabled);
});
