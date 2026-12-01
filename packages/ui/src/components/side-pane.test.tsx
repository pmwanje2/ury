import { fireEvent, render, screen } from '@testing-library/react';
import { expect, it, vi } from 'vitest';
import { SidePane, SidePaneItem } from '../index';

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

it.each(['ctrlKey','metaKey'] as const)('resets for a new operator and expands on a narrow viewport (%s)', modifier => {
  const view = (user:string) => <SidePane id={modifier} user={user} title="Courses"><SidePaneItem icon="X" label="Sides" /></SidePane>;
  const {rerender} = render(view('first'));
  fireEvent.keyDown(screen.getByRole('separator'),{[modifier]:true,shiftKey:true,key:'P'});
  expect(screen.getByRole('button',{name:'Expand'})).toBeInTheDocument();
  rerender(view('second'));
  expect(screen.getByRole('separator')).toHaveAttribute('aria-valuenow','224');
  rerender(view('first'));
  const previous = window.innerWidth;
  try {
    window.innerWidth=768;
    fireEvent(window,new Event('resize'));
    expect(screen.queryByRole('button',{name:'Expand'})).toBeNull();
    expect(screen.getByRole('complementary')).toHaveAttribute('data-collapsed','false');
  } finally { window.innerWidth=previous; fireEvent(window,new Event('resize')); }
});

it('cycles the three desktop widths and reverses horizontal keys in RTL', () => {
  render(<div dir="rtl"><SidePane id="rtl" title="Courses">Items</SidePane></div>);
  const handle=screen.getByRole('separator');
  for(const width of ['286','192','224']) {
    fireEvent.doubleClick(handle);
    expect(handle).toHaveAttribute('aria-valuenow',width);
  }
  fireEvent.keyDown(handle,{key:'ArrowRight'});
  expect(handle).toHaveAttribute('aria-valuenow','214');
});

it('clamps a drag, persists only at release and restores body styles on unmount', () => {
  const view = render(<SidePane id="pointer" title="Courses">Items</SidePane>);
  const handle = screen.getByRole('separator');
  // MouseEvent supplies clientX in environments without a native PointerEvent.
  const pointer = (kind:string,x:number) => {
    const event = new MouseEvent(kind,{bubbles:true,clientX:x});
    Object.defineProperty(event,'pointerId',{value:1});
    fireEvent(handle,event);
  };
  const writes = vi.spyOn(Storage.prototype,'setItem');
  pointer('pointerdown',100);
  pointer('pointermove',0);
  expect(localStorage.getItem('ury:side-pane:v1:pointer:device')).toBeNull();
  pointer('pointerup',0);
  expect(writes).toHaveBeenCalledTimes(1);
  expect(handle).toHaveAttribute('aria-valuenow','192');
  expect(JSON.parse(localStorage.getItem('ury:side-pane:v1:pointer:device')!)).toEqual({width:192,collapsed:false});
  pointer('pointerdown',100);
  expect(document.body.style.cursor).toBe('col-resize');
  view.unmount();
  expect(document.body.style.cursor).toBe('');
  expect(document.body.style.userSelect).toBe('');
  expect(writes).toHaveBeenCalledTimes(1);
  writes.mockRestore();
});
