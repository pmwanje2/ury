interface BootPolicy {
  central_login?: unknown;
  disable_user_pass_login?: unknown;
}

/** Only an explicit local policy permits showing local credentials. */
export function centralLoginPolicy(boot?: BootPolicy, floorPolicy?: unknown): boolean | null {
  const values = [floorPolicy, boot?.central_login, boot?.disable_user_pass_login]
    .filter(value => value !== undefined);
  if (values.some(value => value === true || value === 1 || value === '1')) return true;
  if (values.length && values.every(value => value === false || value === 0 || value === '0')) return false;
  return null;
}
