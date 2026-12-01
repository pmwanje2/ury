import { expect, it } from 'vitest';
import { clampPaneWidth, dragWidth, paneMaxWidth, readSidePaneLayout, writeSidePaneLayout } from './side-pane';

it('caps width to the viewport without snapping shut', () => {
  expect([320, 1024, 1920].map(paneMaxWidth)).toEqual([192, 286, 360]);
  expect(clampPaneWidth(10, 1024)).toBe(192);
  expect(clampPaneWidth(400, 1024)).toBe(286);
  expect(dragWidth(224, 100, 130, true)).toBe(194);
});

it('rejects invalid storage and round trips valid layouts', () => {
  localStorage.setItem('test-pane', '{"width":"300","collapsed":1}');
  expect(readSidePaneLayout('test-pane')).toEqual({width:224, collapsed:false});
  writeSidePaneLayout('test-pane', {width:300, collapsed:true});
  expect(readSidePaneLayout('test-pane')).toEqual({width:300, collapsed:true});
});
