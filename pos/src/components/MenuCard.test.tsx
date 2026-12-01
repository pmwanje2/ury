import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import MenuCard from './MenuCard';
import { categoryAccentForCourse } from '../lib/category-accent';
import type { ItemAvailability } from '../lib/availability-api';

vi.mock('@ury/core', () => ({ formatCurrency: (amount: number) => `Rs. ${amount}` }));

const baseProps = {
  id: '1', name: 'Chicken Biryani', price: 250, item_image: null, course: 'Main Course', item: 'ITEM-BIRYANI',
};
const entry = (fields: Partial<ItemAvailability>): ItemAvailability => ({
  item_code: baseProps.item, sellable: true, available_qty: null, reason_code: 'AVAILABLE',
  stock_policy_mode: 'NATIVE', source: 'CATALOG', production_policy: null, company: 'C1', branch: 'B1',
  department: null, production_unit: null, warehouse: null, plan_qty: null, plan_remaining: null,
  fg_available: null, max_producible: null, blocking_component: null, as_of: '', ...fields,
});

describe('MenuCard availability gating', () => {
  it('compacts image-less tiles with a course accent', () => {
    render(<MenuCard {...baseProps} availabilityActions={{ canRestore: false, update: vi.fn() }} />);
    expect(screen.queryByText('CH')).toBeNull();
    expect(screen.getByRole('button', { name: baseProps.name })).toHaveClass('min-h-[88px]', 'border-s-4', categoryAccentForCourse(baseProps.course));
  });

  it('lets a cashier mark a dish sold out without adding it to an order', async () => {
    const update = vi.fn().mockResolvedValue(undefined);
    const onClick = vi.fn();
    render(<MenuCard {...baseProps} onClick={onClick} availability={entry({})}
      manageAvailability availabilityActions={{ canRestore: false, update }} />);
    expect(screen.queryByRole('button', {name:'Manage availability'})).toBeNull();
    await userEvent.click(screen.getByRole('button',{name:baseProps.name}));
    expect(screen.getByText('86')).toBeVisible();
    expect(update).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole('button', {name:'Confirm sold out'}));
    expect(update).toHaveBeenCalledExactlyOnceWith({ status: 'Sold Out' });
    expect(onClick).not.toHaveBeenCalled();
    expect(document.body.textContent).not.toMatch(/\b(?:URY|Frappe|ERPNext|Kamra)\b/i);
  });

  it('lets a manager restore a manually blocked card', async () => {
    const update = vi.fn().mockResolvedValue(undefined);
    render(<MenuCard {...baseProps} availability={entry({ sellable: false, reason_code: 'SOLD_OUT_MANUAL' })}
      manageAvailability availabilityActions={{ canRestore: true, update }} />);
    await userEvent.click(screen.getByRole('button',{name:baseProps.name}));
    expect(update).toHaveBeenCalledWith({ status: 'Available' });
  });
  it('keeps an unconstrained native item clickable with no chip', async () => {
    const onClick = vi.fn();
    render(<MenuCard {...baseProps} onClick={onClick} availability={entry({})} />);
    expect(screen.queryByText(/available|sold out/i)).not.toBeInTheDocument();
    await userEvent.click(screen.getByText('Chicken Biryani'));
    expect(onClick).toHaveBeenCalledTimes(1);
  });

  it('keeps the positive chip for unconstrained Tier 2 items', () => {
    render(<MenuCard {...baseProps} availability={entry({ stock_policy_mode: 'RESERVATION_CONTROLLED', source: 'PRODUCTION' })} />);
    expect(screen.getByText('Available')).toBeInTheDocument();
  });

  it('disables the card and shows the reason message for a PLAN_EXHAUSTED item', async () => {
    const onClick = vi.fn();
    render(<MenuCard {...baseProps} onClick={onClick} availability={entry({
      sellable: false, available_qty: 0, reason_code: 'PLAN_EXHAUSTED',
    })} />);
    expect(screen.getByText('Sold out')).toBeInTheDocument();
    await userEvent.click(screen.getByText('Chicken Biryani'));
    expect(onClick).not.toHaveBeenCalled();
  });
});

it.each([false,true])('keeps a manually sold-out tile blocked without restore permission (sellable=%s)', async sellable => {
  const update = vi.fn();
  const add = vi.fn();
  render(<MenuCard {...baseProps} manageAvailability availability={entry({sellable,manual_status:'Sold Out'})}
    availabilityActions={{canRestore:false,update}} onClick={add} />);
  const tile = screen.getByRole('button',{name:baseProps.name});
  expect(tile).toHaveAttribute('aria-disabled','true');
  await userEvent.click(tile);
  expect(update).not.toHaveBeenCalled();
  expect(add).not.toHaveBeenCalled();
});

it('cancels the sold-out confirmation without updating or adding an item', async () => {
  const update = vi.fn();
  const add = vi.fn();
  render(<MenuCard {...baseProps} manageAvailability availabilityActions={{canRestore:false,update}} onClick={add} />);
  await userEvent.click(screen.getByRole('button',{name:baseProps.name}));
  expect(screen.getByRole('dialog')).toHaveTextContent(baseProps.name);
  await userEvent.click(screen.getByRole('button',{name:'Cancel'}));
  expect(screen.queryByRole('dialog')).toBeNull();
  expect(update).not.toHaveBeenCalled();
  expect(add).not.toHaveBeenCalled();
});
