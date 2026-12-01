import { act, renderHook } from '@testing-library/react'
import { expect, it } from 'vitest'
import { useMenuModifiers } from './menu-modifiers'

const group = { name: 'Sides', max_selections: 2, options: [
  { option_code: 'SLAW', label: 'Slaw', price_mode: 'Combo Upcharge', unit_price: 0 },
  { option_code: 'PICKLES', label: 'Pickles', price_mode: 'Unpriced Prep' },
] }

it('serializes an included condiment in prep', () => {
  const { result } = renderHook(() => useMenuModifiers([group]))
  act(() => result.current.toggle('Sides', 'SLAW'))
  expect(result.current.configuration.parent.custom_modifiers_json).toContain('SLAW')
  expect(result.current.configuration.children).toEqual([])
})

it('preserves both selections across batched taps', () => {
  const { result } = renderHook(() => useMenuModifiers([group]))
  act(() => {
    result.current.toggle('Sides', 'SLAW')
    result.current.toggle('Sides', 'PICKLES')
  })
  expect(result.current.views[0].selectedCount).toBe(2)
})
