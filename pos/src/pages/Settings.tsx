import UnpairDeviceButton from '../components/UnpairDeviceButton';
import { tabletAccess } from '../lib/tablet-access';
import { refreshPosProfileReadiness } from '../lib/tablet-signin-api';
import PairingReadiness from '../components/PairingReadiness';
import { useEffect, useState } from 'react';
import { Badge, Button, Card, CardContent } from '@ury/ui';
import { t } from '../i18n';
import ReceiptCalibrationCard from '../components/ReceiptCalibrationCard';
import POSCloseFlow from '../components/POSCloseFlow';
import { isPinManagedExternally } from '../lib/use-my-pin-status';
import { PinStatusBadges } from '../components/ApprovalPinDialog';
import StaffPinsDialog from '../components/StaffPinsDialog';
import PairTabletDialog from '../components/PairTabletDialog';
import TabletSignInCard from '../components/TabletSignInCard';
import { useApprovalPin } from '../components/ApprovalPinProvider';
import { usePOSStore } from '../store/pos-store';
import { useRootStore } from '../store/root-store';
import type { PosProfileCombined } from '../lib/pos-profile-api';

function SecurityControls({ userName, posProfile }: { userName: string; posProfile: PosProfileCombined | null }) {
  const [dialog, setDialog] = useState<'staff' | 'pair' | null>(null);
  const { status, loadFailed, canManagePins, openDialog } = useApprovalPin();
  const { pad: floorPad, writer, canAdminister, canConfigureFloorLogin, isPinSession, readiness } =
    tabletAccess(posProfile, canManagePins);
  const external = status && isPinManagedExternally(status);
  const namedStaff = userName !== 'Administrator';
  const posProfileName = posProfile?.name;
  const profileFloorPinLogin = posProfile?.floor_pin_login === true;
  const [effectiveFloorPinLogin, setEffectiveFloorPinLogin] = useState(profileFloorPinLogin);

  useEffect(() => {
    setEffectiveFloorPinLogin(profileFloorPinLogin);
  }, [profileFloorPinLogin]);

  const canConfigureFloorLocks =
    canManagePins &&
    (posProfile?.can_configure_floor_locks === true ||
      (posProfile?.can_configure_floor_locks === undefined && canConfigureFloorLogin));
  const canUnpairAllTablets = canAdminister && posProfile?.can_unpair_all_tablets !== false;
  const enroll = () => setDialog('staff');
  const close = (open: boolean) => { if (!open) setDialog(null); };
  return (
    <>
      {namedStaff && (
        <Card>
          <CardContent className="space-y-3 p-4">
            <h3 className="font-semibold">{t('approval_pin.title')}</h3>
            {loadFailed ? <p role="status">{t('approval_pin.load_failed')}</p>
              : external ? <Badge variant="outline">{t('approval_pin.status_external')}</Badge>
              : status && <PinStatusBadges {...status} />}
            {status && <p className="text-sm text-muted-foreground">
              {t(status.reauth?.mode === 'unavailable' ? 'approval_pin.unavailable' : external ? 'approval_pin.external_managed' : 'settings.personal_pin_note')}
            </p>}
            <Button onClick={openDialog}>{t('settings.manage_my_pin')}</Button>
          </CardContent>
        </Card>
      )}
      {canAdminister && floorPad.has_paired_cookie && <UnpairDeviceButton user={userName} />}
      {canManagePins && !writer && <p role="status">{t('errors.floor_pin_not_permitted')}</p>}
      {writer && posProfileName && (
        <TabletSignInCard
          posProfileName={posProfileName}
          isPinSession={isPinSession}
          initialFloorPinLogin={effectiveFloorPinLogin}
          initialIdleSeconds={Number(posProfile?.floor_idle_signout_seconds ?? 0)}
          initialSignoutAfterSend={Boolean(posProfile?.floor_signout_after_send)}
          initialDeviceEpoch={Number(posProfile?.floor_device_epoch ?? 0)}
          canConfigureFloorLogin={canConfigureFloorLogin}
          canConfigureFloorLocks={canConfigureFloorLocks}
          canUnpairAllTablets={canUnpairAllTablets}
          onFloorConfigApplied={(actual) => setEffectiveFloorPinLogin(actual.floor_pin_login)}
        />
      )}
      {canAdminister && posProfileName && (
        <Card>
          <CardContent className="space-y-3 p-4">
            <h3 className="font-semibold">{t('settings.floor_devices')}</h3>
            <p className="text-sm text-muted-foreground">{t('settings.waiter_pin_note')}</p>
            <PairingReadiness checklist readiness={readiness} canConfigureFloorLogin={canConfigureFloorLogin}
              onEnrollOwnPin={effectiveFloorPinLogin ? enroll : undefined} />
            <div className="flex flex-wrap gap-2">
              <Button variant="outline" disabled={!effectiveFloorPinLogin} onClick={enroll}>
                {t('header.staff_pins')}
              </Button>
              <Button variant="outline" disabled={!effectiveFloorPinLogin} onClick={() => setDialog('pair')}>
                {t('header.pair_tablet')}
              </Button>
            </div>
            {!effectiveFloorPinLogin && <p className="text-sm text-muted-foreground">{t('pair_tablet.login_disabled')}</p>}
          </CardContent>
          {dialog === 'staff' && effectiveFloorPinLogin && (
            <StaffPinsDialog key={posProfileName} posProfile={posProfileName} open onOpenChange={close}
              managerRoleEligible={readiness?.manager_role_eligible}
              onPinsChanged={() => void refreshPosProfileReadiness(posProfileName)} />
          )}
          <PairTabletDialog
            readiness={readiness}
            onEnrollOwnPin={enroll}
            pairingAvailable={effectiveFloorPinLogin}
            open={dialog === 'pair'}
            onOpenChange={close}
            posProfile={posProfileName}
          />
        </Card>
      )}
    </>
  );
}

export default function Settings() {
  const userName = useRootStore((state) => state.user?.name);
  const posProfile = usePOSStore((state) => state.posProfile);
  const posProfileName = posProfile?.name;
  return (
    <div className="h-full overflow-y-auto bg-background p-6 text-foreground">
      <div className="max-w-md mx-auto space-y-6">
        <h1 className="text-xl font-semibold">{t('settings.title')}</h1>
        <section id="close-shift">
          <h2 className="text-xs font-semibold uppercase tracking-wide text-muted-foreground mb-2">
            {t('settings.end_of_day')}
          </h2>
          <POSCloseFlow />
        </section>
        {posProfileName && userName && userName !== 'Guest' &&
          <ReceiptCalibrationCard key={JSON.stringify([userName, posProfileName])} posProfile={posProfileName} />}
        <section className="space-y-2">
          <h2 className="text-xs font-semibold uppercase tracking-wide text-muted-foreground">
            {t('settings.security')}
          </h2>
          {userName && userName !== 'Guest' && (
            <SecurityControls key={JSON.stringify([userName, posProfileName])}
              userName={userName} posProfile={posProfile} />
          )}
        </section>
      </div>
    </div>
  );
}
