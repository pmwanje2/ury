import { buildComboChoice, repeatComboChoices } from './combo-choice';
import type { ModifierGroup, ModifierOption, SelectedModifier } from './menu-api';
import type { MenuItem, OrderItem } from '../store/pos-store';

export function hasModifierGroups(item: MenuItem) {
  return Boolean(item.modifier_groups?.length || item.has_modifiers || item.has_required_modifiers || item.is_combo_meal);
}

export function pricedCondiment(
  group: ModifierGroup, option: ModifierOption, quantity: number, course: string, prefix?: string | null,
): OrderItem {
  const code = option.item || option.option_code;
  return {
    id: code, item: code, name: option.label, item_name: option.label,
    image: null, price: Number(option.unit_price || 0), quantity: quantity * (option.qty || 1),
    course: course || '', special_dish: 0, tax_rate: 0, isModifier: true, lineRole: 'Modifier',
    modifierGroup: group.name, modifierOption: option.option_code, modifierPrefix: prefix || null,
    inheritParentRouting: group.inherit_parent_routing, hideUnpricedOnReceipt: false,
  };
}

export function prepChoice(group: ModifierGroup, option: ModifierOption, prefix?: string | null): SelectedModifier {
  return {
    group: group.name, option_code: option.option_code, label: option.label, prefix: prefix || null,
    price_mode: option.price_mode, hide_on_receipt: group.hide_unpriced_on_receipt ? 1 : 0,
  };
}

function currentCondiment(
  item: MenuItem, groupName: string | null | undefined, code: string | null | undefined,
  mode: ModifierOption['price_mode'], prefix?: string | null,
) {
  const group = item.modifier_groups?.find(group => group.name === groupName);
  const option = group?.options.find(option => option.option_code === code);
  if (!group || !option || option.available === false || option.price_mode !== mode ||
      group.group_type === 'Combo Choice' || option.replaces_bundle_item) return null;
  const currentPrefix = prefix && group.allow_prefixes
    ? group.allowed_prefixes.find(value => value.toLowerCase() === prefix.toLowerCase()) : null;
  if (prefix && !currentPrefix) return null;
  return { group, option, prefix: currentPrefix };
}

export function validSelectionCount(group: ModifierGroup, count: number) {
  const minimum = Math.max(group.min_selections || 0, group.required ? 1 : 0);
  const maximum = group.max_selections || 0;
  return count >= minimum && (maximum <= 0 || count <= maximum);
}

export function repeatModifiers(parent: OrderItem, item: MenuItem, linked: OrderItem[]) {
  const combo = repeatComboChoices(parent, item, linked.filter(row => row.lineRole === 'Combo Upcharge'));
  if (!combo) return null;
  const pricedRows = linked.filter(row => row.lineRole !== 'Combo Upcharge');
  const selectedModifiers: SelectedModifier[] = [];
  const children: OrderItem[] = [];
  const prepChoices = [
    ...(parent.selectedModifiers || []),
    ...combo.condimentFees.map(row => ({
      group: row.modifierGroup, option_code: row.modifierOption,
      prefix: row.modifierPrefix, price_mode: 'Combo Upcharge' as const,
    })),
  ];
  for (const saved of prepChoices) {
    const mode = saved.price_mode === 'Combo Upcharge' ? 'Combo Upcharge' : 'Unpriced Prep';
    const match = currentCondiment(item, saved.group, saved.option_code, mode, saved.prefix);
    if (!match) return null;
    const { group, option, prefix } = match;
    const fee = mode === 'Combo Upcharge' && buildComboChoice(group, option, parent.quantity, item.course, prefix).fee;
    if (fee) children.push(fee);
    else selectedModifiers.push(prepChoice(group, option, prefix));
  }
  for (const row of pricedRows) {
    const match = currentCondiment(item, row.modifierGroup, row.modifierOption, 'Menu Item Price', row.modifierPrefix);
    if (!match) return null;
    children.push(pricedCondiment(match.group, match.option, parent.quantity, item.course, match.prefix));
  }
  // Count each choice once, regardless of portion size, parent quantity or combo fee rows.
  const selections = [
    ...selectedModifiers.map(choice => choice.group),
    ...children.map(child => child.modifierGroup),
    ...combo.overrides.map(choice => choice.group),
  ];
  if (item.modifier_groups?.some(group =>
    !validSelectionCount(group, selections.filter(name => name === group.name).length))) return null;
  return { selectedModifiers, bundleOverrides: combo.overrides, children: [...combo.fees, ...children] };
}
