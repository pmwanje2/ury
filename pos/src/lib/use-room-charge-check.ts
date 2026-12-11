import { useCallback, useState } from 'react';
import { call } from '@ury/core';
import { t } from '../i18n';
import { paymentError } from './payment-error';

export interface RoomMatchCandidate {
  ok?: boolean;
  reservation?: string;
  room_number?: string;
  room?: string;
  guest_name?: string;
  departure?: string;
  folio?: string;
  posting_allowed?: boolean;
  no_post?: unknown;
  limit?: number | null;
  balance?: number;
  available?: number | null;
  currency?: string;
  charge_amount?: number | null;
  override_required?: boolean;
  reason_code?: string | null;
  reason?: string | null;
}

export interface PaymentDialogRoomCheck {
  room: string;
  roomNumber?: string;
  reservation?: string;
  guestName?: string;
  departure?: string;
  folio?: string;
  label?: string;
  ok: boolean;
  error?: string;
  overrideRequired?: boolean;
  noPost?: boolean;
  limit?: number | null;
  balance?: number;
  available?: number | null;
  currency?: string;
  chargeAmount?: number | null;
  reason?: string | null;
}

export type RoomCandidate = {
  reservation: string;
  guest_name: string;
  room: string;
  folio?: string;
  departure?: string;
  posting_allowed?: boolean;
  override_required?: boolean;
  no_post?: boolean;
  limit?: number | null;
  balance?: number;
  available?: number | null;
  currency?: string;
  charge_amount?: number | null;
  reason_code?: string | null;
  reason?: string | null;
};

export type RoomCheckState =
  | { status: 'idle' }
  | { status: 'checking' }
  | { status: 'choose'; matches: RoomCandidate[]; message?: string }
  | { status: 'ok'; candidate: RoomCandidate }
  | { status: 'override_required'; candidate: RoomCandidate; message: string }
  | { status: 'blocked'; message: string; candidate?: RoomCandidate };

export function isNoPostFlag(flag: unknown): boolean {
  return Boolean(flag && Number(flag) !== 0);
}

export function buildRoomLookupParams(opts: {
  posProfile: string;
  lookupMethod: string;
  query: string;
  amount: number;
  currency: string;
}): Record<string, unknown> {
  const queryText = opts.query.trim();
  const looksLikeSurname = /^[a-zA-Z\u00C0-\u024F\u0600-\u06FF\s'-]{2,}$/.test(queryText);
  const isRichVerifier = opts.lookupMethod.includes('verify_room_charge');
  if (looksLikeSurname) {
    return {
      pos_profile: opts.posProfile,
      surname: queryText,
      ...(opts.amount > 0 ? { amount: opts.amount, currency: opts.currency } : {}),
    };
  }
  if (isRichVerifier) {
    return {
      pos_profile: opts.posProfile,
      room: queryText,
      ...(opts.amount > 0 ? { amount: opts.amount, currency: opts.currency } : {}),
    };
  }
  return { pos_profile: opts.posProfile, room: queryText };
}

export function evaluateRoomMatch(
  match: RoomMatchCandidate,
  queryKey: string,
  currencyCode: string,
): PaymentDialogRoomCheck {
  const matchCurrency = match.currency || currencyCode;
  const isNoPost = isNoPostFlag(match.no_post);
  const roomNo = match.room_number || match.room || queryKey;
  if (match.ok === false || (!match.guest_name && !match.reservation)) {
    return {
      room: queryKey,
      ok: false,
      overrideRequired: false,
      limit: match.limit,
      balance: match.balance,
      available: match.available,
      currency: matchCurrency,
      error: match.reason || t('payment.room_check_failed'),
    };
  }
  if (match.override_required) {
    const reasonMsg = match.reason || (isNoPost ? t('payment.room_no_post') : t('payment.room_over_limit'));
    return {
      room: queryKey,
      roomNumber: roomNo,
      reservation: match.reservation,
      guestName: match.guest_name,
      departure: match.departure,
      folio: match.folio,
      ok: false,
      overrideRequired: true,
      noPost: isNoPost,
      limit: match.limit,
      balance: match.balance,
      available: match.available,
      currency: matchCurrency,
      chargeAmount: match.charge_amount ?? null,
      reason: reasonMsg,
      error: reasonMsg,
    };
  }
  if (isNoPost) {
    return {
      room: queryKey,
      ok: false,
      overrideRequired: false,
      noPost: true,
      limit: match.limit,
      balance: match.balance,
      available: match.available,
      currency: matchCurrency,
      chargeAmount: match.charge_amount ?? null,
      error: t('payment.room_no_post'),
    };
  }
  if (match.posting_allowed === false) {
    return {
      room: queryKey,
      roomNumber: roomNo,
      reservation: match.reservation,
      guestName: match.guest_name,
      departure: match.departure,
      folio: match.folio,
      ok: false,
      overrideRequired: false,
      limit: match.limit,
      balance: match.balance,
      available: match.available,
      currency: matchCurrency,
      chargeAmount: match.charge_amount ?? null,
      error: match.reason || t('payment.room_check_failed'),
    };
  }
  return {
    room: queryKey,
    roomNumber: roomNo,
    reservation: match.reservation,
    guestName: match.guest_name,
    departure: match.departure,
    folio: match.folio,
    ok: true,
    overrideRequired: false,
    noPost: false,
    limit: match.limit,
    balance: match.balance,
    available: match.available,
    currency: matchCurrency,
    chargeAmount: match.charge_amount ?? null,
    label: t('payment.room_match', {
      room: roomNo,
      guest: match.guest_name || '',
      departure: match.departure || '',
    }),
  };
}

function toRoomCandidate(match: RoomMatchCandidate, fallbackRoom = ''): RoomCandidate {
  return {
    reservation: match.reservation || '',
    guest_name: match.guest_name || '',
    room: match.room_number || match.room || fallbackRoom,
    folio: match.folio,
    departure: match.departure,
    posting_allowed: match.posting_allowed,
    override_required: match.override_required,
    no_post: isNoPostFlag(match.no_post),
    limit: match.limit,
    balance: match.balance,
    available: match.available,
    currency: match.currency,
    charge_amount: match.charge_amount,
    reason_code: match.reason_code,
    reason: match.reason,
  };
}

function toStateFromEvaluation(evaluated: PaymentDialogRoomCheck, raw: RoomMatchCandidate): RoomCheckState {
  const candidate = toRoomCandidate(
    {
      ...raw,
      room_number: evaluated.roomNumber || raw.room_number || raw.room || evaluated.room,
      reservation: evaluated.reservation || raw.reservation,
      guest_name: evaluated.guestName || raw.guest_name,
      folio: evaluated.folio || raw.folio,
      currency: evaluated.currency || raw.currency,
      charge_amount: evaluated.chargeAmount ?? raw.charge_amount,
    },
    evaluated.room,
  );
  if (evaluated.ok) {
    return { status: 'ok', candidate };
  }
  if (evaluated.overrideRequired) {
    return {
      status: 'override_required',
      candidate,
      message: evaluated.error || evaluated.reason || t('payment.room_over_limit'),
    };
  }
  return {
    status: 'blocked',
    message: evaluated.error || t('payment.room_check_failed'),
    candidate: candidate.reservation || candidate.guest_name ? candidate : undefined,
  };
}

export function useRoomChargeCheck(opts: {
  posProfile: string;
  lookupMethod: string;
  amount: number;
  currency: string;
}): {
  state: RoomCheckState;
  check: (roomOrSurname: string) => Promise<void>;
  choose: (candidate: RoomCandidate) => void;
  prefill: (candidate: RoomCandidate) => void;
  reset: () => void;
  fields: (
    approval?: string,
    reason?: string,
  ) => {
    room_number: string;
    room_charge_stay: string;
    room_charge_approval?: string;
    room_charge_reason?: string;
  };
} {
  const { posProfile, lookupMethod, amount, currency } = opts;
  const [state, setState] = useState<RoomCheckState>({ status: 'idle' });

  const check = useCallback(
    async (roomOrSurname: string) => {
      const queryText = roomOrSurname.trim();
      if (!queryText || !lookupMethod) return;
      setState({ status: 'checking' });
      try {
        const params = buildRoomLookupParams({
          posProfile,
          lookupMethod,
          query: queryText,
          amount,
          currency,
        });
        const res = await call.get(lookupMethod, params);
        const msg = (
          res as { message?: RoomMatchCandidate & { matches?: RoomMatchCandidate[]; shared_room?: boolean } } | null
        )?.message;
        if (!msg) {
          setState({ status: 'blocked', message: t('payment.room_check_failed') });
          return;
        }
        if (Array.isArray(msg.matches) && msg.matches.length > 1) {
          setState({
            status: 'choose',
            matches: msg.matches.map((m) => toRoomCandidate(m, queryText)),
            message: msg.reason || t('payment.room_pick_guest'),
          });
          return;
        }
        if (Array.isArray(msg.matches) && msg.matches.length === 1) {
          const single = msg.matches[0];
          setState(toStateFromEvaluation(evaluateRoomMatch(single, queryText, currency), single));
          return;
        }
        setState(toStateFromEvaluation(evaluateRoomMatch(msg, queryText, currency), msg));
      } catch (err) {
        setState({
          status: 'blocked',
          message: paymentError(err, t('payment.room_check_failed'), t('payment.system_validation_error')),
        });
      }
    },
    [posProfile, lookupMethod, amount, currency],
  );

  const choose = useCallback(
    (candidate: RoomCandidate) => {
      const evaluated = evaluateRoomMatch(
        {
          ...candidate,
          room_number: candidate.room,
        },
        candidate.room,
        currency,
      );
      setState(toStateFromEvaluation(evaluated, { ...candidate, room_number: candidate.room }));
    },
    [currency],
  );

  const prefill = useCallback((candidate: RoomCandidate) => {
    setState({ status: 'ok', candidate });
  }, []);

  const reset = useCallback(() => {
    setState({ status: 'idle' });
  }, []);

  const fields = useCallback(
    (approval?: string, reason?: string) => {
      const candidate =
        state.status === 'ok' || state.status === 'override_required' ? state.candidate : undefined;
      const out: {
        room_number: string;
        room_charge_stay: string;
        room_charge_approval?: string;
        room_charge_reason?: string;
      } = {
        room_number: candidate?.room || '',
        room_charge_stay: candidate?.reservation || '',
      };
      if (approval) out.room_charge_approval = approval;
      if (reason) out.room_charge_reason = reason;
      return out;
    },
    [state],
  );

  return { state, check, choose, prefill, reset, fields };
}
