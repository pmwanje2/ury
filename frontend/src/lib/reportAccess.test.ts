import { describe, expect, it } from 'vitest';
import { canAccessDayClose, canSeeCost, isDayCloseDenied, isProfitabilityDenied, resolveProfitabilityTier } from './reportAccess';

const cases: [string[], string, boolean][] = [
  [['Administrator'], 'FULL', true],
  [['System Manager'], 'FULL', true],
  [['Finance', 'URY Cashier'], 'FULL', false],
  [['Finance Manager', 'URY Manager'], 'FULL', true],
  [['URY Finance'], 'FULL', false],
  [['Inventory Manager'], 'FULL', false],
  [['URY Manager', 'URY Cashier'], 'BRANCH_MANAGER', true],
  [['Department Manager', 'URY Manager'], 'BRANCH_MANAGER', true],
  [['URY Captain', 'Department Manager'], 'DEPT_MANAGER', false],
  [['URY Department Manager', 'Chef'], 'DEPT_MANAGER', false],
  ...['Chef', 'URY Chef', 'Production', 'URY Production'].map(
    (role): [string[], string, boolean] => [[role, 'URY Cashier'], 'QUANTITY_ONLY', false],
  ),
  [['URY Admin', 'URY Cashier'], 'NO_ACCESS', true],
  [['Manager'], 'NO_ACCESS', true],
  [['URY Cashier'], 'NO_ACCESS', false],
  [['URY Captain'], 'NO_ACCESS', false],
  [['Cashier', 'Captain'], 'NO_ACCESS', false],
  [['Guest'], 'NO_ACCESS', false],
  [[], 'NO_ACCESS', false],
];

describe('report access', () => {
  it.each(cases)('%j resolves to %s with day close %s', (roles, expectedTier, dayClose) => {
    const tier = resolveProfitabilityTier(roles);
    expect(tier).toBe(expectedTier);
    expect(isProfitabilityDenied(tier)).toBe(expectedTier === 'NO_ACCESS');
    expect(canSeeCost(tier)).toBe(['FULL', 'BRANCH_MANAGER', 'DEPT_MANAGER'].includes(expectedTier));
    expect(canAccessDayClose(roles)).toBe(dayClose);
    expect(isDayCloseDenied(roles)).toBe(!dayClose);
  });
});
