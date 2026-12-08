// Mirrors ury_department_profitability._resolve_access. The server validates
// branch and department assignments before returning scoped report data.
const profitabilityRoles = {
  FULL: ['Administrator', 'System Manager', 'Finance', 'Finance Manager', 'URY Finance', 'Inventory Manager'],
  BRANCH_MANAGER: ['URY Manager'],
  DEPT_MANAGER: ['Department Manager', 'URY Department Manager'],
  QUANTITY_ONLY: ['Chef', 'URY Chef', 'Production', 'URY Production'],
};

type ProfitabilityTier = keyof typeof profitabilityRoles | 'NO_ACCESS';

export function resolveProfitabilityTier(roles: readonly string[]): ProfitabilityTier {
  for (const tier of ['FULL', 'BRANCH_MANAGER', 'DEPT_MANAGER', 'QUANTITY_ONLY'] as const) {
    if (profitabilityRoles[tier].some(role => roles.includes(role))) return tier;
  }
  return 'NO_ACCESS';
}

export { resolveProfitabilityTier as resolveReportTier };

export const isProfitabilityDenied = (tier: ProfitabilityTier) => tier === 'NO_ACCESS';
export const canAccessProfitability = (roles: readonly string[]) => !isProfitabilityDenied(resolveProfitabilityTier(roles));
export const canSeeCost = (tier: ProfitabilityTier) =>
  tier === 'FULL' || tier === 'BRANCH_MANAGER' || tier === 'DEPT_MANAGER';

// Mirrors report_api.utils.require_manager for operational day-end reporting.
const dayCloseRoles = ['Administrator', 'System Manager', 'URY Admin', 'URY Manager', 'Manager'];
export const canAccessDayClose = (roles: readonly string[]) => dayCloseRoles.some(role => roles.includes(role));
export const isDayCloseDenied = (roles: readonly string[]) => !canAccessDayClose(roles);
