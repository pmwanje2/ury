(() => {
    const event = 'closing_process_complete';
    const subscriptions = new WeakMap();

    function detach(frm) {
        const active = subscriptions.get(frm);
        if (!active) return;
        frappe.realtime.off(event, active.listener);
        subscriptions.delete(frm);
    }

    function updateRetryButton(frm, active) {
        frm.remove_custom_button(__('Retry'));
        if (frm.doc.docstatus > 0 && frm.doc.status === 'Failed' && active.canRetry) {
            frm.add_custom_button(__('Retry'), () => requestStatus(frm, active, true));
        }
    }

    function requestStatus(frm, active, retry) {
        if (subscriptions.get(frm) !== active || frm.doc.name !== active.name || !frm.doc.docstatus) return;
        const request = ++active.request;
        return frappe.call({
            method: retry ? 'ury.ury_pos.till_controls.retry_till_close' : 'ury.ury_pos.till_controls.get_till_close_status',
            type: retry ? 'POST' : 'GET',
            args: {pos_opening_entry: frm.doc.pos_opening_entry, pos_closing_entry: active.name},
            freeze: retry,
            callback({ message }) {
                const closing = message?.existing_closing;
                if (subscriptions.get(frm) !== active || request !== active.request ||
                    frm.doc.name !== active.name || closing?.name !== active.name) return;
                frm.doc.status = closing.status;
                frm.doc.error_message = closing.error_message || '';
                frm.refresh_field('status');
                frm.refresh_field('error_message');
                active.canRetry = closing.can_retry === true;
                updateRetryButton(frm, active);
                if (retry) frappe.show_alert({message: __('Retry request processed.'), indicator: 'blue'});
            },
        });
    }

    function setDeskReadOnly(frm) {
        frm.set_read_only();
        frm.disable_save();
    }

    function clearDraftAmounts(frm) {
        for (const field of ['payment_reconciliation', 'pos_invoices', 'sales_invoices', 'taxes']) {
            frm.clear_table(field);
            frm.refresh_field(field);
        }
        for (const field of ['grand_total', 'net_total', 'total_taxes_and_charges', 'total_quantity']) {
            frm.doc[field] = 0;
            frm.refresh_field(field);
        }
    }

    function applyDeskAccess(frm, loadOpening) {
        const doc = frm.doc;
        if (doc.__onload?.ury_blind_close_read_only) {
            setDeskReadOnly(frm);
            return;
        }
        if (!doc.__islocal) return loadOpening?.(frm);

        const profile = doc.pos_profile;
        const opening = doc.pos_opening_entry;
        if (loadOpening) clearDraftAmounts(frm);
        if (!profile && !opening) return;

        const isCurrent = () => frm.doc === doc && doc.pos_profile === profile && doc.pos_opening_entry === opening;
        const lockCurrentDraft = () => {
            if (isCurrent()) {
                clearDraftAmounts(frm);
                setDeskReadOnly(frm);
            }
        };
        return frappe.call({
            method: 'ury.ury.class_overrides.pos_closing_entry.is_new_closing_read_only',
            type: 'GET',
            args: {pos_profile: profile, pos_opening_entry: opening},
            callback: ({message}) => {
                if (message !== false) lockCurrentDraft();
                else if (isCurrent()) loadOpening?.(frm);
            },
            error: lockCurrentDraft,
        });
    }

    function attach(frm) {
        let active = subscriptions.get(frm);
        if (active && active.name === frm.doc.name) return active;
        detach(frm);
        active = {name: frm.doc.name, request: 0, canRetry: false};
        active.listener = () => requestStatus(frm, active, false);
        subscriptions.set(frm, active);
        frappe.realtime.on(event, active.listener);
        if (frm.doc.docstatus > 0 && ['Failed', 'Queued'].includes(frm.doc.status)) {
            requestStatus(frm, active, false);
        }
        return active;
    }

    // Replace ERPNext's standard onload before it registers its anonymous
    // reload listener. Preserve its form defaults and other apps' handlers.
    const onloadHandlers = frappe.ui.form.get_event_handler_list('POS Closing Entry', 'onload');
    onloadHandlers[0] = frm => {
        frm.ignore_doctypes_on_cancel_all = ['POS Invoice Merge Log', 'Sales Invoice'];
        frm.set_query('pos_opening_entry', () => ({filters: {status: 'Open', docstatus: 1}}));
        if (frm.doc.docstatus === 0 && !frm.doc.amended_from) {
            frm.set_value('period_end_date', frappe.datetime.now_datetime());
        }
        if (frm.doc.docstatus === 1) {
            if (!frm.doc.posting_date) frm.set_value('posting_date', frappe.datetime.nowdate());
            if (!frm.doc.posting_time) frm.set_value('posting_time', frappe.datetime.now_time());
        }
    };

    // ERPNext registers its opening selector first. Gate that handler before it
    // can start either financial RPC, leaving other form extensions registered.
    const nativeOpening = frappe.ui.form.get_event_handler_list('POS Closing Entry', 'pos_opening_entry').shift();
    frappe.ui.form.on('POS Closing Entry', {
        pos_opening_entry: frm => applyDeskAccess(frm, nativeOpening),
        onload(frm) {
            detach(frm);
            attach(frm);
        },
        on_hide: detach,
        pos_profile: frm => applyDeskAccess(frm),
        refresh(frm) {
            applyDeskAccess(frm);
            updateRetryButton(frm, attach(frm));
            if (frm.doc.docstatus !== 1) return;
            const canPushTips =
                frappe.user.has_role('HR Manager') || frappe.user.has_role('Accounts Manager');
            if (!canPushTips) return;
            const pendingRows = (frm.doc.custom_tip_declarations || []).filter(
                (row) => flt(row.net_tips_payable) > 0 && row.employee && !row.custom_additional_salary_ref
            );
            if (!pendingRows.length) return;
            frm.add_custom_button(__('Create Tip Additional Salaries'), () => {
                frappe.prompt(
                    [
                        {
                            fieldname: 'salary_component',
                            fieldtype: 'Data',
                            label: __('Tips Payroll Component (optional override)'),
                            description: __('Leave blank to use the POS Profile configured Tips Payroll Component.'),
                        },
                    ],
                    (values) => {
                        frappe.call({
                            method: 'ury.ury_pos.tips_declaration.create_tip_additional_salaries',
                            args: {
                                pos_closing_entry: frm.doc.name,
                                salary_component: values.salary_component || undefined,
                            },
                            freeze: true,
                            callback(r) {
                                const created = (r.message && r.message.created) || [];
                                frappe.show_alert({
                                    message: __('Created {0} Draft Additional Salary record(s).', [created.length]),
                                    indicator: 'green',
                                });
                                frm.reload_doc();
                            },
                        });
                    },
                    __('Create Tip Additional Salaries'),
                    __('Create')
                );
            });
        },
    });
})();
