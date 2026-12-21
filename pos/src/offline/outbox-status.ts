// The outbox's own offline view per till profile: navigator offline, gateway
// unreachable, or a provisional session not yet verified. useOutbox publishes
// it; the cart store reads it so an offline outbox never grows a sent row in
// place (the append=1 capture must never name a sent row). Dependency-free:
// the store cannot import the queue (root-store -> config-slice -> pos-store).
const offlineByProfile = new WeakMap<object, boolean>();

export function publishOutboxOffline(profile: object, offline: boolean): void {
  offlineByProfile.set(profile, offline);
}

export function isOutboxOffline(profile: object | null | undefined): boolean {
  return !!profile && offlineByProfile.get(profile) === true;
}
