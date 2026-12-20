import { getFloorPad } from '../lib/floor-session';
import type { FloorPairingReadiness } from '../lib/pos-profile-api';
import PairingReadiness from './PairingReadiness';
import { useEffect, useState } from 'react';
import { call, parseFrappeError } from '@ury/core';
import {
  Button,
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
  Input,
} from '@ury/ui';
import { t } from '../i18n';
import { floorPinError } from '../lib/floor-pin-errors';

const MAX_LABEL_LENGTH = 80;

interface PairTabletDialogProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  posProfile: string;
  pairingAvailable: boolean;
  readiness?: FloorPairingReadiness | null;
  isPinSession?: boolean;
  onEnrollOwnPin?: () => void;
}

const PairTabletDialog = ({ open, onOpenChange, posProfile, pairingAvailable, readiness, isPinSession, onEnrollOwnPin }: PairTabletDialogProps) => {
  const pad = getFloorPad();
  const restricted = isPinSession || pad.auth_method === 'pin';
  const canPair = pairingAvailable && !restricted && (readiness === undefined || readiness?.ready === true);
  const [label, setLabel] = useState('');
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    if (open) {
      setLabel('');
      setError(null);
      setBusy(false);
    }
  }, [open]);

  const handleSubmit = async (event: React.FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (!canPair || busy) return;
    const normalizedLabel = label.trim();
    if (!normalizedLabel) {
      setError(t('pair_tablet.label_required'));
      return;
    }
    if (normalizedLabel.length > MAX_LABEL_LENGTH) {
      setError(t('pair_tablet.label_too_long'));
      return;
    }

    setBusy(true);
    setError(null);
    try {
      await call.post('ury.ury_pos.floor_pin.pair_device', {
        pos_profile: posProfile,
        label: normalizedLabel,
      });
      onOpenChange(false);
      window.location.reload();
    } catch (reason) {
      setError(floorPinError(parseFrappeError(reason, t('pair_tablet.failed')), 'pair_tablet'));
    } finally {
      setBusy(false);
    }
  };

  const handleOpenChange = (next: boolean) => {
    if (!busy) onOpenChange(next);
  };

  return (
    <Dialog open={open} onOpenChange={handleOpenChange}>
      <DialogContent className="overflow-y-auto" closeLabel={t('common.cancel')} onClose={() => handleOpenChange(false)}>
        <form onSubmit={handleSubmit}>
          <DialogHeader>
            <DialogTitle>{t('header.pair_tablet')}</DialogTitle>
            <DialogDescription>{t('pair_tablet.description')}</DialogDescription>
          </DialogHeader>
          <div className="space-y-2 px-6 pb-6">
            <p className="text-sm text-amber-800">{t(pad.central_login ? 'tablet_signin.central_warning' : 'pair_tablet.warning')}</p>
            {restricted ? <p role="status">{t('tablet_signin.full_account')}</p>
              : !pairingAvailable ? <p role="status">{t('pair_tablet.login_disabled')}</p>
              : readiness !== undefined && <PairingReadiness readiness={readiness} onEnrollOwnPin={onEnrollOwnPin} />}
            <label htmlFor="tablet_label" className="block text-sm font-medium text-gray-700">
              {t('pair_tablet.label')}
            </label>
            <Input
              id="tablet_label"
              name="tablet_label"
              value={label}
              onChange={(event) => setLabel(event.target.value)}
              placeholder={t('pair_tablet.placeholder')}
              maxLength={MAX_LABEL_LENGTH}
              required
              disabled={busy || !canPair}
            />
            {error && <p role="alert" className="text-sm text-red-700">{error}</p>}
          </div>
          <DialogFooter>
            <Button type="button" variant="outline" onClick={() => handleOpenChange(false)} disabled={busy}>
              {t('common.cancel')}
            </Button>
            <Button type="submit" disabled={busy || !canPair}>
              {busy ? t('common.loading') : t('pair_tablet.submit')}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
};

export default PairTabletDialog;
