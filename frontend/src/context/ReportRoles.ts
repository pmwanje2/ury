import { createContext, useContext, useEffect, useState } from 'react';
import { getLoggedUser, getUserRoles } from '@ury/core';

// A routed page reuses the roles already resolved by its layout guard.
export const ReportRolesContext = createContext<readonly string[] | null>(null);

export function useReportRoles() {
  const provided = useContext(ReportRolesContext);
  const [roles, setRoles] = useState<readonly string[] | null>(null);

  useEffect(() => {
    if (provided !== null) return;
    let cancelled = false;
    async function load() {
      const user = await getLoggedUser();
      if (user === 'Administrator') return ['Administrator'];
      return user ? (await getUserRoles(user)).roles : [];
    }
    load().catch(() => []).then(result => {
      if (!cancelled) setRoles(result);
    });
    return () => { cancelled = true; };
  }, [provided]);

  return provided ?? roles;
}
