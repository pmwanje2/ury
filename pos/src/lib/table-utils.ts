import type { Table, TableReservation } from './table-api';

export function compareTableNames(a: string, b: string): number {
  return a.localeCompare(b, undefined, { numeric: true, sensitivity: 'base' });
}

export function formatReservationTime(reservedAt?: string | null): string {
  if (!reservedAt) return '';
  try {
    const d = new Date(reservedAt.replace(' ', 'T'));
    if (!isNaN(d.getTime())) {
      const timeStr = d.toLocaleTimeString([], { hour: 'numeric', minute: '2-digit', hour12: true });
      const today = new Date();
      const isToday =
        d.getFullYear() === today.getFullYear() &&
        d.getMonth() === today.getMonth() &&
        d.getDate() === today.getDate();
      if (isToday) {
        return timeStr;
      }
      return `${d.toLocaleDateString([], { month: 'short', day: 'numeric' })} at ${timeStr}`;
    }
    return reservedAt;
  } catch {
    return reservedAt;
  }
}

const MS_PER_MINUTE = 60 * 1000;

/**
 * Whether a booking time falls inside the Branch's Minimum Reservation Notice:
 * it must start at least that many minutes from now, and a negative notice
 * accepts a time that many minutes back. The server makes the same check.
 */
export function isInsideReservationNotice(selected: Date, minNoticeMinutes: number, now = Date.now()): boolean {
  return selected.getTime() < now + minNoticeMinutes * MS_PER_MINUTE;
}

export function isReservationLockWindowActive(
  res: TableReservation | null | undefined,
  defaultBufferMinutes = 0
): boolean {
  if (!res || res.status !== 'Confirmed') return false;

  // The server decides on the site clock; a tablet's own clock never overrules it.
  if (typeof res.is_lock_window_active === 'boolean') return res.is_lock_window_active;

  // Fallback for a row without the server flag: [reserved_at - buffer, reserved_at + grace).
  const buf = res.buffer_minutes ?? defaultBufferMinutes;
  const grace = res.grace_minutes ?? 0;

  if (res.reserved_at) {
    try {
      const resDate = new Date(res.reserved_at.replace(' ', 'T'));
      if (!isNaN(resDate.getTime())) {
        const now = Date.now();
        return now >= resDate.getTime() - buf * 60 * 1000 && now < resDate.getTime() + grace * 60 * 1000;
      }
    } catch (_e) {
      // Ignore date parsing error
    }
  }

  return false;
}

export function parseMergedWith(mergedWith: string | null | undefined): string[] {
  if (!mergedWith) return [];
  return mergedWith
    .split(',')
    .map((name) => name.trim())
    .filter(Boolean);
}

export function isMergedTable(table: Table): boolean {
  return parseMergedWith(table.merged_with).length > 0;
}

function buildAdjacency(tables: Table[]): Map<string, Set<string>> {
  const tableNames = new Set(tables.map((t) => t.name));
  const adjacency = new Map<string, Set<string>>();

  for (const table of tables) {
    if (!adjacency.has(table.name)) {
      adjacency.set(table.name, new Set());
    }
    for (const partner of parseMergedWith(table.merged_with)) {
      if (!tableNames.has(partner)) continue;
      adjacency.get(table.name)!.add(partner);
      if (!adjacency.has(partner)) {
        adjacency.set(partner, new Set());
      }
      adjacency.get(partner)!.add(table.name);
    }
  }

  return adjacency;
}

export function getMergeGroupMembers(table: Table, allTables: Table[]): string[] {
  const adjacency = buildAdjacency(allTables);
  const visited = new Set<string>();
  const members: string[] = [];
  const queue = [table.name];

  while (queue.length > 0) {
    const name = queue.shift()!;
    if (visited.has(name)) continue;
    visited.add(name);
    members.push(name);
    for (const neighbor of adjacency.get(name) ?? []) {
      if (!visited.has(neighbor)) {
        queue.push(neighbor);
      }
    }
  }

  return members.sort(compareTableNames);
}

export function formatMergedTableLabel(
  primary: string | null | undefined,
  mergedTables?: string | null
): string {
  if (!primary) return '';
  const partners = parseMergedWith(mergedTables);
  if (!partners.length) return primary;
  return [primary, ...partners.sort(compareTableNames)].join(' + ');
}

export function formatMergedTableLabelFromGroup(members: string[]): string {
  if (!members.length) return '';
  return [...members].sort(compareTableNames).join(' + ');
}

function buildMergeClusters(tables: Table[]): string[][] {
  if (tables.length === 0) return [];

  const adjacency = buildAdjacency(tables);
  const visited = new Set<string>();
  const clusters: string[][] = [];

  for (const table of tables) {
    if (visited.has(table.name)) continue;

    const neighbors = adjacency.get(table.name);
    const hasMergeLinks = neighbors && neighbors.size > 0;

    if (!hasMergeLinks) {
      clusters.push([table.name]);
      visited.add(table.name);
      continue;
    }

    const cluster: string[] = [];
    const queue = [table.name];
    while (queue.length > 0) {
      const name = queue.shift()!;
      if (visited.has(name)) continue;
      visited.add(name);
      cluster.push(name);
      for (const neighbor of adjacency.get(name) ?? []) {
        if (!visited.has(neighbor)) {
          queue.push(neighbor);
        }
      }
    }
    clusters.push(cluster.sort(compareTableNames));
  }

  clusters.sort((a, b) => compareTableNames(a[0], b[0]));
  return clusters;
}

export function getTableRenderGroups(tables: Table[]): Table[][] {
  const tableByName = new Map(tables.map((t) => [t.name, t]));
  return buildMergeClusters(tables).map((cluster) =>
    cluster
      .map((name) => tableByName.get(name))
      .filter((t): t is Table => Boolean(t))
  );
}

export function sortTablesByMergeGroups(tables: Table[]): Table[] {
  return getTableRenderGroups(tables).flat();
}
