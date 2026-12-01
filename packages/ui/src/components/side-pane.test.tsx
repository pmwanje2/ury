import { fireEvent, render, screen } from '@testing-library/react';
import { expect, it } from 'vitest';
import { SidePane, SidePaneItem } from './side-pane';

it('resizes by keyboard and preserves item names when collapsed', () => {
  render(<SidePane id="test" title="Courses"><SidePaneItem icon="B" label="Breakfast" count={15} /></SidePane>);
  const handle = screen.getByRole('separator');
  fireEvent.keyDown(handle, {key:'End'});
  expect(handle).toHaveAttribute('aria-valuenow','286');
  fireEvent.keyDown(handle, {key:'ArrowLeft', shiftKey:true});
  expect(handle).toHaveAttribute('aria-valuenow','192');
  fireEvent.click(screen.getByRole('button',{name:'Collapse'}));
  expect(screen.queryByRole('separator')).toBeNull();
  expect(screen.getByRole('button',{name:'Breakfast 15'})).toHaveAttribute('title','Breakfast');
});
