import { render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { initI18n } from '../src/i18n';
import SplitInvoiceDetails from '../src/captain/components/SplitInvoiceDetails';

vi.mock('../src/lib/invoice-api', () => ({ getPOSInvoiceItems: vi.fn() }));

const items = [{ name: 'ROW-1', item_name: 'Soup', qty: 1, rate: 10, price_list_rate: 10, amount: 10 }];

describe('SplitInvoiceDetails guest subtitle', () => {
  it('does not repeat a customer the guest label already names', () => {
    render(<SplitInvoiceDetails onClose={vi.fn()} loadedItems={items} invoice={{
      name: 'INV-B', custom_guest_label: 'Dr. Elena Rostova (Rm 408)', customer_name: 'Dr. Elena Rostova', customer: 'CUST-0001',
    }} />);
    expect(screen.getByText('Dr. Elena Rostova (Rm 408)')).toBeInTheDocument();
    expect(document.body.textContent).not.toContain('(Rm 408) · Dr. Elena Rostova');
  });

  it('keeps both when the label and the customer differ', () => {
    render(<SplitInvoiceDetails onClose={vi.fn()} loadedItems={items} invoice={{
      name: 'INV-B', custom_guest_label: 'Susan', customer_name: 'Walk In', customer: 'Walk In',
    }} />);
    expect(screen.getByText('Susan · Walk In')).toBeInTheDocument();
  });

  it('keeps the billed customer when the label only mentions it', () => {
    render(<SplitInvoiceDetails onClose={vi.fn()} loadedItems={items} invoice={{
      name: 'INV-B', custom_guest_label: 'Not Acme - Bob pays cash', customer_name: 'Acme', customer: 'CUST-0042',
    }} />);
    expect(screen.getByText('Not Acme - Bob pays cash · Acme')).toBeInTheDocument();
  });

  it('names the customer instead of repeating its id as the label', () => {
    render(<SplitInvoiceDetails onClose={vi.fn()} loadedItems={items} invoice={{
      name: 'INV-B', custom_guest_label: 'CUST-0001', customer_name: 'Dr. Elena Rostova', customer: 'CUST-0001',
    }} />);
    expect(screen.getByText('Dr. Elena Rostova')).toBeInTheDocument();
    expect(document.body.textContent).not.toContain('CUST-0001 ·');
  });
});

it('labels remaining discrete portions and preserves weighed decimals', async () => {
  await initI18n('en');
  const lines = [
    {...items[0], qty:0.5, uom:'Glass', item_name:'Wine'},
    {...items[0], name:'ROW-2', qty:0.6, uom:'kg', item_name:'Fruit', custom_origin_invoice_item:'original'},
  ];
  render(<SplitInvoiceDetails invoice={{name:'A',custom_split_group:'G'}} loadedItems={lines} onClose={vi.fn()}/>);
  expect(screen.getAllByRole('listitem')[0]).toHaveTextContent('Shared ½');
  expect(screen.getAllByRole('listitem')[1]).toHaveTextContent('0.6 × Fruit');
  expect(screen.getAllByRole('listitem')[1]).not.toHaveTextContent('Shared');
});
