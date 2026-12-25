// Console event stream — derived from live /pods and /runs state.
// Job logs are in the run views (/run_logs); this is the cluster's
// high-signal state changes — nodes coming online, runs starting and
// finishing, progress milestones, cancellations. This hook diffs each
// snapshot against the previous one and appends the deltas as
// human-readable log lines, capped at a fixed ring-buffer size.
//
// Use it at the top of a component and feed its `events` straight to the
// Console tab's render. No subscriptions of its own; it is purely
// derived from the data already flowing through useFleet + useRuns.

import { useState } from 'react';
import type { Pod, PodStatus } from './fleet';
import type { Run, RunStatus } from './runs';

export type ConsoleSeverity = 'info' | 'success' | 'warn' | 'error';

export interface ConsoleEvent {
  id: string;          // monotonic
  ts: number;          // epoch ms
  source: string;      // 'pod' | 'run' | 'agent' | 'system'
  severity: ConsoleSeverity;
  message: string;
}

const RING_SIZE = 200;
const PROGRESS_LOG_GAP = 0.25;   // log at most one progress line per quarter of a run

let _seq = 0;
const _id = (): string => `e${_seq++}`;

const fmtAge = (ms: number): string => {
  const s = Math.max(0, Math.round(ms / 1000));
  if (s < 60)     return `${s}s`;
  if (s < 3600)   return `${Math.round(s / 60)}m`;
  return `${Math.round(s / 3600)}h`;
};

// Snapshots we hold across renders to compute deltas. Map keyed by id so
// adds and removes are diffable in O(n).
interface PodSnap {
  status: PodStatus;
  current_run_id: string | null;
  last_heartbeat_ms: number;
}
interface RunSnap {
  status: RunStatus;
  cancel_requested: boolean;
  last_logged: number;             // the progress (0..1) last logged; we log every PROGRESS_LOG_GAP
  progress: number;
}

interface Seen {
  pods: Pod[] | null;              // the arrays last diffed (null before the first)
  runs: Run[] | null;
  podSnaps: Map<string, PodSnap>;
  runSnaps: Map<string, RunSnap>;
  events: ConsoleEvent[];
}

/** The next state: the new snapshots, and the old events plus a line for each change since `last`. The first
 *  call only seeds the snapshots, so opening the console doesn't replay the whole fleet. */
const advance = (last: Seen, pods: Pod[], runs: Run[]): Seen => {
  const seeded = last.pods !== null;
  const next: ConsoleEvent[] = [];
  const now = Date.now();

  // ── pods diff ──────────────────────────────────────────────────────
  const podMap = new Map<string, PodSnap>();
  for (const p of pods) {
    podMap.set(p.id, {
      status: p.status,
      current_run_id: p.current_run_id,
      last_heartbeat_ms: p.last_heartbeat_ms,
    });
  }
  if (seeded) {
    for (const [id, cur] of podMap) {
      const prev = last.podSnaps.get(id);
      if (!prev) {
        next.push(line('pod', 'success', `pod ${id} registered`));
        continue;
      }
      if (prev.status !== cur.status) {
        if (cur.status === 'offline') {
          const age = cur.last_heartbeat_ms ? fmtAge(now - cur.last_heartbeat_ms) : 'never';
          next.push(line('pod', 'warn', `pod ${id} went offline (last heartbeat ${age} ago)`));
        } else if (prev.status === 'offline') {
          next.push(line('pod', 'success', `pod ${id} came back online`));
        } else if (cur.status === 'busy' && prev.status !== 'busy') {
          const ref = cur.current_run_id ? cur.current_run_id.slice(-12) : '?';
          next.push(line('pod', 'info', `pod ${id} accepted run ${ref}`));
        } else if (prev.status === 'busy' && cur.status === 'online') {
          next.push(line('pod', 'info', `pod ${id} freed`));
        } else {
          next.push(line('pod', 'info', `pod ${id} status → ${cur.status}`));
        }
      } else if (cur.current_run_id !== prev.current_run_id) {
        const ref = cur.current_run_id ? cur.current_run_id.slice(-12) : 'idle';
        next.push(line('pod', 'info', `pod ${id} now on run ${ref}`));
      }
    }
    for (const id of last.podSnaps.keys()) {
      if (!podMap.has(id)) {
        next.push(line('pod', 'warn', `pod ${id} removed from fleet`));
      }
    }
  }
  last.podSnaps = podMap;

  // ── runs diff ──────────────────────────────────────────────────────
  const runMap = new Map<string, RunSnap>();
  for (const r of runs) {
    const progress = r.cluster.progress ?? 0;
    const prev = last.runSnaps.get(r.id);
    runMap.set(r.id, {
      status: r.status,
      cancel_requested: r.cancel_requested,
      last_logged: prev ? prev.last_logged : progress,
      progress,
    });
  }
  if (seeded) {
    for (const r of runs) {
      const cur = runMap.get(r.id)!;
      const prev = last.runSnaps.get(r.id);
      if (!prev) {
        next.push(line(
          'run', sevForRun(cur.status),
          `${cur.status === 'completed' ? 'observed completed run' : cur.status === 'failed' ? 'observed failed run' : 'run started'} ${r.spec.name} on ${r.pod_id} (phase ${r.spec.phase})`,
        ));
        continue;
      }
      if (prev.status !== cur.status) {
        next.push(line('run', sevForRun(cur.status), `run ${r.spec.name} → ${cur.status}`));
      }
      if (cur.cancel_requested && !prev.cancel_requested) {
        next.push(line('run', 'warn', `cancel requested for run ${r.spec.name}`));
      }
      // Progress: emit when the job's reported progress crosses the next PROGRESS_LOG_GAP boundary.
      if (cur.progress >= prev.last_logged + PROGRESS_LOG_GAP) {
        const m = r.cluster.metric;
        const last = m?.values.length ? m.values[m.values.length - 1] : null;
        next.push(line('run', 'info',
          `run ${r.spec.name} ${Math.round(cur.progress * 100)}%` + (m && last !== null ? ` · ${m.name}=${last.toFixed(3)}` : ''),
        ));
        runMap.get(r.id)!.last_logged = cur.progress;
      } else {
        // carry the previous mark forward so we don't reset on every render
        runMap.get(r.id)!.last_logged = prev.last_logged;
      }
    }
    // No remove-emit for runs — completed runs stay in /runs as archive.
  }
  let events = last.events;
  for (const e of next) events = append(events, e);
  return { pods, runs, podSnaps: podMap, runSnaps: runMap, events };
};

export const useConsoleEvents = (pods: Pod[], runs: Run[]): ConsoleEvent[] => {
  const [seen, setSeen] = useState<Seen>(() => ({
    pods: null, runs: null, podSnaps: new Map(), runSnaps: new Map(),
    // The seeding line, so the user knows the stream is live.
    events: [{ id: _id(), ts: Date.now(), source: 'system', severity: 'info', message: 'Console attached · subscribing to /pods and /runs' }],
  }));
  // Diff during render when the inputs change (React's "adjusting state when a prop changes"), not in an effect.
  if (seen.pods !== pods || seen.runs !== runs) setSeen(advance(seen, pods, runs));
  return seen.events;
};

const line = (source: ConsoleEvent['source'], severity: ConsoleSeverity, message: string): ConsoleEvent => ({
  id: _id(),
  ts: Date.now(),
  source,
  severity,
  message,
});

const append = (buf: ConsoleEvent[], e: ConsoleEvent): ConsoleEvent[] => {
  const next = buf.length >= RING_SIZE ? buf.slice(buf.length - RING_SIZE + 1) : buf.slice();
  next.push(e);
  return next;
};

const sevForRun = (s: RunStatus): ConsoleSeverity => {
  switch (s) {
    case 'completed': return 'success';
    case 'failed':    return 'error';
    case 'cancelled': return 'warn';
    case 'held':      return 'info';
    case 'queued':    return 'info';
    case 'starting':  return 'info';
    case 'running':   return 'info';
  }
};

/** Pretty timestamp HH:MM:SS for the log line gutter. */
export const fmtConsoleTs = (ms: number): string => {
  const d = new Date(ms);
  const h = String(d.getHours()).padStart(2, '0');
  const m = String(d.getMinutes()).padStart(2, '0');
  const s = String(d.getSeconds()).padStart(2, '0');
  return `${h}:${m}:${s}`;
};

/** Tailwind class for a given severity. */
export const severityClass = (sev: ConsoleSeverity): string => {
  switch (sev) {
    case 'success': return 'text-[var(--v-ok)]';
    case 'warn':    return 'text-[var(--v-warn)]';
    case 'error':   return 'text-[var(--v-err)]';
    case 'info':    return 'text-oracle-muted';
  }
};
