import { useState } from 'react';
import POSLoadError from './POSLoadError';
import { getSessionUser } from '@ury/core';
import { Store, ChevronDown, Check, AlertTriangle } from 'lucide-react';
import {
  Badge,
  Button,
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
  Spinner,
} from '@ury/ui';
import { usePOSStore } from '../store/pos-store';
import type { AvailableOutlet } from '../lib/outlet-api';
import { t } from '../i18n';

interface OutletPickerDialogProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  mandatory?: boolean;
  outlets?: AvailableOutlet[];
  onSwitched?: (posProfileName: string) => void | Promise<void>;
}

export function OutletRecovery({ user, outlets }: { user: string; outlets: AvailableOutlet[] }) {
  const target = usePOSStore(state => state.profileRetryTarget);
  const error = usePOSStore(state => state.error);
  const retrying = usePOSStore(state => state.isRetrying);
  const hasStoreChoices = usePOSStore(state => !!state.availableOutlets?.length);
  if ((target?.owner === user && target.name) || retrying) {
    return error ? <POSLoadError error={error} /> : <Spinner message={t('common.loading')} />;
  }
  if (!outlets?.length && !hasStoreChoices) {
    return <POSLoadError error={error || t('auth.profile_not_found')} />;
  }
  return <OutletPickerDialog open mandatory outlets={outlets} onOpenChange={() => {}} />;
}

export const OutletPickerDialog = ({
  open,
  onOpenChange,
  mandatory = false,
  outlets,
  onSwitched,
}: OutletPickerDialogProps) => {
  const posProfile = usePOSStore((state) => state.posProfile);
  const rawStoreOutlets = usePOSStore((state) => state.availableOutlets);
  const storeOutlets = Array.isArray(rawStoreOutlets) ? rawStoreOutlets : [];
  const availableOutlets = Array.isArray(outlets) && outlets.length > 0 ? outlets : storeOutlets;
  const draftOutlet = usePOSStore(state => {
    const confirmed = state.lastConfirmedOutlet;
    if (confirmed) return confirmed.owner === getSessionUser() ? confirmed.name : null;
    return state.posProfile?.name;
  });
  const rawActiveOrders = usePOSStore((state) => state.activeOrders);
  const activeOrders = Array.isArray(rawActiveOrders) ? rawActiveOrders : [];
  const switchOutlet = usePOSStore((state) => state.switchOutlet);

  const [pendingTarget, setPendingTarget] = useState<AvailableOutlet | null>(null);
  const switchingOutlet = usePOSStore(state => state.switchingOutlet);
  const switchError = usePOSStore(state => state.switchError);
  const [finishing, setFinishing] = useState(false);
  const [callbackError, setCallbackError] = useState<string | null>(null);
  const switching = Boolean(switchingOutlet) || finishing;
  const error = switchError || callbackError;

  const executeSwitch = async (target: AvailableOutlet) => {
    setCallbackError(null);
    try {
      await switchOutlet(target.pos_profile);
    } catch {
      // The store publishes switch failures for every mounted picker.
      return;
    }
    try {
      setFinishing(true);
      await onSwitched?.(target.pos_profile);
      setPendingTarget(null);
      onOpenChange(false);
    } catch (err) {
      setCallbackError(err instanceof Error ? err.message : t('outlets.switch_failed'));
    } finally {
      setFinishing(false);
    }
  };

  const handleClose = (next: boolean) => {
    if (switching) return;
    if (mandatory && !next) return;
    if (!next) {
      setPendingTarget(null);
      setCallbackError(null);
      if (switchError) usePOSStore.setState({ switchError: null });
    }
    onOpenChange(next);
  };

  const handleSelect = (outlet: AvailableOutlet) => {
    if (switching) return;
    if (posProfile?.name && outlet.pos_profile === posProfile.name && !mandatory) {
      handleClose(false);
      return;
    }
    if (activeOrders.length > 0 && outlet.pos_profile !== draftOutlet) {
      setPendingTarget(outlet);
      return;
    }
    void executeSwitch(outlet);
  };

  return (
    <Dialog open={open} onOpenChange={handleClose}>
      <DialogContent
        size="md"
        onClose={mandatory ? undefined : () => handleClose(false)}
        className="max-h-[90vh] overflow-y-auto"
      >
        <DialogHeader>
          <DialogTitle>
            {pendingTarget
              ? t('outlets.discard_cart_title')
              : t('outlets.select_outlet_title')}
          </DialogTitle>
          <DialogDescription>
            {pendingTarget
              ? t('outlets.discard_cart_description', {
                  count: activeOrders.length,
                  outlet: pendingTarget.pos_profile,
                })
              : t('outlets.select_outlet_description')}
          </DialogDescription>
        </DialogHeader>

        <div className="px-6 pb-4 space-y-2">
          {pendingTarget ? (
            <div className="flex items-start gap-2.5 rounded-lg border border-amber-200 bg-amber-50 p-3 text-sm text-amber-900">
              <AlertTriangle className="w-4 h-4 mt-0.5 shrink-0" />
              <span>
                {t('outlets.discard_cart_warning', {
                  count: activeOrders.length,
                  outlet: pendingTarget.pos_profile,
                })}
              </span>
            </div>
          ) : (
            <div className="space-y-2">
              {availableOutlets.map((outlet) => {
                const isCurrent = Boolean(
                  posProfile?.name && posProfile.name === outlet.pos_profile,
                );
                return (
                  <button
                    key={outlet.pos_profile}
                    type="button"
                    disabled={switching}
                    onClick={() => handleSelect(outlet)}
                    aria-label={`${outlet.pos_profile} (${outlet.currency})`}
                    className={
                      isCurrent
                        ? 'w-full flex items-center justify-between gap-3 rounded-lg border-2 border-primary-500 bg-primary-50/40 px-3.5 py-3 text-start transition-colors'
                        : 'w-full flex items-center justify-between gap-3 rounded-lg border border-border bg-white hover:bg-gray-50 px-3.5 py-3 text-start transition-colors'
                    }
                  >
                    <div className="min-w-0 flex-1">
                      <div className="flex items-center gap-2">
                        <span className="font-medium text-sm text-gray-900 truncate">
                          {outlet.pos_profile}
                        </span>
                        {outlet.currency && (
                          <Badge variant="secondary" size="sm">
                            {outlet.currency}
                          </Badge>
                        )}
                      </div>
                      <p className="text-xs text-gray-500 truncate mt-0.5">
                        {outlet.branch}
                        {outlet.company ? ` · ${outlet.company}` : ''}
                      </p>
                    </div>
                    <div className="flex items-center gap-2 shrink-0">
                      {outlet.has_open_shift && (
                        <Badge variant="info" size="sm">
                          {t('outlets.open_shift_badge')}
                        </Badge>
                      )}
                      {isCurrent && <Check className="w-4 h-4 text-primary-600" />}
                    </div>
                  </button>
                );
              })}
            </div>
          )}

          {switchingOutlet && !pendingTarget && (
            <p role="status">{t('outlets.switching')} {switchingOutlet}</p>
          )}
          {error && (
            <p className="text-sm font-medium text-red-600 break-words" role="alert">
              {error}
            </p>
          )}
        </div>

        <DialogFooter>
          {pendingTarget ? (
            <>
              <Button
                type="button"
                variant="outline"
                disabled={switching}
                onClick={() => setPendingTarget(null)}
              >
                {t('common.cancel')}
              </Button>
              <Button
                type="button"
                disabled={switching}
                onClick={() => void executeSwitch(pendingTarget)}
              >
                {switching ? t('outlets.switching') : t('outlets.discard_and_switch')}
              </Button>
            </>
          ) : !mandatory ? (
            <Button
              type="button"
              variant="outline"
              disabled={switching}
              onClick={() => handleClose(false)}
            >
              {t('common.cancel')}
            </Button>
          ) : null}
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
};

interface OutletSwitcherProps {
  disabled?: boolean;
}

const OutletSwitcher = ({ disabled = false }: OutletSwitcherProps) => {
  const posProfile = usePOSStore((state) => state.posProfile);
  const rawAvailableOutlets = usePOSStore((state) => state.availableOutlets);
  const availableOutlets = Array.isArray(rawAvailableOutlets) ? rawAvailableOutlets : [];
  const [open, setOpen] = useState(false);

  const switchError = usePOSStore(state => state.switchError);
  const hasChoices = availableOutlets.length > 1;
  const alert = switchError && !(open && hasChoices) ? (
    <div role="alert" className="absolute inset-x-2 top-full mt-1 flex items-center justify-between gap-3 rounded-md border border-red-200 bg-red-50 px-3 py-2 text-sm text-red-900 shadow-sm sm:start-auto sm:max-w-md">
      <span className="min-w-0 break-words">{switchError}</span>
      <Button type="button" variant="outline" size="sm" onClick={() => usePOSStore.setState({ switchError: null })}>
        {t('common.dismiss')}
      </Button>
    </div>
  ) : null;
  if (!hasChoices) return alert;

  const activeName = posProfile?.name || availableOutlets[0]?.pos_profile || '';
  const activeCurrency = posProfile?.currency || availableOutlets[0]?.currency || '';
  const label = activeCurrency ? `${activeName} (${activeCurrency})` : activeName;

  return (
    <>
      <Button
        type="button"
        variant="outline"
        size="sm"
        disabled={disabled}
        onClick={() => setOpen(true)}
        data-testid="outlet-switcher-button"
        aria-label={label}
        className="flex items-center gap-1.5 h-7 px-2 max-w-[11rem] sm:max-w-[15rem]"
      >
        <Store className="w-3.5 h-3.5 shrink-0 text-primary-600" />
        <span className="truncate text-xs font-medium">{activeName}</span>
        {activeCurrency && (
          <span className="hidden sm:inline text-[11px] text-gray-500 shrink-0">
            ({activeCurrency})
          </span>
        )}
        <ChevronDown className="w-3.5 h-3.5 shrink-0 text-gray-400" />
      </Button>

      {alert}
      <OutletPickerDialog open={open} onOpenChange={setOpen} />
    </>
  );
};

export default OutletSwitcher;
