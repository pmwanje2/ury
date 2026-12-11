import { useRef, useState } from 'react';
import { Button, type ButtonProps, showToast } from '@ury/ui';
import { clearCashierStorage } from '../offline/cashier';
import { useRootStore } from '../store/root-store';
import { posLogoutDestination } from '../lib/floor-session';
import { t } from '../i18n';

export function useTillLogout() {
  const { user } = useRootStore();
  const [loggingOut, setLoggingOut] = useState(false);
  const logoutPending = useRef(false);

  const handleLogout = async () => {
    if (logoutPending.current) return;
    logoutPending.current = true;
    setLoggingOut(true);
    try {
      await clearCashierStorage(true, user?.name);
      window.location.replace(posLogoutDestination());
    } catch (error) {
      showToast.error(error instanceof Error && /outbox/i.test(error.message) ? error.message : t('errors.failed_logout'));
      logoutPending.current = false;
      setLoggingOut(false);
    }
  };

  return { loggingOut, handleLogout };
}

export default function TillLogout({ variant = 'outline', className }: {
  variant?: ButtonProps['variant'];
  className?: string;
} = {}) {
  const { loggingOut, handleLogout } = useTillLogout();
  return <Button variant={variant} className={className} disabled={loggingOut} onClick={handleLogout}>{t('header.logout')}</Button>;
}
