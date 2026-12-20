import { Button } from '@ury/ui';
import { t } from '../i18n';
import type { FloorPairingReadiness } from '../lib/pos-profile-api';

interface Props {
  readiness?: FloorPairingReadiness | null;
  onEnrollOwnPin?: () => void;
  checklist?: boolean;
  canConfigureFloorLogin?: boolean;
}

export default function PairingReadiness({ readiness, onEnrollOwnPin, checklist, canConfigureFloorLogin }: Props) {
  if (!readiness) {
    return <p role="status" className="rounded border-s-4 border-amber-500 bg-amber-50 p-3 text-sm text-amber-900">
      {t('tablet_signin.unavailable')}
    </p>;
  }

  const steps = [
    ['tablet_signin.policy_step', readiness.policy_enabled],
    ['tablet_signin.roles_step', readiness.floor_roles_configured && readiness.manager_role_eligible],
    ['tablet_signin.manager_step', readiness.manager_pin_count > 0],
  ] as const;
  const messages = {
    POLICY_DISABLED: canConfigureFloorLogin ? 'header.staff_pins_disabled_hint' : 'tablet_signin.ask_owner',
    PROFILE_NOT_PAIRABLE: 'pair_tablet.profile_not_pairable',
    NO_FLOOR_ROLES: 'tablet_signin.no_roles',
    MANAGER_ROLE_NOT_ELIGIBLE: 'tablet_signin.manager_role',
    NO_MANAGER_PIN: 'tablet_signin.need_manager',
  };
  const enroll = !readiness.ready && readiness.blocking_reasons.includes('NO_MANAGER_PIN') &&
    readiness.caller_can_enroll_self && onEnrollOwnPin;

  return (
    <div className="space-y-3 text-sm">
      {checklist && (
        <ol className="list-inside list-decimal divide-y divide-border">
          {steps.map(([key, complete]) => (
            <li key={key} className="py-2">
              {t(key)}
              <span className={complete ? 'ms-2 font-medium text-emerald-700' : 'ms-2 font-medium text-amber-800'}>
                {t(complete ? 'tablet_signin.complete' : 'tablet_signin.pending')}
              </span>
            </li>
          ))}
        </ol>
      )}
      <div role="status" className={readiness.ready
        ? 'rounded border-s-4 border-emerald-500 bg-emerald-50 p-3 text-emerald-900'
        : 'rounded border-s-4 border-amber-500 bg-amber-50 p-3 text-amber-900'}>
        {readiness.ready ? t('tablet_signin.ready') : readiness.blocking_reasons.map(reason => (
          <p key={reason}>{t(messages[reason] ?? 'tablet_signin.unavailable')}</p>
        ))}
      </div>
      {enroll && <Button type="button" onClick={enroll}>
        {t(checklist ? 'tablet_signin.enroll' : 'tablet_signin.enroll_first')}
      </Button>}
    </div>
  );
}
