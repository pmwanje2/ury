/**
 * Shared types, date utilities, and structured refusal decoder for
 * operational branch day-close guardrails (FIN-DAYCLOSE-001..009).
 */

export type CloseWindowState =
  | 'catching_up'
  | 'eligible'
  | 'early_blocked'
  | 'early_override_eligible'
  | 'future_blocked'
  | 'stuck_date';

export interface EarlyCloseReasonOption {
  code: string;
  label: string;
}

export const DEFAULT_EARLY_CLOSE_REASONS: EarlyCloseReasonOption[] = [
  { code: 'SEASONAL_SHUTDOWN', label: 'Seasonal / temporary closure' },
  { code: 'EMERGENCY_EARLY_CLOSE', label: 'Emergency / force majeure early close' },
  { code: 'PROPERTY_TRANSFER_CUTOVER', label: 'Ownership transfer / system cutover' },
  { code: 'AUDIT_CORRECTION_APPROVED', label: 'Finance-approved audit alignment' },
  { code: 'OTHER', label: 'Other (explain in rationale)' },
];

export interface LastClosedDay {
  day_close: string;
  business_date: string;
  status: string;
  run_trigger?: string | null;
  closed_by?: string | null;
  closed_by_name?: string | null;
  closed_at_utc?: string | null;
  closed_at_local?: string | null;
  elapsed_minutes: number;
  open_tills_count: number;
  early_close_override: boolean;
  early_close_reason_code?: string | null;
}

export interface StuckDateInfo {
  day_close: string;
  status: string;
  business_date: string;
  run_trigger?: string | null;
}

export interface CloseWindow {
  state: CloseWindowState;
  expected_business_date: string;
  earliest_manual_close_time: string;
  earliest_manual_close_at_local: string;
  earliest_manual_close_at_utc: string;
  cooldown_minutes: number;
  cooldown_until_local: string | null;
  cooldown_until_utc: string | null;
  eligible_at_local: string;
  eligible_at_utc: string;
  seconds_until_eligible: number;
  policy_source: 'company_floor' | 'branch_setting' | 'default' | string;
  recently_closed: boolean;
  recently_closed_window_minutes: number;
  auto_audit_enabled: boolean;
  auto_audit_next_run_local: string | null;
  early_close_override_allowed: boolean;
  early_close_reason_codes: EarlyCloseReasonOption[];
}

export interface CloseDayContext {
  branch: string;
  company?: string | null;
  branch_timezone: string;
  branch_date: string;
  branch_now: string;
  branch_now_utc?: string;
  business_date: string;
  managed_by_hotel_audit?: boolean;
  linked_property?: string | null;
  hotel_audit_notice?: string | null;
  last_closed_day?: LastClosedDay | null;
  stuck_date?: StuckDateInfo | null;
  effective_floor_notice?: string | null;
  close_window: CloseWindow;
}

export interface DayCloseRefusalExpected {
  current_business_date?: string;
  closed_day_close?: string;
  closed_trigger?: string;
  closed_at_local?: string;
  eligible_at_local?: string;
  cooldown_until_local?: string | null;
  auto_audit_next_run_local?: string | null;
  branch_date?: string;
  retry_after_ms?: number;
  confirm_business_date?: string;
  min_length?: number;
  allowed_reason_codes?: string[];
  format?: string;
  [key: string]: unknown;
}

export interface DayCloseRefusal {
  rule_id: string;
  reason_code: string;
  stage: string;
  recoverable: boolean;
  retryable: boolean;
  message: string;
  field?: string;
  expected?: DayCloseRefusalExpected;
  last_closed_day?: LastClosedDay | null;
  close_window?: CloseWindow | null;
}

export interface CloseBranchDayParams {
  branch: string;
  expected_business_date: string;
  early_close_override?: 0 | 1;
  early_close_reason_code?: string;
  early_close_rationale?: string;
  confirm_business_date?: string;
  notes?: string;
}

export interface CloseBranchDayResult {
  day_close: string;
  branch: string;
  company?: string | null;
  business_date: string;
  next_business_date: string;
  status: string;
  run_trigger?: string;
  closed_by?: string;
  closed_by_name?: string;
  closed_at_utc?: string;
  closed_at_local?: string;
  open_tills_count?: number;
  early_close_override?: boolean;
  early_close_reason_code?: string | null;
}

export interface RecoverStuckDateResult {
  ok: boolean;
  day_close: string;
  branch: string;
  business_date: string;
  next_business_date: string;
}

interface RuleDefaultMeta {
  reason_code: string;
  stage: string;
  recoverable: boolean;
  retryable: boolean;
}

const DAY_CLOSE_RULE_DEFAULTS: Record<string, RuleDefaultMeta> = {
  'FIN-DAYCLOSE-001': { reason_code: 'FIN-DAYCLOSE-DATE-REQUIRED', stage: 'mandatory', recoverable: true, retryable: false },
  'FIN-DAYCLOSE-002': { reason_code: 'FIN-DAYCLOSE-DATE-CONFLICT', stage: 'optimistic_lock_conflict', recoverable: true, retryable: false },
  'FIN-DAYCLOSE-003': { reason_code: 'FIN-DAYCLOSE-EARLY-BLOCKED', stage: 'controller_validate', recoverable: false, retryable: false },
  'FIN-DAYCLOSE-004': { reason_code: 'FIN-DAYCLOSE-OVERRIDE-DENIED', stage: 'permission_doctype', recoverable: false, retryable: false },
  'FIN-DAYCLOSE-005': { reason_code: 'FIN-DAYCLOSE-REASON-REQUIRED', stage: 'mandatory', recoverable: true, retryable: false },
  'FIN-DAYCLOSE-006': { reason_code: 'FIN-DAYCLOSE-FUTURE-DATE-BLOCKED', stage: 'controller_validate', recoverable: false, retryable: false },
  'FIN-DAYCLOSE-007': { reason_code: 'FIN-DAYCLOSE-LOCK-BUSY', stage: 'optimistic_lock_conflict', recoverable: true, retryable: true },
  'FIN-DAYCLOSE-008': { reason_code: 'FIN-DAYCLOSE-POLICY-BOUNDS', stage: 'controller_validate', recoverable: true, retryable: false },
  'FIN-DAYCLOSE-009': { reason_code: 'FIN-DAYCLOSE-CONFIRM-MISMATCH', stage: 'controller_validate', recoverable: true, retryable: false },
};

const RULE_ID_RE = /\b(FIN-DAYCLOSE-00[1-9])\b/;

function isRecord(value: unknown): value is Record<string, unknown> {
  return Boolean(value) && typeof value === 'object' && !Array.isArray(value);
}

function asDayCloseRefusal(raw: unknown): DayCloseRefusal | null {
  if (!isRecord(raw)) return null;
  const rule_id = typeof raw.rule_id === 'string' ? raw.rule_id.trim() : '';
  const reason_code = typeof raw.reason_code === 'string' ? raw.reason_code.trim() : '';
  if (!rule_id && !reason_code) return null;
  const defaults = DAY_CLOSE_RULE_DEFAULTS[rule_id];
  return {
    rule_id: rule_id || reason_code,
    reason_code: reason_code || defaults?.reason_code || rule_id,
    stage: typeof raw.stage === 'string' ? raw.stage : defaults?.stage ?? 'controller_validate',
    recoverable: typeof raw.recoverable === 'boolean' ? raw.recoverable : defaults?.recoverable ?? true,
    retryable: typeof raw.retryable === 'boolean' ? raw.retryable : defaults?.retryable ?? false,
    message: typeof raw.message === 'string' ? raw.message : '',
    ...(typeof raw.field === 'string' ? { field: raw.field } : {}),
    ...(isRecord(raw.expected) ? { expected: raw.expected as DayCloseRefusalExpected } : {}),
    ...(isRecord(raw.last_closed_day)
      ? { last_closed_day: raw.last_closed_day as unknown as LastClosedDay }
      : raw.last_closed_day === null
        ? { last_closed_day: null }
        : {}),
    ...(isRecord(raw.close_window)
      ? { close_window: raw.close_window as unknown as CloseWindow }
      : raw.close_window === null
        ? { close_window: null }
        : {}),
  };
}

function collectServerMessages(rawServerMessages: unknown, out: string[]): void {
  let entries: unknown[] = [];
  if (typeof rawServerMessages === 'string' && rawServerMessages.trim()) {
    try {
      const parsed = JSON.parse(rawServerMessages) as unknown;
      if (Array.isArray(parsed)) entries = parsed;
    } catch {
      out.push(rawServerMessages);
      return;
    }
  } else if (Array.isArray(rawServerMessages)) {
    entries = rawServerMessages;
  }

  for (const entry of entries) {
    if (typeof entry === 'string') {
      try {
        const inner = JSON.parse(entry) as unknown;
        if (typeof inner === 'string') {
          out.push(inner);
        } else if (isRecord(inner) && typeof inner.message === 'string') {
          out.push(inner.message);
        } else {
          out.push(entry);
        }
      } catch {
        out.push(entry);
      }
    } else if (isRecord(entry) && typeof entry.message === 'string') {
      out.push(entry.message);
    }
  }
}

function collectExcStrings(rawExc: unknown, out: string[]): void {
  if (typeof rawExc === 'string' && rawExc.trim()) {
    try {
      const parsed = JSON.parse(rawExc) as unknown;
      if (Array.isArray(parsed)) {
        for (const item of parsed) {
          if (typeof item === 'string') out.push(item);
        }
      } else if (typeof parsed === 'string') {
        out.push(parsed);
      } else {
        out.push(rawExc);
      }
    } catch {
      out.push(rawExc);
    }
  } else if (Array.isArray(rawExc)) {
    for (const item of rawExc) {
      if (typeof item === 'string') out.push(item);
    }
  }
}

function matchRefusalText(raw: string, sanitizedMessage?: string): DayCloseRefusal | null {
  const codeMatch = RULE_ID_RE.exec(raw);
  if (codeMatch) {
    const ruleId = codeMatch[1];
    const meta = DAY_CLOSE_RULE_DEFAULTS[ruleId];
    return {
      rule_id: ruleId,
      reason_code: meta.reason_code,
      stage: meta.stage,
      recoverable: meta.recoverable,
      retryable: meta.retryable,
      message: sanitizedMessage ?? raw,
    };
  }
  const byReason = Object.entries(DAY_CLOSE_RULE_DEFAULTS).find(([, meta]) => raw.includes(meta.reason_code));
  if (byReason) {
    const [ruleId, meta] = byReason;
    return {
      rule_id: ruleId,
      reason_code: meta.reason_code,
      stage: meta.stage,
      recoverable: meta.recoverable,
      retryable: meta.retryable,
      message: sanitizedMessage ?? raw,
    };
  }
  return null;
}

/**
 * Extract structured FIN-DAYCLOSE-001..009 refusal metadata from any API error
 * object (structured `day_close_refusal`, Axios `response.data`, JSON `body`,
 * `_server_messages`, `exception`, or `exc`).
 */
export function parseDayCloseRefusal(err: unknown): DayCloseRefusal | null {
  if (!isRecord(err)) return null;

  const direct = asDayCloseRefusal(err.day_close_refusal);
  if (direct) return direct;

  const responseObj = isRecord(err.response) ? err.response : isRecord(err.httpResponse) ? err.httpResponse : null;
  const responseData = responseObj && isRecord(responseObj.data) ? responseObj.data : responseObj;

  let parsedBody: Record<string, unknown> | null = null;
  if (typeof err.body === 'string' && err.body.trim()) {
    try {
      const json = JSON.parse(err.body) as unknown;
      if (isRecord(json)) parsedBody = json;
    } catch {
      /* non-JSON body */
    }
  }

  for (const container of [responseData, parsedBody, isRecord(err.data) ? err.data : null]) {
    if (!container) continue;
    const fromContainer = asDayCloseRefusal(container.day_close_refusal);
    if (fromContainer) return fromContainer;
    if (isRecord(container.message)) {
      const nested = asDayCloseRefusal(container.message.day_close_refusal);
      if (nested) return nested;
    }
  }

  const texts: string[] = [];
  if (typeof err.message === 'string') texts.push(err.message);
  if (typeof err.exception === 'string') texts.push(err.exception);
  collectServerMessages(err._server_messages, texts);

  for (const container of [responseData, parsedBody]) {
    if (!container) continue;
    if (typeof container.exception === 'string') texts.push(container.exception);
    collectServerMessages(container._server_messages, texts);
  }

  for (const text of texts) {
    const matched = matchRefusalText(text);
    if (matched) return matched;
  }

  const excTraces: string[] = [];
  collectExcStrings(err.exc, excTraces);
  for (const container of [responseData, parsedBody]) {
    if (container) collectExcStrings(container.exc, excTraces);
  }

  for (const trace of excTraces) {
    const lines = trace
      .split(/\r?\n/)
      .map((line) => line.trim())
      .filter(Boolean);
    const tail = lines[lines.length - 1] ?? '';
    const codeMatch = RULE_ID_RE.exec(trace);
    const concise =
      codeMatch && tail.includes(codeMatch[1])
        ? tail.slice(tail.indexOf(codeMatch[1]))
        : codeMatch
          ? `${codeMatch[1]}: ${DAY_CLOSE_RULE_DEFAULTS[codeMatch[1]].reason_code}`
          : '';
    const matched = matchRefusalText(trace, concise || undefined);
    if (matched) {
      if (!concise) matched.message = `${matched.rule_id}: ${matched.reason_code}`;
      return matched;
    }
  }

  return null;
}

export function isDateConflictRefusal(refusal: DayCloseRefusal | null): boolean {
  return Boolean(refusal && (refusal.rule_id === 'FIN-DAYCLOSE-002' || refusal.reason_code === 'FIN-DAYCLOSE-DATE-CONFLICT'));
}

export function isLockBusyRefusal(refusal: DayCloseRefusal | null): boolean {
  return Boolean(refusal && (refusal.rule_id === 'FIN-DAYCLOSE-007' || refusal.reason_code === 'FIN-DAYCLOSE-LOCK-BUSY'));
}

/** Pure UTC civil YYYY-MM-DD arithmetic so browser timezone/DST never shifts days. */
export function addCivilDays(isoDate: string, days: number): string {
  const m = /^(\d{4})-(\d\d)-(\d\d)/.exec(String(isoDate || ''));
  if (!m) return isoDate;
  const dt = new Date(Date.UTC(Number(m[1]), Number(m[2]) - 1, Number(m[3]) + days));
  const y = dt.getUTCFullYear();
  const mo = String(dt.getUTCMonth() + 1).padStart(2, '0');
  const d = String(dt.getUTCDate()).padStart(2, '0');
  return `${y}-${mo}-${d}`;
}

export function extractLocalTime(iso?: string | null): string {
  const m = /[T ](\d\d:\d\d)/.exec(String(iso ?? ''));
  return m ? m[1] : '';
}

export function extractLocalDate(iso?: string | null): string {
  const m = /^(\d{4}-\d\d-\d\d)/.exec(String(iso ?? ''));
  return m ? m[1] : '';
}

export function formatLocalDateTime(iso?: string | null): string {
  const d = extractLocalDate(iso);
  const tm = extractLocalTime(iso);
  if (d && tm) return `${d} ${tm}`;
  return d || tm || '—';
}
