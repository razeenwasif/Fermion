// Tracked metrics of a coordinator job (docs/PHASE5.md, 5a). Jobs log with fermion_track
// (cluster/client); the coordinator keeps every point on atlas and publishes a downsampled
// copy to /run_metrics/{job}: often while some screen has the run open (watchRun), every
// few minutes otherwise, and once when the job ends.

import { useEffect, useMemo, useState } from 'react';
import { Timestamp, addDoc, collection, deleteDoc, doc, onSnapshot, serverTimestamp } from 'firebase/firestore';
import { db } from '../firebase';
import { useAuth } from './auth';
import { watchRun } from './jobs';
import type { Run } from './runs';
import { apiFetch, coordinatorUrl, getDirectToken, isDirectMode } from './mode';

/** One series. `min`/`max` are present when the coordinator downsampled it: each point is then a
 *  bucket's mean, with its range, at the bucket's last step. System series (system/*) are in seconds. */
export interface Series { step: number[]; value: number[]; min?: number[]; max?: number[] }

/** One logged image (fermion_track.Image); its bytes come on request (fetchMedia in lib/jobs.ts). */
export interface MediaItem { step: number; index: number; caption: string | null; width: number; height: number; size: number }

export interface RunMetricsDoc {
  series: Record<string, Series>;
  media: Record<string, MediaItem[]>;
  summary: Record<string, unknown>;
  done: boolean;
  points: number;
  updatedMs: number;
}

export const isSystem = (name: string) => name.startsWith('system/');

const toSeries = (input: unknown): Series | null => {
  const raw = input as { step?: unknown; value?: unknown; min?: unknown; max?: unknown } | null;
  if (!raw || !Array.isArray(raw.step) || !Array.isArray(raw.value)) return null;
  const nums = (a: unknown[]) => a.map((v) => (typeof v === 'number' ? v : NaN));
  return {
    step: nums(raw.step), value: nums(raw.value),
    ...(Array.isArray(raw.min) ? { min: nums(raw.min) } : {}),
    ...(Array.isArray(raw.max) ? { max: nums(raw.max) } : {}),
  };
};

/** Sample metrics for the design preview (design/preview), which has no Firestore. */
export const sampleMetrics = new Map<string, RunMetricsDoc>();

function toMetricsDoc(d: Record<string, unknown>): RunMetricsDoc {
  const series: Record<string, Series> = {};
  for (const [k, v] of Object.entries((d.series ?? {}) as Record<string, unknown>)) {
    const s = toSeries(v);
    if (s) series[k] = s;
  }
  const meta = (d.meta ?? {}) as Record<string, unknown>;
  const rawUpdated = d.updated_at;
  const updatedMs = typeof rawUpdated === 'number'
    ? rawUpdated
    : rawUpdated instanceof Timestamp
      ? rawUpdated.toMillis()
      : Date.now();
  const points = typeof d.points === 'number'
    ? d.points
    : Object.values(series).reduce((n, s) => n + s.step.length, 0);
  return {
    series,
    media: (d.media ?? {}) as Record<string, MediaItem[]>,
    summary: (d.summary ?? {}) as Record<string, unknown>,
    done: Boolean(d.done ?? meta.finished),
    points,
    updatedMs,
  };
}

async function fetchDirectTrack(runId: string): Promise<RunMetricsDoc | null> {
  const token = getDirectToken();
  const headers: Record<string, string> = token ? { Authorization: `Bearer ${token}` } : {};
  const res = await fetch(coordinatorUrl(`/v1/jobs/${encodeURIComponent(runId)}/track`), { credentials: 'include', headers });
  if (res.status === 404 || !res.ok) return null;
  const d = (await res.json()) as Record<string, unknown>;
  return toMetricsDoc(d);
}

/** Live /run_metrics/{runId}; with `live`, asks the coordinator to publish it every few seconds while mounted. */
export function useRunMetrics(runId: string | null, live = false): { metrics: RunMetricsDoc | null; loading: boolean } {
  const { user } = useAuth();
  const direct = isDirectMode();
  const [state, setState] = useState<{ id: string | null; metrics: RunMetricsDoc | null; loading: boolean }>(
    { id: null, metrics: null, loading: true });

  useEffect(() => {
    if (!runId || !user) return;
    if (direct) {
      let alive = true;
      let timer: ReturnType<typeof setTimeout> | null = null;
      const pull = async () => {
        try {
          const m = await fetchDirectTrack(runId);
          if (!alive) return;
          setState({ id: runId, metrics: m, loading: false });
          if (live && (!m || !m.done)) {
            timer = setTimeout(() => { void pull(); }, 3000);
          }
        } catch {
          if (alive) setState({ id: runId, metrics: null, loading: false });
        }
      };
      void pull();
      return () => { alive = false; if (timer) clearTimeout(timer); };
    }
    const stop = live ? watchRun(runId, 'metrics_until') : null;
    const unsub = onSnapshot(doc(db, 'run_metrics', runId), (snap) => {
      const d = snap.data();
      if (!d) { setState({ id: runId, metrics: null, loading: false }); return; }
      setState({ id: runId, loading: false, metrics: toMetricsDoc(d) });
    }, () => setState({ id: runId, metrics: null, loading: false }));
    return () => { stop?.(); unsub(); };
  }, [direct, runId, live, user]);

  const sample = runId ? sampleMetrics.get(runId) : undefined;
  if (sample) return { metrics: sample, loading: false };
  // A different run than the one loaded: still loading.
  if (state.id !== runId) return { metrics: null, loading: !!runId };
  return { metrics: state.metrics, loading: state.loading };
}

/** /run_metrics for several runs at once (Compare), keyed by run id. Not watched: Compare reads
 *  what is published, which for running jobs is refreshed every few minutes. */
export function useManyRunMetrics(runIds: string[]): Record<string, RunMetricsDoc | null> {
  const { user } = useAuth();
  const direct = isDirectMode();
  const [state, setState] = useState<Record<string, RunMetricsDoc | null>>({});
  const key = [...runIds].sort().join(',');
  useEffect(() => {
    if (!user || !key) return;
    const ids = key.split(',');
    if (direct) {
      let alive = true;
      Promise.all(ids.map(async (id) => [id, await fetchDirectTrack(id).catch(() => null)] as const))
        .then((entries) => {
          if (!alive) return;
          setState((prev) => ({ ...prev, ...Object.fromEntries(entries) }));
        });
      return () => { alive = false; };
    }
    const unsubs = ids.map((id) => onSnapshot(doc(db, 'run_metrics', id), (snap) => {
      const d = snap.data();
      setState((prev) => ({ ...prev, [id]: d ? toMetricsDoc(d) : null }));
    }, () => setState((prev) => ({ ...prev, [id]: null }))));
    return () => unsubs.forEach((u) => u());
  }, [direct, key, user]);
  const out: Record<string, RunMetricsDoc | null> = {};
  for (const id of runIds) out[id] = sampleMetrics.get(id) ?? state[id] ?? null;
  return out;
}

// ── formatting and smoothing, shared by every chart ──────────────────────
/** Debiased EMA. `weight` 0 = raw, 0.99 = very smooth. NaN points pass through untouched. */
export function smooth(values: number[], weight: number): number[] {
  if (weight <= 0) return values;
  let last = 0, n = 0;
  return values.map((v) => {
    if (!Number.isFinite(v)) return v;
    last = last * weight + (1 - weight) * v;
    n += 1;
    return last / (1 - weight ** n);
  });
}

export const fmtValue = (v: number) => {
  if (!Number.isFinite(v)) return String(v);
  const a = Math.abs(v);
  if (Number.isInteger(v) && a < 1e6) return String(v);
  const text = a !== 0 && (a < 1e-3 || a >= 1e5) ? v.toExponential(2) : a >= 100 ? v.toFixed(1) : v.toPrecision(4);
  return text.replace(/(\.\d*?)0+(e|$)/, '$1$2').replace(/\.(e|$)/, '$1');   // 0.001000 → 0.001, 3.00e-4 → 3e-4
};

export const fmtStep = (v: number, seconds: boolean) => {
  if (!seconds) return v >= 10_000 ? `${(v / 1000).toFixed(v >= 100_000 ? 0 : 1)}k` : String(v);
  const s = Math.round(v);
  return s < 60 ? `${s}s` : s < 3600 ? `${Math.floor(s / 60)}m` : `${(s / 3600).toFixed(1)}h`;
};

/** The chart group of a metric: its prefix ("train/loss" → train), System, or Charts. */
export const groupOf = (name: string) => (isSystem(name) ? 'System' : name.includes('/') ? name.slice(0, name.lastIndexOf('/')) : 'Charts');

/** A run's series: /run_metrics once the coordinator has published it, else its single DUET_METRIC series. */
export function useRunSeries(run: Run, live: boolean) {
  const { metrics, loading } = useRunMetrics(run.id, live);
  const metric = run.cluster.metric;
  const series = useMemo<Record<string, Series>>(() => {
    if (metrics && Object.keys(metrics.series).length) return metrics.series;
    return metric && metric.values.length ? { [metric.name]: { step: metric.values.map((_, i) => i), value: metric.values } } : {};
  }, [metrics, metric]);
  return { series, metrics, loading };
}

// ── zooming in: the real points behind the published copy ────────────────
export type StepRange = [number, number];
/** A metric's points between two steps. `exact`: every point; otherwise thinned again, finer than the published copy. */
export interface RangePoints { series: Series; exact: boolean; total: number }

const rangeCache = new Map<string, Promise<RangePoints>>();

/** One metric between two steps, from the coordinator's full record on atlas (/output_requests, owner only). */
export function fetchPoints(jobId: string, metric: string, [lo, hi]: StepRange, uid: string): Promise<RangePoints> {
  const id = `${jobId}|${metric}|${lo}|${hi}`;
  let p = rangeCache.get(id);
  if (!p) {
    p = (async () => {
      if (isDirectMode()) {
        const q = new URLSearchParams({ metric, lo: String(lo), hi: String(hi) });
        const res = await apiFetch(`/v1/jobs/${encodeURIComponent(jobId)}/points?${q.toString()}`);
        const d = (await res.json()) as Record<string, unknown>;
        return { series: toSeries(d) ?? { step: [], value: [] }, exact: Boolean(d.exact), total: Number(d.total) || 0 };
      }
      const ref = await addDoc(collection(db, 'output_requests'), { points: { job_id: jobId, metric, lo, hi }, requested_by_uid: uid,
                                                                   requested_at: serverTimestamp(), status: 'pending' });
      try {
        return await new Promise<RangePoints>((resolve, reject) => {
          const timeout = setTimeout(() => { unsub(); reject(new Error('No answer from the coordinator')); }, 30_000);
          const unsub = onSnapshot(ref, (snap) => {
            const d = snap.data();
            if (d?.status === 'ready') {
              clearTimeout(timeout); unsub();
              resolve({ series: toSeries(d) ?? { step: [], value: [] }, exact: !!d.exact, total: Number(d.total) || 0 });
            }
            if (d?.status === 'failed') { clearTimeout(timeout); unsub(); reject(new Error(d.reason ?? 'Could not fetch the points')); }
          }, (e) => { clearTimeout(timeout); reject(e); });
        });
      } finally {
        deleteDoc(ref).catch(() => {});
      }
    })();
    p.catch(() => rangeCache.delete(id));            // a failure can be retried
    if (rangeCache.size > 100) rangeCache.delete(rangeCache.keys().next().value as string);
    rangeCache.set(id, p);
  }
  return p;
}

/** A line a chart can zoom into. With runId and metric, a thinned series is swapped for the real points in range;
 *  `factor` is what the series was already scaled by for display (percentages). */
export interface ZoomSource { key: string; series: Series; runId?: string; metric?: string; factor?: number }
export type ZoomStatus = { kind: 'loading' } | { kind: 'every'; points: number } | { kind: 'thinned'; points: number; total: number } | { kind: 'copy' };

/** A chart's zoom: the range dragged out, the lines to draw for it, and what they show. A series that was never
 *  thinned already has every point, and an exact answer covers any range inside it: neither asks again. */
export function useZoom<L extends ZoomSource>(lines: L[]) {
  const { user } = useAuth();
  const uid = user?.uid;
  const [range, setRange] = useState<StepRange | null>(null);
  const [got, setGot] = useState<Record<string, RangePoints | 'failed'>>({});

  const idOf = (l: L, r: StepRange) => `${l.runId}|${l.metric}|${r[0]}|${r[1]}`;
  const answerFor = (l: L): RangePoints | 'failed' | null => {
    if (!range || !l.runId || !l.metric) return null;
    const own = got[idOf(l, range)];
    if (own) return own;
    const prefix = `${l.runId}|${l.metric}|`;
    for (const [k, a] of Object.entries(got)) {
      if (a === 'failed' || !a.exact || !k.startsWith(prefix)) continue;
      const [lo, hi] = k.slice(prefix.length).split('|').map(Number);
      if (lo <= range[0] && hi >= range[1]) return a;
    }
    return null;
  };
  const wanted = range ? lines.filter((l) => l.runId && l.metric && l.series.min && !answerFor(l)) : [];
  const wantedKey = wanted.map((l) => (range ? idOf(l, range) : '')).join(',');

  useEffect(() => {
    if (!range || !uid || !wantedKey) return;
    for (const l of wanted) {
      const id = idOf(l, range);
      fetchPoints(l.runId as string, l.metric as string, range, uid).then(
        (a) => setGot((prev) => ({ ...prev, [id]: a })),
        () => setGot((prev) => ({ ...prev, [id]: 'failed' })));
    }
  }, [wantedKey, uid]); // eslint-disable-line react-hooks/exhaustive-deps

  const inRange = (s: Series) => (range ? s.step.filter((x) => x >= range[0] && x <= range[1]).length : s.step.length);
  const shown = lines.map((l) => {
    const a = answerFor(l);
    if (!a || a === 'failed') return l;
    const f = l.factor ?? 1, s = a.series;
    return { ...l, series: f === 1 ? s : { step: s.step, value: s.value.map((v) => v * f), min: s.min?.map((v) => v * f), max: s.max?.map((v) => v * f) } };
  });

  let status: ZoomStatus | null = null;
  if (range) {
    const answers = lines.map(answerFor);
    const thinned = lines.filter((l) => l.series.min);
    if (uid && wanted.length) status = { kind: 'loading' };
    else if (thinned.length && (!uid || answers.includes('failed'))) status = { kind: 'copy' };
    else if (answers.some((a) => a && a !== 'failed' && !a.exact)) {
      status = { kind: 'thinned', points: shown.reduce((n, l) => n + inRange(l.series), 0),
                 total: answers.reduce((n, a, i) => n + (a && a !== 'failed' ? a.total : inRange(lines[i].series)), 0) };
    } else status = { kind: 'every', points: shown.reduce((n, l) => n + inRange(l.series), 0) };
  }
  return { range, setRange, shown, status };
}
