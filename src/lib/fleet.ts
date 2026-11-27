// Fleet — live pod inventory.
// Subscribes to the top-level `/pods` Firestore collection, populated by the
// cluster coordinator's Firestore bridge (cluster/, from Duet). It writes
// `last_heartbeat` every ~30 s; we derive an `offline` status client-side if the
// heartbeat is older than `STALE_AFTER_MS`. See docs/CONTROL_PLANE.md (/pods) for the schema.

import { useEffect, useMemo, useState } from 'react';
import { addDoc, collection, deleteDoc, doc, onSnapshot, orderBy, query, serverTimestamp, Timestamp } from 'firebase/firestore';
import type { DocumentData } from 'firebase/firestore';
import { db } from '../firebase';
import { useAuth } from './auth';
import { isPodAccent, type PodAccent } from './nodeAccent';
import { watchRun } from './jobs';
import { apiFetch, isDirectMode } from './mode';
import { useDirectState } from './directStream';

export type AcceleratorKind = 'cuda' | 'mps' | 'tpu' | 'cpu';
export type PodStatus = 'online' | 'busy' | 'offline' | 'degraded';
/** Node identity colour carried over from Duet: forge copper, mini lavender. */
export type { PodAccent };

export interface PodUtilisation {
  gpu_util_pct: number;
  vram_used_gb: number;
  temperature_c: number | null;   // null where the OS needs root to read it (Apple GPUs)
  power_w: number | null;
}

export interface PodHealthCheck {
  id: string;
  title: string;
  detail: string;
  status: 'pass' | 'warn' | 'fail';
  fix?: string | null;
}

/** What the coordinator knows about a node beyond the pod basics. */
export interface PodCluster {
  role: 'head' | 'worker';
  hardware: string;
  os: string;
  cpu_threads: number;
  ram_gb: number;
  cpu_first: boolean;             // CPU jobs try this node first (cluster.toml)
  portable: boolean;              // a laptop: it only runs what is pinned to it
  gpu_memory_gb: number;          // what the scheduler may hand out (Apple: the GPU wired limit)
  running_job_ids: string[];
  health: PodHealthCheck[];
  system: { cpu_util_pct: number; ram_used_gb: number; ram_total_gb: number; uptime_s: number } | null;
  /** Per-minute mean GPU utilisation (0..1), oldest first, up to an hour. */
  history: number[];
}

export interface Pod {
  id: string;                       // == pod_id
  display_name: string;
  machine: string;                  // the computer's own name; '' if cluster.toml gives none
  accelerator: {
    kind: AcceleratorKind;
    device_count: number;
    sku: string;
    memory_gb: number;
  };
  status: PodStatus;                // derived: 'offline' if heartbeat stale
  reportedStatus: PodStatus;        // what the agent wrote, before staleness override
  current_run_id: string | null;
  last_heartbeat_ms: number;        // epoch ms; 0 if never written
  agent_version: string;
  capabilities: string[];
  utilisation: PodUtilisation | null;
  host?: { hostname?: string; role?: string; tailscale_ip?: string | null };
  accent: PodAccent;
  cluster: PodCluster;
}

/** Heartbeat freshness budget. While an app is open the coordinator heartbeats every node every 30 s (it is
 *  told through /watches/fleet), so 120 s tolerates three missed beats. With no app open it slows to every
 *  2 minutes to save Firestore writes, so just after opening, older heartbeats are still trusted. */
export const STALE_AFTER_MS = 120_000;
const OPENED_AT = Date.now();
const staleAfter = (now: number) => (now - OPENED_AT < 30_000 ? 150_000 : STALE_AFTER_MS);

const tsToMs = (v: unknown): number => {
  if (!v) return 0;
  if (v instanceof Timestamp) return v.toMillis();
  if (typeof v === 'object' && v && 'toMillis' in v) {
    try { return (v as Timestamp).toMillis(); } catch { return 0; }
  }
  if (typeof v === 'number') return v;
  return 0;
};

const toPod = (id: string, raw: DocumentData, now: number): Pod => {
  const heartbeat = tsToMs(raw.last_heartbeat);
  const reported: PodStatus = (raw.status as PodStatus) ?? 'offline';
  const stale = heartbeat === 0 || (now - heartbeat) > staleAfter(now);
  return {
    id,
    display_name: raw.display_name ?? id,
    machine: raw.machine ?? '',
    accelerator: {
      kind: raw.accelerator?.kind ?? 'cpu',
      device_count: raw.accelerator?.device_count ?? 0,
      sku: raw.accelerator?.sku ?? 'Unknown',
      memory_gb: raw.accelerator?.memory_gb ?? 0,
    },
    status: stale ? 'offline' : reported,
    reportedStatus: reported,
    current_run_id: raw.current_run_id ?? null,
    last_heartbeat_ms: heartbeat,
    agent_version: raw.agent_version ?? '',
    capabilities: raw.capabilities ?? [],
    utilisation: raw.utilisation ?? null,
    host: raw.host,
    accent: isPodAccent(raw.accent) ? raw.accent : 'neutral',
    cluster: {
      role: raw.role === 'head' ? 'head' : 'worker',
      hardware: raw.hardware ?? '',
      os: raw.os ?? '',
      cpu_threads: raw.cpu_threads ?? 0,
      ram_gb: raw.ram_gb ?? 0,
      cpu_first: raw.cpu_first === true,
      portable: raw.portable === true,
      gpu_memory_gb: raw.gpu_memory_gb ?? 0,
      running_job_ids: raw.running_job_ids ?? [],
      health: Array.isArray(raw.health) ? raw.health : [],
      system: raw.system ?? null,
      history: Array.isArray(raw.utilisation_history) ? raw.utilisation_history : [],
    },
  };
};

export interface FleetState {
  pods: Pod[];
  loading: boolean;
  error: string | null;
}

/** Live subscription to /pods. Re-derives `status` from heartbeat freshness
 *  on every snapshot AND on a 15 s interval (so a pod's card flips to
 *  'offline' even without a fresh write). */
export const useFleet = (): FleetState => {
  const { user } = useAuth();
  const direct = isDirectMode();
  const directState = useDirectState(direct);
  const [directNow, setDirectNow] = useState(() => Date.now());
  const [pods, setPods] = useState<Pod[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  // Firestore subscription. Keyed on uid: /pods needs a signed-in reader,
  // and a listener opened while signed out dies with permission-denied
  // and never recovers, so re-subscribe whenever the user changes.
  useEffect(() => {
    if (direct) return;
    const q = query(collection(db, 'pods'), orderBy('display_name'));
    const stopWatching = user?.uid ? watchRun('fleet', 'fleet_until') : null;   // ask for 30 s heartbeats while open
    const unsub = onSnapshot(
      q,
      (snap) => {
        const now = Date.now();
        // Only the coordinator writes /pods now; anything else is left over from before it.
        setPods(snap.docs.filter((d) => d.data().managed_by === 'nexus-coordinator').map((d) => toPod(d.id, d.data(), now)));
        setLoading(false);
        setError(null);
      },
      (err) => {
        // Permission-denied is the common shape if the user is signed out
        // before the rules permit reads — surface it but don't throw.
        setError(err.message);
        setLoading(false);
      },
    );
    return () => { stopWatching?.(); unsub(); };
  }, [direct, user?.uid]);

  // Tick: re-derive staleness without waiting for the next Firestore write.
  useEffect(() => {
    if (direct) {
      if (directState.pods.length === 0) return;
      const interval = setInterval(() => setDirectNow(Date.now()), 15_000);
      return () => clearInterval(interval);
    }
    if (pods.length === 0) return;
    const interval = setInterval(() => {
      setPods((prev) => {
        const now = Date.now();
        let changed = false;
        const next = prev.map((p) => {
          const stale = p.last_heartbeat_ms === 0 || (now - p.last_heartbeat_ms) > staleAfter(now);
          const newStatus: PodStatus = stale ? 'offline' : p.reportedStatus;
          if (newStatus !== p.status) { changed = true; return { ...p, status: newStatus }; }
          return p;
        });
        return changed ? next : prev;
      });
    }, 15_000);
    return () => clearInterval(interval);
  }, [direct, directState.pods.length, pods.length]);

  const directPods = useMemo(
    () => (direct ? directState.pods.map((d) => toPod(String(d.pod_id ?? ''), d as DocumentData, directNow)) : []),
    [direct, directState.pods, directNow],
  );

  if (direct) {
    return { pods: directPods, loading: directState.loading, error: directState.error };
  }
  return { pods, loading, error };
};

/** The coordinator's bridge: today's Firestore writes against the free tier, and when it last reported. */
export interface BridgeStatus { writesToday: number; quota: number; updatedMs: number }

export function useBridgeStatus(): BridgeStatus | null {
  const { user } = useAuth();
  const direct = isDirectMode();
  const [status, setStatus] = useState<BridgeStatus | null>(null);
  useEffect(() => {
    if (direct || !user) return;
    return onSnapshot(doc(db, 'status', 'bridge'), (snap) => {
      const d = snap.data();
      setStatus(d ? { writesToday: Number(d.writes_today) || 0, quota: Number(d.write_quota) || 20_000,
                      updatedMs: d.updated_at instanceof Timestamp ? d.updated_at.toMillis() : 0 } : null);
    }, () => setStatus(null));
  }, [direct, user]);
  return direct || !user ? null : status;
}

/** Start agent on an offline node (/node_requests): the coordinator starts that node's agent over SSH
 *  (cluster/nexus_cluster/server/revive.py) and says what happened. Resolves once it has answered. */
export async function startAgent(node: string, uid: string): Promise<{ ok: boolean; message: string }> {
  if (isDirectMode()) {
    const res = await apiFetch(`/v1/nodes/${encodeURIComponent(node)}/start`, { method: 'POST' });
    const d = (await res.json()) as { ok?: boolean; message?: string };
    return { ok: Boolean(d.ok), message: String(d.message ?? '') };
  }
  const ref = await addDoc(collection(db, 'node_requests'), {
    kind: 'start', node, requested_by_uid: uid, requested_at: serverTimestamp(), status: 'pending',
  });
  return new Promise((resolve) => {
    let unsub = () => {};
    const finish = (ok: boolean, message: string) => {
      clearTimeout(timer); unsub(); deleteDoc(ref).catch(() => {});
      resolve({ ok, message });
    };
    const timer = setTimeout(() => finish(false, "The coordinator didn't answer. Is atlas up?"), 120_000);
    unsub = onSnapshot(ref, (snap) => {
      const d = snap.data();
      if (d?.status === 'done' || d?.status === 'failed') finish(d.status === 'done', String(d.message ?? ''));
    }, (e) => finish(false, e.message));
  });
}
