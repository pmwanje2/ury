import { useState } from 'react'
import type { ModifierGroupView } from './product-configurator'

interface Option {
  option_code: string
  label: string
  price_mode: string
  item?: string | null
  qty?: number
  unit_price?: number
  upcharge_item?: string | null
  replaces_bundle_item?: string | null
  is_default?: boolean
  available?: boolean
}
interface Group {
  name: string
  display_title?: string
  group_type?: 'Condiment' | 'Combo Choice'
  required?: boolean
  min_selections?: number
  max_selections?: number
  allowed_prefixes?: string[]
  allow_prefixes?: boolean
  options: Option[]
}
export interface MenuModifierFields {
  modifier_groups?: Group[]
  has_required_modifiers?: boolean
  prompt_on_add?: boolean
}
export interface ModifierLineFields {
  custom_modifiers_json?: string
  custom_bundle_overrides_json?: string
  custom_parent_line_key?: string
  custom_is_modifier?: number
  custom_modifier_group?: string
  custom_modifier_option?: string
  custom_modifier_prefix?: string
  custom_line_role?: string
}
export function modifierFields(row: ModifierLineFields): ModifierLineFields {
  const { custom_modifiers_json, custom_bundle_overrides_json, custom_parent_line_key, custom_is_modifier,
    custom_modifier_group, custom_modifier_option, custom_modifier_prefix, custom_line_role } = row
  return { custom_modifiers_json, custom_bundle_overrides_json, custom_parent_line_key, custom_is_modifier,
    custom_modifier_group, custom_modifier_option, custom_modifier_prefix, custom_line_role }
}
export interface ModifierConfiguration {
  summary?: string
  parent: ModifierLineFields
  children: (ModifierLineFields & { item: string; label: string; price: number; qty: number })[]
}
type Pick = { code: string; prefix: string }
export function useMenuModifiers(groups: Group[] = [], format = String as (amount: number) => string) {
  const [{ picked, prefixes }, setSelection] = useState<{
    picked: Record<string, Pick[]>; prefixes: Record<string, string>
  }>({ picked: {}, prefixes: {} })
  const configuration: ModifierConfiguration = { parent: {}, children: [] }
  const prep: Record<string, unknown>[] = []
  const overrides: Record<string, unknown>[] = []
  const views: ModifierGroupView[] = []
  const labels: string[] = []
  for (const group of groups) {
    const choices = picked[group.name] ?? group.options.filter(o => o.is_default && o.available !== false)
      .map(o => ({ code: o.option_code, prefix: '' }))
    const options = group.options.map(option => {
      const selection = choices.find(c => c.code === option.option_code)
      const price = option.unit_price ?? 0
      if (selection) {
        labels.push([selection.prefix, option.label, price ? `(+${format(price)})` : null].filter(Boolean).join(" "))
        const choice = { group: group.name, option_code: option.option_code, label: option.label, prefix: selection.prefix }
        const bundle = group.group_type === 'Combo Choice' || option.replaces_bundle_item
        if (bundle) overrides.push({ ...choice, slot_item: option.replaces_bundle_item,
          chosen_item: option.item || option.option_code, qty: option.qty || 1 })
        if (!bundle && (option.price_mode === 'Unpriced Prep' || (option.price_mode === 'Combo Upcharge' && option.unit_price === 0))) prep.push(choice)
        if (option.price_mode === 'Menu Item Price' || (option.price_mode === 'Combo Upcharge' && price > 0)) {
          configuration.children.push({ item: option.upcharge_item || option.item || option.option_code,
            label: option.label, price, qty: option.qty || 1, custom_is_modifier: 1,
            custom_line_role: option.price_mode === 'Combo Upcharge' ? 'Combo Upcharge' : 'Modifier',
            custom_modifier_group: group.name, custom_modifier_option: option.option_code, custom_modifier_prefix: selection.prefix })
        }
      }
      return { optionCode: option.option_code, label: option.label, priceLabel: price ? '+' + format(price) : null,
        prefix: selection?.prefix, selected: !!selection, isDefault: !!option.is_default, available: option.available !== false }
    })
    views.push({ name: group.name, displayTitle: group.display_title || group.name, groupType: group.group_type || 'Condiment',
      required: !!group.required || !!group.min_selections, minSelections: Math.max(Number(!!group.required), group.min_selections || 0),
      maxSelections: group.max_selections || 0, allowPrefixes: !!group.allow_prefixes, allowedPrefixes: group.allowed_prefixes || [],
      activePrefix: prefixes[group.name], selectedCount: choices.length, options })
  }
  configuration.summary = labels.join(' · ')
  if (prep.length) configuration.parent.custom_modifiers_json = JSON.stringify(prep)
  if (overrides.length) configuration.parent.custom_bundle_overrides_json = JSON.stringify(overrides)
  function toggle(name: string, code: string) {
    const group = views.find(g => g.name === name)
    if (!group?.options.some(o => o.optionCode === code && o.available)) return
    setSelection(previous => {
      const current = previous.picked[name] ?? group.options.filter(o => o.isDefault && o.available)
        .map(o => ({ code: o.optionCode, prefix: '' }))
      const choice = { code, prefix: previous.prefixes[name] || '' }
      let next = current.filter(c => c.code !== code)
      if (!current.some(c => c.code === code && c.prefix === choice.prefix)) {
        if (group.maxSelections === 1) next = []
        if (group.maxSelections && next.length >= group.maxSelections) return previous
        next.push(choice)
      }
      return { picked: { ...previous.picked, [name]: next }, prefixes: { ...previous.prefixes, [name]: '' } }
    })
  }
  return { views, configuration, toggle, incomplete: views.some(g => g.selectedCount < g.minSelections),
    prefix: (name: string, value: string | null) => setSelection(previous => ({
      ...previous, prefixes: { ...previous.prefixes, [name]: value || '' },
    })),
    reset: () => setSelection({ picked: {}, prefixes: {} }) }
}
