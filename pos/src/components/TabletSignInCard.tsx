import { useEffect, useId, useState } from 'react';
import { Badge, Button, Card, CardContent, ConfirmDialog, Switch } from '@ury/ui';
import { t } from '../i18n';
import {
  applyFloorConfigToStores,
  refreshPosProfileReadiness,
  saveTabletSignInSettings,
  TabletSignInApiError,
  unpairAllFloorTablets,
  type FloorConfigSnapshot,
} from '../lib/tablet-signin-api';

const FLOOR_IDLE_PRESETS = [0, 30, 60, 120, 300] as const;

const IDLE_PRESET_KEYS: Record<(typeof FLOOR_IDLE_PRESETS)[number], string> = {
  0: 'tablet_signin.idle_off',
  30: 'tablet_signin.idle_30s',
  60: 'tablet_signin.idle_60s',
  120: 'tablet_signin.idle_2m',
  300: 'tablet_signin.idle_5m',
};

function isPresetIdleSeconds(value: number): value is (typeof FLOOR_IDLE_PRESETS)[number] {
  return (FLOOR_IDLE_PRESETS as readonly number[]).includes(value);
}

export interface TabletSignInCardProps {
  posProfileName: string;
  isPinSession?: boolean;
  initialFloorPinLogin: boolean;
  initialIdleSeconds: number;
  initialSignoutAfterSend: boolean;
  initialDeviceEpoch: number;
  canConfigureFloorLogin: boolean;
  canConfigureFloorLocks?: boolean;
  canUnpairAllTablets: boolean;
  onFloorConfigApplied?: (config: FloorConfigSnapshot) => void;
}

type StatusFeedback = { kind: 'saved' | 'owner_only' | 'error' | 'unpaired'; text: string } | null;

export default function TabletSignInCard({
  posProfileName,
  isPinSession,
  initialFloorPinLogin,
  initialIdleSeconds,
  initialSignoutAfterSend,
  initialDeviceEpoch,
  canConfigureFloorLogin,
  canConfigureFloorLocks = canConfigureFloorLogin,
  canUnpairAllTablets,
  onFloorConfigApplied,
}: TabletSignInCardProps) {
  const pinSwitchId = useId();
  const idleSelectId = useId();
  const sendSwitchId = useId();

  const normalizedInitialIdle = Number.isFinite(initialIdleSeconds) && initialIdleSeconds > 0
    ? Math.trunc(initialIdleSeconds)
    : 0;

  const [saved, setSaved] = useState({
    floorPinLogin: initialFloorPinLogin,
    idleSeconds: normalizedInitialIdle,
    signoutAfterSend: initialSignoutAfterSend,
    deviceEpoch: Number.isFinite(initialDeviceEpoch) && initialDeviceEpoch > 0 ? Math.trunc(initialDeviceEpoch) : 0,
  });
  const [draftPinLogin, setDraftPinLogin] = useState(initialFloorPinLogin);
  const [draftIdleSeconds, setDraftIdleSeconds] = useState(normalizedInitialIdle);
  const [draftSignoutAfterSend, setDraftSignoutAfterSend] = useState(initialSignoutAfterSend);
  const [saving, setSaving] = useState(false);
  const [unpairing, setUnpairing] = useState(false);
  const [confirmUnpairAll, setConfirmUnpairAll] = useState(false);
  const [feedback, setFeedback] = useState<StatusFeedback>(null);

  const isDirty =
    (canConfigureFloorLogin && draftPinLogin !== saved.floorPinLogin) ||
    (canConfigureFloorLocks &&
      (draftIdleSeconds !== saved.idleSeconds || draftSignoutAfterSend !== saved.signoutAfterSend));

  useEffect(() => {
    if (saving || unpairing || isDirty) return;
    setSaved((prev) => {
      const nextEpoch = Number.isFinite(initialDeviceEpoch) && initialDeviceEpoch > 0
        ? Math.trunc(initialDeviceEpoch)
        : 0;
      if (
        prev.floorPinLogin === initialFloorPinLogin &&
        prev.idleSeconds === normalizedInitialIdle &&
        prev.signoutAfterSend === initialSignoutAfterSend &&
        prev.deviceEpoch === nextEpoch
      ) {
        return prev;
      }
      return {
        floorPinLogin: initialFloorPinLogin,
        idleSeconds: normalizedInitialIdle,
        signoutAfterSend: initialSignoutAfterSend,
        deviceEpoch: nextEpoch,
      };
    });
    setDraftPinLogin(initialFloorPinLogin);
    setDraftIdleSeconds(normalizedInitialIdle);
    setDraftSignoutAfterSend(initialSignoutAfterSend);
  }, [initialFloorPinLogin, normalizedInitialIdle, initialSignoutAfterSend, initialDeviceEpoch, saving, unpairing, isDirty]);

  const customIdleValue =
    !isPresetIdleSeconds(draftIdleSeconds) && draftIdleSeconds > 0
      ? draftIdleSeconds
      : !isPresetIdleSeconds(saved.idleSeconds) && saved.idleSeconds > 0
        ? saved.idleSeconds
        : null;

  const pinControlDisabled = !canConfigureFloorLogin || saving || unpairing;
  const lockControlsDisabled = !canConfigureFloorLocks || saving || unpairing;
  const canSaveAny = canConfigureFloorLogin || canConfigureFloorLocks;

  const syncFromActual = (actual: FloorConfigSnapshot) => {
    setSaved({
      floorPinLogin: actual.floor_pin_login,
      idleSeconds: actual.floor_idle_signout_seconds,
      signoutAfterSend: actual.floor_signout_after_send,
      deviceEpoch: actual.floor_device_epoch,
    });
    setDraftPinLogin(actual.floor_pin_login);
    setDraftIdleSeconds(actual.floor_idle_signout_seconds);
    setDraftSignoutAfterSend(actual.floor_signout_after_send);
    applyFloorConfigToStores(posProfileName, actual);
    onFloorConfigApplied?.(actual);
  };

  const handleSave = async () => {
    if (!canSaveAny || !isDirty || saving || unpairing) return;
    const requested = {
      ...(canConfigureFloorLogin && { floor_pin_login: draftPinLogin }),
      ...(canConfigureFloorLocks && {
        floor_idle_signout_seconds: draftIdleSeconds,
        floor_signout_after_send: draftSignoutAfterSend,
      }),
    };
    setSaving(true);
    setFeedback(null);
    try {
      const result = await saveTabletSignInSettings(posProfileName, requested);
      syncFromActual(result.actual);
      void refreshPosProfileReadiness(posProfileName);
      if (result.matched) {
        setFeedback({ kind: 'saved', text: t('tablet_signin.saved') });
      } else if (requested.floor_pin_login !== undefined && result.actual.raw_floor_pin_login !== requested.floor_pin_login) {
        setFeedback({ kind: 'owner_only', text: t('tablet_signin.owner_only') });
      } else {
        setFeedback({ kind: 'error', text: t('tablet_signin.save_failed') });
      }
    } catch (error) {
      const denied = error instanceof TabletSignInApiError && error.isPermissionError;
      if (denied) {
        setDraftPinLogin(saved.floorPinLogin);
        setDraftIdleSeconds(saved.idleSeconds);
        setDraftSignoutAfterSend(saved.signoutAfterSend);
      }
      if (denied && canConfigureFloorLogin && draftPinLogin !== saved.floorPinLogin) {
        setFeedback({ kind: 'owner_only', text: t('tablet_signin.owner_only') });
      } else {
        setFeedback({ kind: 'error', text: t('tablet_signin.save_failed') });
      }
    } finally {
      setSaving(false);
    }
  };

  const handleConfirmUnpairAll = async () => {
    if (!canUnpairAllTablets || unpairing || saving) return;
    setUnpairing(true);
    setFeedback(null);
    try {
      const result = await unpairAllFloorTablets(posProfileName);
      if (result.incremented) {
        setSaved((prev) => ({
          ...prev,
          deviceEpoch: result.actual.floor_device_epoch,
          floorPinLogin: result.actual.floor_pin_login,
        }));
        if (draftPinLogin === saved.floorPinLogin) setDraftPinLogin(result.actual.floor_pin_login);
        applyFloorConfigToStores(posProfileName, result.actual);
        onFloorConfigApplied?.(result.actual);
        void refreshPosProfileReadiness(posProfileName);
        setConfirmUnpairAll(false);
        setFeedback({
          kind: 'unpaired',
          text: t(result.actual.floor_pin_login ? 'tablet_signin.unpair_all_done' : 'tablet_signin.unpair_all_done_off'),
        });
      } else {
        setConfirmUnpairAll(false);
        setFeedback({ kind: 'error', text: t('tablet_signin.unpair_all_failed') });
      }
    } catch {
      setConfirmUnpairAll(false);
      setFeedback({ kind: 'error', text: t('tablet_signin.unpair_all_failed') });
    } finally {
      setUnpairing(false);
    }
  };

  if (isPinSession) return <p role="status">{t('tablet_signin.full_account')}</p>;

  return (
    <Card>
      <CardContent className="space-y-4 p-4">
        <div className="space-y-1">
          <h3 className="font-semibold">{t('tablet_signin.title')}</h3>
          <p className="text-sm text-muted-foreground">{t('tablet_signin.description')}</p>
        </div>

        <section className="space-y-3 border-t border-border pt-3">
          <div className="flex items-center justify-between">
            <h4 className="font-semibold">{t('tablet_signin.policy')}</h4>
            <Badge variant="outline" className={saved.floorPinLogin ? 'bg-emerald-50 text-emerald-800' : 'text-muted-foreground'}>
              {t(saved.floorPinLogin ? 'tablet_signin.on' : 'tablet_signin.idle_off')}
            </Badge>
          </div>
          <p className="text-xs text-muted-foreground">{t('tablet_signin.policy_owner')}</p>
          <div className="flex items-center justify-between gap-4">
            <label htmlFor={pinSwitchId} className="text-sm font-medium text-foreground">
              {t('tablet_signin.pin_login_label')}
            </label>
            <Switch
              id={pinSwitchId}
              checked={draftPinLogin}
              disabled={pinControlDisabled}
              onCheckedChange={(checked) => {
                setDraftPinLogin(checked);
                setFeedback(null);
              }}
            />
          </div>

          {!canConfigureFloorLogin && (
            <p role="status" className="text-sm text-muted-foreground">
              {t('tablet_signin.owner_only')}
            </p>
          )}
        </section>

        <section className="space-y-3 border-t border-border pt-3">
          <h4 className="font-semibold">{t('tablet_signin.locks')}</h4>
          <p className="text-xs text-muted-foreground">{t('tablet_signin.manager')}</p>
          <div className="flex items-center justify-between gap-4">
            <label htmlFor={idleSelectId} className="text-sm font-medium text-foreground">
              {t('tablet_signin.idle_label')}
            </label>
            <select
              id={idleSelectId}
              className="rounded border border-input bg-background px-2 py-1 text-sm disabled:cursor-not-allowed disabled:opacity-50"
              value={String(draftIdleSeconds)}
              disabled={lockControlsDisabled}
              onChange={(event) => {
                const next = Number(event.target.value);
                setDraftIdleSeconds(Number.isFinite(next) && next >= 0 ? Math.trunc(next) : 0);
                setFeedback(null);
              }}
            >
              {FLOOR_IDLE_PRESETS.map((seconds) => (
                <option key={seconds} value={String(seconds)}>
                  {t(IDLE_PRESET_KEYS[seconds])}
                </option>
              ))}
              {customIdleValue !== null && (
                <option value={String(customIdleValue)}>
                  {t('tablet_signin.idle_custom_seconds', { seconds: customIdleValue })}
                </option>
              )}
            </select>
          </div>

          <div className="flex items-center justify-between gap-4">
            <label htmlFor={sendSwitchId} className="text-sm font-medium text-foreground">
              {t('tablet_signin.signout_after_send_label')}
            </label>
            <Switch
              id={sendSwitchId}
              checked={draftSignoutAfterSend}
              disabled={lockControlsDisabled}
              onCheckedChange={(checked) => {
                setDraftSignoutAfterSend(checked);
                setFeedback(null);
              }}
            />
          </div>
        </section>

        {canSaveAny && (
          <div className="flex items-center gap-3">
            <Button
              type="button"
              disabled={saving || unpairing || !isDirty}
              onClick={() => void handleSave()}
            >
              {saving ? t('tablet_signin.saving') : t('common.save')}
            </Button>
          </div>
        )}

        {feedback && (
          <p
            role={feedback.kind === 'error' || feedback.kind === 'owner_only' ? 'alert' : 'status'}
            className={
              feedback.kind === 'error'
                ? 'text-sm text-red-700'
                : feedback.kind === 'owner_only'
                  ? 'text-sm text-amber-800'
                  : 'text-sm text-emerald-700'
            }
          >
            {feedback.text}
          </p>
        )}

        {canUnpairAllTablets && (
          <section className="border-t border-border pt-3 space-y-2">
            <h4 className="font-semibold">{t('tablet_signin.reset')}</h4>
            <p className="text-xs text-muted-foreground">{t('tablet_signin.manager')}</p>
            <p className="text-sm text-muted-foreground">
              {t(saved.floorPinLogin ? 'tablet_signin.unpair_all_hint' : 'tablet_signin.unpair_all_hint_off')}
            </p>
            <Button
              type="button"
              variant="outline"
              disabled={saving || unpairing}
              onClick={() => setConfirmUnpairAll(true)}
            >
              {t('tablet_signin.unpair_all')}
            </Button>
            <ConfirmDialog
              open={confirmUnpairAll}
              onOpenChange={setConfirmUnpairAll}
              title={t('tablet_signin.unpair_all_confirm_title')}
              description={t(saved.floorPinLogin
                ? 'tablet_signin.unpair_all_confirm_description'
                : 'tablet_signin.unpair_all_confirm_description_off')}
              cancelLabel={t('common.cancel')}
              confirmLabel={t('tablet_signin.unpair_all_confirm_action')}
              loadingLabel={t('common.loading')}
              confirmVariant="danger"
              isSubmitting={unpairing}
              onConfirm={handleConfirmUnpairAll}
            />
          </section>
        )}
      </CardContent>
    </Card>
  );
}
