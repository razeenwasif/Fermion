// Runs — live training-run subscription.
// Backed by the /runs Firestore collection, written by the cluster
// coordinator's bridge (cluster/).
// See docs/CONTROL_PLANE.md (/runs) for the schema this hook expects.

import { useEffect, useMemo, useState } from 'react';
import { collection, deleteDoc, doc, onSnapshot, orderBy, query, Timestamp, updateDoc } from 'firebase/firestore';
import type { DocumentData } from 'firebase/firestore';
import { db } from '../firebase';
import { useAuth } from './auth';
import { apiFetch, isDirectMode } from './mode';
import { refreshDirectSnapshot, useDirectState } from './directStream';

// `queued` comes from the cluster coordinator: accepted, waiting for a node.
export type RunStatus = 'held' | 'queued' | 'starting' | 'running' | 'completed' | 'failed' | 'cancelled';
const KNOWN_STATUSES: ReadonlySet<unknown> = new Set<RunStatus>(['held', 'queued', 'starting', 'running', 'completed', 'failed', 'cancelled']);

export interface TrackedInfo {
  project: string | null; name: string | null; group: string | null;
  tags: string[]; notes: string | null;
  metric_names: string[];      // every series in /run_metrics, system/* included
  artifacts: number; alerts: number;
}

/** A coordinator job or serve, as the bridge publishes it to /runs. */
export interface Run {
  id: string;                  // == run_id
  run_id: string;
  pod_id: string;              // the node it runs on, or "queue" until it's placed
  request_id: string | null;
  sweep_id: string | null;         // parent sweep, if this run is a sweep trial
  created_by_uid: string | null;   // requester's uid
  spec: { name: string; phase: string };
  started_at_ms: number;
  finished_at_ms: number | null;
  status: RunStatus;
  exit_code: number | null;
  cancel_requested: boolean;
  command: string | null;      // the launch command, any endpoint key redacted
  cluster: {
    kind: 'job' | 'serve';
    reason: string;                  // placement / queue / exit explanation
    progress: number | null;         // 0..1 from DUET_PROGRESS
    progress_label: string | null;
    metric: { name: string; values: number[] } | null;
    accelerator: string;
    gpu_memory_gb: number;
    memory_gb: number;
    requested_by: string;            // a ticket: who is asking
    project_files: number;
    pin_node: string | null;
    cpus: number;
    time_limit_hours: number | null;
    project_name: string;
    queued_at_ms: number;
    trial: Record<string, string> | null;   // a sweep trial's parameter values
    /** What the job logged with fermion_track (docs/PHASE5.md); null for jobs that don't use it. */
    tracked: TrackedInfo | null;
    config: Record<string, unknown>;      // fermion_track config (hyperparameters)
    summary: Record<string, unknown>;     // each metric's last (or best) value, plus anything set by hand
  };
}

const tsToMs = (v: unknown): number => {
  if (!v) return 0;
  if (v instanceof Timestamp) return v.toMillis();
  if (typeof v === 'object' && v && 'toMillis' in v) {
    try { return (v as Timestamp).toMillis(); } catch { return 0; }
  }
  if (typeof v === 'number') return v;
  return 0;
};

const toRun = (id: string, raw: DocumentData): Run => ({
  id,
  run_id: raw.run_id ?? id,
  pod_id: raw.pod_id ?? 'unknown',
  request_id: raw.request_id ?? null,
  sweep_id: raw.sweep_id ?? null,
  created_by_uid: raw.created_by_uid ?? null,
  spec: { name: raw.spec?.name ?? id, phase: raw.spec?.phase ?? 'job' },
  started_at_ms: tsToMs(raw.started_at),
  finished_at_ms: raw.finished_at ? tsToMs(raw.finished_at) : null,
  status: KNOWN_STATUSES.has(raw.status) ? raw.status : 'running',   // a status from a newer coordinator mustn't break an older app
  exit_code: raw.exit_code ?? null,
  cancel_requested: Boolean(raw.cancel_requested),
  command: typeof raw.command === 'string' && raw.command ? raw.command : null,
  cluster: {
    kind: raw.kind === 'serve' ? 'serve' : 'job',
    reason: raw.reason ?? '',
    progress: typeof raw.progress === 'number' ? raw.progress : null,
    progress_label: raw.progress_label ?? null,
    metric: raw.metric?.name ? { name: raw.metric.name, values: raw.metric.values ?? [] } : null,
    accelerator: raw.accelerator ?? 'any',
    gpu_memory_gb: raw.gpu_memory_gb ?? 0,
    memory_gb: raw.memory_gb ?? 0,
    requested_by: raw.requested_by ?? '',
    project_files: raw.project_files ?? 0,
    pin_node: raw.pin_node ?? null,
    cpus: raw.cpus ?? 1,
    time_limit_hours: raw.time_limit_hours ?? null,
    project_name: raw.project_name ?? '',
    queued_at_ms: tsToMs(raw.queued_at),
    trial: raw.trial && typeof raw.trial === 'object'
      ? Object.fromEntries(Object.entries(raw.trial).map(([k, v]) => [k, String(v)])) : null,
    tracked: raw.tracked && typeof raw.tracked === 'object' ? {
      project: raw.tracked.project ?? null, name: raw.tracked.name ?? null, group: raw.tracked.group ?? null,
      tags: Array.isArray(raw.tracked.tags) ? raw.tracked.tags.map(String) : [], notes: raw.tracked.notes ?? null,
      metric_names: Array.isArray(raw.tracked.metric_names) ? raw.tracked.metric_names.map(String) : [],
      artifacts: Number(raw.tracked.artifacts) || 0, alerts: Number(raw.tracked.alerts) || 0,
    } : null,
    config: raw.config && typeof raw.config === 'object' ? raw.config : {},
    summary: raw.summary && typeof raw.summary === 'object' ? raw.summary : {},
  },
});

export interface RunsState {
  active: Run[];      // status in ('queued', 'starting', 'running')
  recent: Run[];      // status in ('completed', 'failed', 'cancelled'), newest first
  loading: boolean;
  error: string | null;
}

const ACTIVE_STATUSES: ReadonlySet<RunStatus> = new Set(['held', 'queued', 'starting', 'running']);

/** Subscribe to /runs, partitioned into in-flight vs recent. */
export const useRuns = (recentLimit = 10): RunsState => {
  const { user } = useAuth();
  const direct = isDirectMode();
  const directState = useDirectState(direct);
  const [state, setState] = useState<RunsState>({
    active: [], recent: [], loading: true, error: null,
  });

  // Keyed on uid for the same reason as useFleet: a listener that failed
  // with permission-denied before sign-in has to be reopened afterwards.
  useEffect(() => {
    if (direct) return;
    const q = query(collection(db, 'runs'), orderBy('started_at', 'desc'));
    const unsub = onSnapshot(
      q,
      (snap) => {
        // Only the coordinator writes /runs now; anything else is left over from before it.
        const runs = snap.docs.filter((d) => d.data().managed_by === 'nexus-coordinator').map((d) => toRun(d.id, d.data()));
        const active = runs.filter((r) => ACTIVE_STATUSES.has(r.status));
        const recent = runs.filter((r) => !ACTIVE_STATUSES.has(r.status)).slice(0, recentLimit);
        setState({ active, recent, loading: false, error: null });
      },
      (err) => setState({ active: [], recent: [], loading: false, error: err.message }),
    );
    return unsub;
  }, [direct, recentLimit, user?.uid]);

  const directResult = useMemo<RunsState>(() => {
    if (!direct) return state;
    const runs = directState.runs.map((d) => toRun(String(d.run_id ?? ''), d as DocumentData));
    return {
      active: runs.filter((r) => ACTIVE_STATUSES.has(r.status)),
      recent: runs.filter((r) => !ACTIVE_STATUSES.has(r.status)).slice(0, recentLimit),
      loading: directState.loading,
      error: directState.error,
    };
  }, [direct, directState.runs, directState.loading, directState.error, recentLimit, state]);

  return direct ? directResult : state;
};

/** Ask the coordinator to stop a run. Sets cancel_requested=true on the run doc; the firestore.rules block
 *  restricts this single-field toggle to the run's requester (or admin). The bridge hears it and stops the job. */
/** Waiting before it runs: a ticket, or in the queue. */
export const isWaiting = (r: { status: RunStatus }) => r.status === 'held' || r.status === 'queued';

export const cancelRun = async (runId: string): Promise<void> => {
  if (isDirectMode()) {
    await apiFetch(`/v1/jobs/${encodeURIComponent(runId)}/stop`, { method: 'POST' });
    await refreshDirectSnapshot().catch(() => {});
    return;
  }
  await updateDoc(doc(db, 'runs', runId), { cancel_requested: true });
};

/** Answer a ticket. An admin may write /runs; the bridge hears the field and accepts or declines the held job. */
export const answerTicket = async (runId: string, answer: 'accept' | 'decline'): Promise<void> => {
  if (isDirectMode()) {
    const verb = answer === 'accept' ? 'approve' : 'decline';
    await apiFetch(`/v1/jobs/${encodeURIComponent(runId)}/${verb}`, { method: 'POST' });
    await refreshDirectSnapshot().catch(() => {});
    return;
  }
  await updateDoc(doc(db, 'runs', runId), answer === 'accept' ? { accept_requested: true } : { decline_requested: true });
};

/** Delete a /runs/{id} doc. Only the run's creator (or admin) can succeed per the Firestore rules. The
 *  coordinator's job history and the files on the node stay. */
export const deleteRun = async (runId: string): Promise<void> => {
  if (isDirectMode()) {
    await apiFetch(`/v1/jobs/${encodeURIComponent(runId)}`, { method: 'DELETE' });
    await refreshDirectSnapshot().catch(() => {});
    return;
  }
  await deleteDoc(doc(db, 'runs', runId));
};

/** Human-friendly elapsed runtime. */
export const formatRuntime = (run: Run): string => {
  const end = run.finished_at_ms ?? Date.now();
  const ms = Math.max(0, end - run.started_at_ms);
  const h = Math.floor(ms / 3_600_000);
  const m = Math.floor((ms % 3_600_000) / 60_000);
  return `${h}h ${String(m).padStart(2, '0')}m`;
};

export interface RunProgress {
  frac: number | null;        // 0..1, as the job reports it (DUET_PROGRESS)
  etaMs: number | null;       // projected time left at the run's average pace
}

/** Progress and ETA from what the job reports. ETA extrapolates the average pace since start, so it is only
 *  offered for runs in flight that are past 1%. */
export const runProgress = (run: Run): RunProgress => {
  const reported = run.cluster.progress;
  if (reported === null) return { frac: null, etaMs: null };
  const frac = Math.min(1, Math.max(0, reported));
  const inFlight = run.status === 'starting' || run.status === 'running';
  const elapsed = Date.now() - run.started_at_ms;
  const etaMs = inFlight && frac > 0.01 && frac < 1 && elapsed > 0 ? (elapsed / frac) * (1 - frac) : null;
  return { frac, etaMs };
};
