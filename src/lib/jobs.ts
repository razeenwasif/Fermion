// Submitting work to the home cluster's coordinator (cluster/, from Duet).
//
//   /run_requests/{id}  { kind: 'job', job: JobSpec, requested_by_uid, requested_at,
//                         target_pod_id: 'any', status: 'pending' }
//     → the coordinator's bridge marks it 'claimed' (claimed_job_ids) or
//       'rejected' (rejection_reason, the placement explanation)
//   /watches/{job_id}   { logs_until, metrics_until } from the app → the coordinator
//       mirrors the job's log tail (~200 KB, /run_logs) and its tracked metrics
//       (/run_metrics) often while they are watched
//   /output_requests/{id} { job_id, status: 'pending' } → packed outputs in
//       /output_chunks/{id}-{i}, status 'ready' (or 'failed' with a reason)
//   /projects/{sha256} + /project_chunks/{sha256}-{i}
//     → a project snapshot, in Firestore because this project has no
//       Storage bucket. Chunks first, the meta doc last, so a meta doc
//       always means "complete".
//
// Only the cluster owner may write these (firebase/firestore.rules), since
// a job is a shell command on your own machines.

import {
  Bytes, Timestamp, addDoc, collection, deleteDoc, doc, getDoc, onSnapshot, serverTimestamp, setDoc, writeBatch,
} from 'firebase/firestore';
import { db } from '../firebase';
import type { Pod } from './fleet';
import type { Run } from './runs';
import { emptyReservation, reserve, type JobAccelerator, type PlacementNode, type Reservation } from './placement';
import type { Snapshot } from './snapshot';
import { apiFetch, coordinatorUrl, getDirectToken, isDirectMode } from './mode';
import { refreshDirectSnapshot } from './directStream';

export interface SweepParam { name: string; values: string[] }

/** Mirrors JobSpec in cluster/nexus_cluster/models.py. */
export interface JobSpec {
  name: string;
  command: string;
  project: string | null;
  project_name: string;
  accelerator: JobAccelerator;
  gpu_memory_gb: number;
  memory_gb: number;
  cpus: number;
  time_limit_hours: number | null;
  sweep: { parameters: SweepParam[]; max_concurrent: number } | null;
  /** Run only on this node; null lets the coordinator's placement choose. */
  node: string | null;
  /** Notify when it finishes, too (a failure always notifies). */
  notify: boolean;
}

const ACCEL: Record<string, PlacementNode['accelerator']> = { cuda: 'cuda', mps: 'appleGPU' };

/** The coordinator's nodes as placement sees them. */
export const placementNodes = (pods: Pod[]): PlacementNode[] =>
  pods.map((p) => ({
    id: p.id,
    name: p.display_name,
    accelerator: ACCEL[p.accelerator.kind] ?? 'none',
    hardware: p.cluster.hardware,
    gpu_memory_gb: p.cluster.gpu_memory_gb,
    cpu_threads: p.cluster.cpu_threads,
    ram_gb: p.cluster.ram_gb,
    cpu_first: p.cluster.cpu_first,
    portable: p.cluster.portable,
    online: p.status !== 'offline',
  }));

/** What running coordinator jobs hold, like Scheduler.reservations(). Times in epoch seconds. */
export const placementReservations = (runs: Run[]): Record<string, Reservation> => {
  const out: Record<string, Reservation> = {};
  for (const r of runs) {
    if (!r.cluster || r.status !== 'running' || !r.pod_id) continue;
    const limit = r.cluster.time_limit_hours;
    const ends = limit && r.started_at_ms ? r.started_at_ms / 1000 + limit * 3600 : null;
    reserve(out, r.pod_id, r.spec.name, r.cluster.accelerator === 'cpu' ? 0 : r.cluster.gpu_memory_gb, r.cluster.cpus, ends, r.cluster.memory_gb);
  }
  return out;
};
export { emptyReservation };

/** How many jobs a sweep expands to (the coordinator runs the cartesian product). */
export const trialCount = (params: SweepParam[]) => params.filter((p) => p.values.length).reduce((n, p) => n * p.values.length, 1);

const CHUNK = 900 * 1024;   // under Firestore's 1 MiB document limit with room for the field name

/** Upload a snapshot unless the coordinator already has (or is being sent) the same one. */
export async function uploadSnapshot(snap: Snapshot, uid: string, onProgress?: (frac: number) => void): Promise<void> {
  if (isDirectMode()) {
    const token = getDirectToken();
    const headers: Record<string, string> = token ? { Authorization: `Bearer ${token}` } : {};
    const head = await fetch(coordinatorUrl(`/v1/projects/${snap.sha256}`), { credentials: 'include', headers });
    if (head.ok) { onProgress?.(1); return; }
    await apiFetch(`/v1/projects/${snap.sha256}`, {
      method: 'PUT',
      headers: { 'Content-Type': 'application/gzip' },
      body: snap.body as unknown as BodyInit,
    });
    onProgress?.(1);
    return;
  }
  const meta = doc(db, 'projects', snap.sha256);
  if ((await getDoc(meta)).exists()) { onProgress?.(1); return; }
  const n = Math.max(1, Math.ceil(snap.body.length / CHUNK));
  for (let i = 0; i < n; i += 4) {   // a few chunks per batch keeps each commit well under 10 MB
    const batch = writeBatch(db);
    for (let k = i; k < Math.min(n, i + 4); k++) {
      batch.set(doc(db, 'project_chunks', `${snap.sha256}-${k}`), {
        sha256: snap.sha256, index: k, data: Bytes.fromUint8Array(snap.body.subarray(k * CHUNK, (k + 1) * CHUNK)),
      });
    }
    await batch.commit();
    onProgress?.(Math.min(n, i + 4) / n);
  }
  await setDoc(meta, { chunks: n, size: snap.body.length, files: snap.files, name: snap.name,
                       uploaded_by_uid: uid, uploaded_at: serverTimestamp(), stored: false });
}

export type RequestOutcome =
  | { status: 'pending' }
  | { status: 'claimed'; jobIds: string[] }
  | { status: 'rejected'; reason: string };

const directOutcomes = new Map<string, RequestOutcome>();
let directReqSeq = 0;

export async function submitJob(spec: JobSpec, uid: string): Promise<string> {
  if (isDirectMode()) {
    const id = `direct-${++directReqSeq}`;
    try {
      const res = await apiFetch('/v1/jobs', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(spec),
      });
      const jobs = (await res.json()) as { id: string }[];
      directOutcomes.set(id, { status: 'claimed', jobIds: jobs.map((j) => j.id) });
      void refreshDirectSnapshot().catch(() => {});
    } catch (e) {
      directOutcomes.set(id, { status: 'rejected', reason: e instanceof Error ? e.message : String(e) });
    }
    return id;
  }
  const ref = await addDoc(collection(db, 'run_requests'), {
    kind: 'job', job: spec, target_pod_id: 'any',
    requested_by_uid: uid, requested_at: serverTimestamp(), status: 'pending',
  });
  return ref.id;
}

/** Follow one request until the coordinator answers. Returns the unsubscribe. */
export function watchRequest(id: string, cb: (o: RequestOutcome) => void): () => void {
  if (isDirectMode() || id.startsWith('direct-')) {
    let cancelled = false;
    queueMicrotask(() => {
      if (cancelled) return;
      const outcome = directOutcomes.get(id);
      directOutcomes.delete(id);
      if (outcome) cb(outcome);
    });
    return () => { cancelled = true; directOutcomes.delete(id); };
  }
  return onSnapshot(doc(db, 'run_requests', id), (snap) => {
    const d = snap.data();
    if (!d) return;
    if (d.status === 'claimed') cb({ status: 'claimed', jobIds: d.claimed_job_ids ?? [] });
    else if (d.status === 'rejected') cb({ status: 'rejected', reason: d.rejection_reason ?? 'Rejected by the coordinator.' });
    else cb({ status: 'pending' });
  });
}

// ── log tails ────────────────────────────────────────────────────────────
export interface LogTail { text: string; truncated: boolean; done: boolean; status: string | null; updatedMs: number }

const WATCH_MS = 90_000, RENEW_MS = 45_000;

/** Whether a coordinator link answers from here: on your network, or only over Tailscale when away. */
async function reachable(link: string): Promise<boolean> {
  try {
    await fetch(new URL('/healthz', link).href, { mode: 'no-cors', signal: AbortSignal.timeout(1500) });
    return true;
  } catch { return false; }
}

/** Tell the coordinator a run is open here (`/watches/{job}`): it publishes that run's log or metrics
 *  while the time is in the future. Renewed every RENEW_MS; returns the stop. */
export function watchRun(jobId: string, field: 'logs_until' | 'metrics_until' | 'fleet_until'): () => void {
  if (isDirectMode()) return () => {};
  const ref = doc(db, 'watches', jobId);
  const renew = () => { setDoc(ref, { [field]: Timestamp.fromMillis(Date.now() + WATCH_MS) }, { merge: true }).catch(() => {}); };
  renew();
  const timer = setInterval(renew, RENEW_MS);
  return () => clearInterval(timer);
}

/** Follow a coordinator job's log. While this is subscribed the coordinator mirrors the log's tail;
 *  `cb(null)` means nothing has been published yet. Returns the unsubscribe. */
export function watchLog(jobId: string, cb: (t: LogTail | null) => void): () => void {
  if (isDirectMode()) {
    const es = new EventSource(coordinatorUrl(`/v1/jobs/${encodeURIComponent(jobId)}/logs`), { withCredentials: true });
    let text = '';
    let truncated = false;
    let done = false;
    let flushTimer: ReturnType<typeof setTimeout> | null = null;
    const MAX_BYTES = 200_000;
    const emit = () => {
      flushTimer = null;
      cb({ text, truncated, done, status: null, updatedMs: Date.now() });
    };
    const schedule = () => {
      if (flushTimer === null) flushTimer = setTimeout(emit, 100);
    };
    es.onmessage = (ev) => {
      try {
        const line = JSON.parse(ev.data) as string;
        text = text ? `${text}\n${line}` : line;
        if (text.length > MAX_BYTES) {
          text = text.slice(text.length - MAX_BYTES);
          truncated = true;
        }
        schedule();
      } catch { /* ignore */ }
    };
    es.addEventListener('end', () => {
      done = true;
      if (flushTimer !== null) { clearTimeout(flushTimer); flushTimer = null; }
      emit();
      es.close();
    });
    es.onerror = () => {
      if (!text && !done) cb(null);
      if (done) es.close();
    };
    return () => {
      if (flushTimer !== null) clearTimeout(flushTimer);
      es.close();
    };
  }
  const ref = doc(db, 'run_logs', jobId);
  let stopWatching: (() => void) | null = watchRun(jobId, 'logs_until');
  const unsub = onSnapshot(ref, (snap) => {
    const d = snap.data();
    if (!d || typeof d.text !== 'string') { cb(null); return; }
    if (d.done && stopWatching) { stopWatching(); stopWatching = null; }   // nothing more will come; stop asking
    cb({ text: d.text, truncated: !!d.truncated, done: !!d.done, status: d.status ?? null,
         updatedMs: d.updated_at instanceof Timestamp ? d.updated_at.toMillis() : Date.now() });
  }, () => cb(null));
  return () => { stopWatching?.(); unsub(); };
}

// ── outputs ──────────────────────────────────────────────────────────────
export type OutputsState =
  | { k: 'asking' } | { k: 'packing' } | { k: 'downloading'; frac: number }
  | { k: 'saved'; files: number; bytes: number } | { k: 'linked' } | { k: 'failed'; reason: string };

/** The Mac app's pages are served over plain HTTP on this machine, so they can reach the LAN; the HTTPS site can't. */
const canReachLan = () => typeof location !== 'undefined' && location.protocol === 'http:';

/** Ask the coordinator for a job's outputs, assemble the .tar.gz and hand it to the browser to save. */
export function downloadOutputs(jobId: string, uid: string, onState: (s: OutputsState) => void): Promise<void> {
  return downloadFromCluster({ job_id: jobId }, `${jobId}-outputs.tar.gz`, uid, onState);
}

/** The same for a logged artifact version. In the Mac app (on your network) it opens the coordinator's
 *  direct link, any size; on the website it comes through Firestore, up to 30 MB packed. */
export function downloadArtifact(name: string, version: number, uid: string, onState: (s: OutputsState) => void): Promise<void> {
  return downloadFromCluster({ artifact: { name, version } }, `${name}-v${version}.tar.gz`, uid, onState);
}

const mediaCache = new Map<string, Promise<string>>();

/** One logged image as an object URL, fetched once per session through /output_requests (owner only). */
export function fetchMedia(jobId: string, key: string, step: number, index: number, uid: string): Promise<string> {
  const id = `${jobId}|${key}|${step}|${index}`;
  let p = mediaCache.get(id);
  if (!p) {
    p = (async () => {
      if (isDirectMode()) {
        const q = new URLSearchParams({ key, step: String(step), index: String(index) });
        const res = await apiFetch(`/v1/jobs/${encodeURIComponent(jobId)}/media?${q.toString()}`);
        return URL.createObjectURL(await res.blob());
      }
      const ref = await addDoc(collection(db, 'output_requests'), { media: { job_id: jobId, key, step, index }, requested_by_uid: uid,
                                                                   requested_at: serverTimestamp(), status: 'pending' });
      try {
        const ready = await new Promise<{ chunks: number; content_type?: string }>((resolve, reject) => {
          const timeout = setTimeout(() => { unsub(); reject(new Error('No answer from the coordinator')); }, 60_000);
          const unsub = onSnapshot(ref, (snap) => {
            const d = snap.data();
            if (d?.status === 'ready') { clearTimeout(timeout); unsub(); resolve(d as never); }
            if (d?.status === 'failed') { clearTimeout(timeout); unsub(); reject(new Error(d.reason ?? 'Could not fetch the image')); }
          }, (e) => { clearTimeout(timeout); reject(e); });
        });
        const parts: Uint8Array<ArrayBuffer>[] = [];
        for (let i = 0; i < ready.chunks; i++) {
          const c = await getDoc(doc(db, 'output_chunks', `${ref.id}-${i}`));
          const data = c.data()?.data;
          if (!(data instanceof Bytes)) throw new Error('Part of the image is missing');
          parts.push(new Uint8Array(data.toUint8Array()));
        }
        await Promise.all(Array.from({ length: ready.chunks }, (_, i) => deleteDoc(doc(db, 'output_chunks', `${ref.id}-${i}`)).catch(() => {})));
        return URL.createObjectURL(new Blob(parts, { type: ready.content_type ?? 'image/png' }));
      } finally {
        deleteDoc(ref).catch(() => {});
      }
    })();
    p.catch(() => mediaCache.delete(id));            // a failure can be retried
    mediaCache.set(id, p);
  }
  return p;
}

async function downloadFromCluster(target: { job_id: string } | { artifact: { name: string; version: number } },
                                   filename: string, uid: string, onState: (s: OutputsState) => void): Promise<void> {
  if (isDirectMode()) {
    onState({ k: 'asking' });
    try {
      const path = 'job_id' in target
        ? `/v1/jobs/${encodeURIComponent(target.job_id)}/outputs`
        : `/v1/artifacts/${encodeURIComponent(target.artifact.name)}/v${target.artifact.version}/download`;
      const res = await apiFetch(path);
      onState({ k: 'downloading', frac: 0.5 });
      const blob = await res.blob();
      onState({ k: 'downloading', frac: 1 });
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url; a.download = filename;
      document.body.appendChild(a); a.click(); a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 60_000);
      onState({ k: 'saved', files: 1, bytes: blob.size });
    } catch (e) {
      onState({ k: 'failed', reason: e instanceof Error ? e.message : String(e) });
    }
    return;
  }
  onState({ k: 'asking' });
  const ref = await addDoc(collection(db, 'output_requests'), { ...target, requested_by_uid: uid, requested_at: serverTimestamp(), status: 'pending' });
  const direct = 'artifact' in target && canReachLan();
  try {
    const ready = await new Promise<{ chunks: number; size: number; file_count: number } | { link: string }>((resolve, reject) => {
      const timeout = setTimeout(() => { unsub(); reject(new Error('The coordinator didn’t answer in two minutes. Is atlas up?')); }, 120_000);
      const unsub = onSnapshot(ref, (snap) => {
        const d = snap.data();
        if (!d) return;
        if (direct && typeof d.lan_url === 'string') {
          clearTimeout(timeout); unsub();
          const ts = typeof d.tailscale_url === 'string' ? d.tailscale_url : null;
          reachable(d.lan_url).then((home) => resolve({ link: home || !ts ? d.lan_url : ts }));
          return;
        }
        if (d.status === 'packing') onState({ k: 'packing' });
        if (d.status === 'ready') { clearTimeout(timeout); unsub(); resolve(d as never); }
        if (d.status === 'failed' || d.status === 'link') { clearTimeout(timeout); unsub(); reject(new Error(d.reason ?? 'The coordinator could not pack it.')); }
      }, (e) => { clearTimeout(timeout); reject(e); });
    });
    if ('link' in ready) {               // straight from the coordinator on your network
      const a = document.createElement('a');
      a.href = ready.link; a.download = filename;
      document.body.appendChild(a); a.click(); a.remove();
      onState({ k: 'linked' });
      return;
    }
    const parts: Uint8Array<ArrayBuffer>[] = [];
    for (let i = 0; i < ready.chunks; i++) {
      const c = await getDoc(doc(db, 'output_chunks', `${ref.id}-${i}`));
      const data = c.data()?.data;
      if (!(data instanceof Bytes)) throw new Error(`Part ${i + 1} of ${ready.chunks} is missing. Try again.`);
      parts.push(new Uint8Array(data.toUint8Array()));
      onState({ k: 'downloading', frac: (i + 1) / ready.chunks });
    }
    const url = URL.createObjectURL(new Blob(parts, { type: 'application/gzip' }));
    const a = document.createElement('a');
    a.href = url; a.download = filename;
    document.body.appendChild(a); a.click(); a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 60_000);
    onState({ k: 'saved', files: ready.file_count, bytes: ready.size });
    await Promise.all(Array.from({ length: ready.chunks }, (_, i) => deleteDoc(doc(db, 'output_chunks', `${ref.id}-${i}`)).catch(() => {})));
  } catch (e) {
    onState({ k: 'failed', reason: e instanceof Error ? e.message : String(e) });
  } finally {
    deleteDoc(ref).catch(() => {});
  }
}
