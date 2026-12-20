import { getFloorPad } from '../lib/floor-session';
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
  Spinner,
} from '@ury/ui';
import { t } from '../i18n';
import { floorPinError } from '../lib/floor-pin-errors';

interface StaffMember {
  user: string;
  full_name: string;
  has_pin: boolean;
  can_issue: boolean;
  is_self?: boolean;
  is_manager?: boolean;
}

interface StaffPinsDialogProps {
  posProfile: string;
  open: boolean;
  onPinsChanged?: () => void;
  managerRoleEligible?: boolean;
  onOpenChange: (open: boolean) => void;
}

const StaffPinsDialog = ({ open, onOpenChange, posProfile, onPinsChanged, managerRoleEligible }: StaffPinsDialogProps) => {
  const [staff, setStaff] = useState<StaffMember[]>([]);
  const [loading, setLoading] = useState(false);
  const [busyUser, setBusyUser] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [issued, setIssued] = useState<{ name: string; pin: string } | null>(null);

  useEffect(() => {
    setIssued(null);
    setError(null);
    if (!open) {
      setStaff([]);
      return;
    }

    let cancelled = false;
    setLoading(true);
    call.get('ury.ury_pos.floor_pin.pin_staff', { pos_profile: posProfile })
      .then((response) => {
        if (cancelled) return;
        const message = (response as { message?: unknown }).message;
        if (!Array.isArray(message)) {
          setError(t('staff_pins.load_failed'));
          return;
        }
        setStaff([...message].sort((a, b) => Number(!!b.is_self) - Number(!!a.is_self)));
      })
      .catch((reason) => {
        if (!cancelled) setError(floorPinError(parseFrappeError(reason, t('staff_pins.load_failed')), 'staff_pins'));
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });

    return () => {
      cancelled = true;
    };
  }, [open, posProfile]);

  const issuePin = async (member: StaffMember) => {
    setBusyUser(member.user);
    setError(null);
    try {
      const response = await call.post('ury.ury_pos.floor_pin.issue_pin', { user: member.user, pos_profile: posProfile });
      const pin = (response as { message?: { pin?: unknown } }).message?.pin;
      if (typeof pin !== 'string' || !pin) throw new Error(t('staff_pins.issue_failed'));
      setIssued({ name: member.full_name, pin });
      setStaff((current) => current.map((row) => (row.user === member.user ? { ...row, has_pin: true } : row)));
      onPinsChanged?.();
    } catch (reason) {
      setError(floorPinError(parseFrappeError(reason, t('staff_pins.issue_failed')), 'staff_pins'));
    } finally {
      setBusyUser(null);
    }
  };

  const revokePin = async (member: StaffMember) => {
    if (!window.confirm(t('staff_pins.confirm_revoke', { name: member.full_name }))) return;
    setBusyUser(member.user);
    setError(null);
    try {
      await call.post('ury.ury_pos.floor_pin.revoke_pin', { user: member.user, pos_profile: posProfile });
      setStaff((rows) => member.can_issue === false
        ? rows.filter((row) => row.user !== member.user)
        : rows.map((row) => row.user === member.user ? { ...row, has_pin: false } : row));
      onPinsChanged?.();
    } catch (reason) {
      setError(floorPinError(parseFrappeError(reason, t('staff_pins.revoke_failed')), 'staff_pins'));
    } finally {
      setBusyUser(null);
    }
  };

  const provider = getFloorPad().social_logins?.[0];
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent variant="large" className="overflow-y-auto" closeLabel={t('staff_pins.close_dialog')} onClose={() => onOpenChange(false)}>
        {issued ? (
          <>
            <DialogHeader>
              <DialogTitle>{t('staff_pins.title')}</DialogTitle>
              <DialogDescription>{t('staff_pins.shown_once')}</DialogDescription>
            </DialogHeader>
            <div className="px-6 pb-6 text-center">
              <p className="mb-4 text-sm text-gray-600">{issued.name}</p>
              <p className="text-5xl font-semibold tracking-widest text-gray-900" aria-label={t('staff_pins.pin_value')} dir="ltr">
                {issued.pin}
              </p>
            </div>
            <DialogFooter>
              <Button className="w-full" onClick={() => setIssued(null)}>{t('staff_pins.done')}</Button>
            </DialogFooter>
          </>
        ) : (
          <>
            <DialogHeader>
              <DialogTitle>{t('staff_pins.title')}</DialogTitle>
              <DialogDescription>{t('staff_pins.description')} {provider
                ? t('staff_pins.admin_sso', { name: provider.provider_name }) : t('staff_pins.admin_signin')}</DialogDescription>
            </DialogHeader>
            <div className="space-y-3 px-6 pb-4">
              {managerRoleEligible === false && <p role="status" className="text-sm text-amber-800">
                {t('tablet_signin.manager_role')}
              </p>}
              {loading ? (
                <Spinner message={t('common.loading')} />
              ) : staff.length === 0 && !error ? (
                <p className="py-4 text-sm text-gray-500">{t('staff_pins.no_staff')}</p>
              ) : (
                staff.map((member) => (
                  <div key={member.user} className={`flex flex-wrap items-center justify-between gap-4 border-b border-gray-200 py-3 ${member.is_self ? 'rounded border-s-4 border-s-blue-600 bg-blue-50 px-3' : ''}`}>
                    <div>
                      <p className="font-medium text-gray-900">{member.full_name}</p>
                      {member.is_self && <p className="text-sm font-semibold text-blue-800">
                        {t('tablet_signin.your_pin')}
                      </p>}
                      {member.is_manager && <span className="inline-block rounded bg-blue-100 px-2 py-1 text-xs font-semibold text-blue-800">{t('tablet_signin.manager')}</span>}
                      {member.can_issue === false && <p className="text-sm text-gray-600">{t('staff_pins.revoke_only')}</p>}
                      {!member.has_pin && <p className="text-sm text-amber-700">{t('staff_pins.needs_pin')}</p>}
                    </div>
                    {member.has_pin && (
                      <Button variant="outline" disabled={busyUser !== null} onClick={() => void revokePin(member)}>
                        {t('staff_pins.revoke')}
                      </Button>
                    )}
                    {member.can_issue !== false && <Button autoFocus={member.is_self} variant="outline" disabled={busyUser !== null} onClick={() => void issuePin(member)}>
                      {member.has_pin ? t('staff_pins.new_pin') : t('staff_pins.give_pin')}
                    </Button>}
                  </div>
                ))
              )}
              {error && <p role="alert" className="text-sm text-red-700">{error}</p>}
            </div>
            <DialogFooter>
              <Button variant="outline" className="w-full" onClick={() => onOpenChange(false)}>
                {t('staff_pins.close')}
              </Button>
            </DialogFooter>
          </>
        )}
      </DialogContent>
    </Dialog>
  );
};

export default StaffPinsDialog;
