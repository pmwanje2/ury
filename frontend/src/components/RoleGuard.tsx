import React, { useState, useEffect } from 'react';
import { Card, Spinner } from '@ury/ui';
import { getLoggedUser, getUserRoles } from '@ury/core';
import { __ } from '../i18n';

interface RoleGuardProps {
  children: React.ReactNode;
  voidAudit?: boolean;
}

export const RoleGuard: React.FC<RoleGuardProps> = ({ children, voidAudit = false }) => {
  const [hasRole, setHasRole] = useState<boolean | null>(null);
  const [isLoading, setIsLoading] = useState<boolean>(true);

  useEffect(() => {
    const checkUserRole = async () => {
      try {
        const userId = await getLoggedUser();
        if (userId) {
          const roles = await getUserRoles(userId);
          const userRoles = roles.roles || [];
          const allowed = voidAudit
            ? ['System Manager', 'URY Admin', 'URY Manager', 'Accounts Manager', 'Auditor', 'Accounts User', 'Manager']
            : ['URY Manager'];
          const hasURYManagerRole = userRoles.some(
            (role: any) => allowed.includes(typeof role === 'string' ? role : role.name)
          );
          setHasRole(hasURYManagerRole);
        } else {
          setHasRole(false);
        }
      } catch (e) {
        console.error('Failed to check user role', e);
        setHasRole(false);
      } finally {
        setIsLoading(false);
      }
    };

    checkUserRole();
  }, [voidAudit]);

  if (isLoading) {
    return (
      <div className="flex items-center justify-center min-h-screen">
        <Spinner />
      </div>
    );
  }

  if (!hasRole) {
    return (
      <div className="flex items-center justify-center min-h-screen bg-muted p-4">
        <Card className="w-full max-w-md">
          <div className="p-6 text-center">
            <h2 className="text-lg font-semibold text-foreground mb-2">{__('Access Denied')}</h2>
            <p className="text-muted-foreground">
              {__('You need the Restaurant POS Manager role to access this section.')}
            </p>
          </div>
        </Card>
      </div>
    );
  }

  return <>{children}</>;
};
