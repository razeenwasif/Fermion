import { useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { Activity, FlaskConical, GitCompareArrows, Loader2, Play, Plus } from 'lucide-react';
import type { Pod } from '../../lib/fleet';
import { isWaiting, runProgress } from '../../lib/runs';
import type { Run } from '../../lib/runs';
import { formatDuration } from '../../lib/format';
import { RunCard } from './RunCard';
import { RunDrawer } from './RunDrawer';
import { RUN_STATUS, isInFlight, isLive, isStale } from './runStatus';
import { podAccent } from '../../lib/nodeAccent';
import { MissionViewSwitch } from './MissionViewSwitch';
import { EmptyState } from '../shell/EmptyState';
import type { MissionView } from './MissionViewSwitch';

// Mission — time as the primary axis. One lane per pod, one bar per run in
// its node's colour while it is live, a forecast to its ETA, sweep tags and retry links drawn in
// place. Selecting a bar opens the run drawer underneath. Narrow screens
// fall back to the stacked RunCard list.

const HOUR = 3_600_000;
const LANE_H = 64;
const AXIS_H = 40;

type Zoom = '6h' | '24h' | '7d' | 'fit';
const ZOOM_SPAN: Record<Exclude<Zoom, 'fit'>, number> = { '6h': 6 * HOUR, '24h': 24 * HOUR, '7d': 7 * 24 * HOUR };
const DAY = 24 * HOUR;
// Queued coordinator jobs have no node yet; they wait in their own lane.
const QUEUE_LANE = 'queue';
const TICK_STEPS = [15, 30, 60, 120, 180, 360, 720, 1440, 2880, 7 * 1440, 14 * 1440, 30 * 1440, 60 * 1440].map((m) => m * 60_000);
// 'fit' frames recent activity only; older runs are a zoom-out away.
const FIT_LOOKBACK = 7 * DAY;

const relLabel = (ms: number) => {
  if (Math.abs(ms) < 60_000) return 'now';
  const sign = ms < 0 ? '−' : '+';
  const a = Math.abs(ms);
  if (a < HOUR) return `${sign}${Math.round(a / 60_000)}m`;
  if (a < 48 * HOUR) return `${sign}${+(a / HOUR).toFixed(1)}h`;
  return `${sign}${Math.round(a / (24 * HOUR))}d`;
};

interface MissionTimelineProps {
  runs: Run[];
  pods: Pod[];
  loading: boolean;
  error: string | null;
  canAct: (run: Run) => boolean;
  onStartRun: () => void;
  onCreateSweep: () => void;
  onCompare: () => void;
  onRegister: (run: Run) => void;
  selectedId: string | null;
  onSelect: (id: string) => void;
  view: MissionView;
  onViewChange: (v: MissionView) => void;
}

export const MissionTimeline = (props: MissionTimelineProps) => {
  const { runs, pods, loading, error, canAct, onStartRun, onCreateSweep, onCompare, onRegister, selectedId, onSelect, view, onViewChange } = props;
  const [zoom, setZoom] = useState<Zoom>('fit');
  const [now, setNow] = useState(() => Date.now());
  const trackRef = useRef<HTMLDivElement>(null);
  const [trackW, setTrackW] = useState(0);

  useEffect(() => {
    const t = setInterval(() => setNow(Date.now()), 30_000);
    return () => clearInterval(t);
  }, []);

  useLayoutEffect(() => {
    const el = trackRef.current;
    if (!el) return;
    const ro = new ResizeObserver(() => setTrackW(el.clientWidth));
    ro.observe(el);
    setTrackW(el.clientWidth);
    return () => ro.disconnect();
  }, []);

  // Keep a sensible selection: the user's pick if it still exists, else
  // the newest in-flight run, else the newest run.
  const selected = useMemo(
    () => runs.find((r) => r.id === selectedId) ?? runs.find((r) => isLive(r, pods)) ?? runs[0] ?? null,
    [runs, pods, selectedId],
  );

  // Lanes: known pods first (in fleet order), then any pod a run names
  // that has since disappeared from /pods.
  // Lanes: the coordinator's queue first (when anything is waiting), then
  // known pods in fleet order, then any pod a run names that has since
  // disappeared from /pods.
  const lanes = useMemo(() => {
    const ids = runs.some((r) => isWaiting(r)) ? [QUEUE_LANE] : [];
    for (const p of pods) ids.push(p.id);
    for (const r of runs) if (!ids.includes(r.pod_id)) ids.push(r.pod_id);
    return ids.map((id) => ({ id, pod: pods.find((p) => p.id === id) ?? null }));
  }, [pods, runs]);

  const progress = useMemo(() => new Map(runs.map((r) => [r.id, runProgress(r)])), [runs, now]); // eslint-disable-line react-hooks/exhaustive-deps

  // Visible window.
  const [t0, t1] = useMemo(() => {
    if (zoom !== 'fit') {
      const span = ZOOM_SPAN[zoom];
      return [now - span * 0.78, now + span * 0.22];
    }
    // Frame live runs and anything that ran in the last week. Runs on an
    // offline node are left out, or one from days ago would squash
    // everything current into a sliver.
    const framed = runs.filter((r) => isLive(r, pods) || (!isInFlight(r) && now - (r.finished_at_ms ?? r.started_at_ms) < FIT_LOOKBACK));
    const earliest = framed.length ? Math.max(Math.min(...framed.map((r) => r.started_at_ms)), now - FIT_LOOKBACK) : now - 6 * HOUR;
    const past = Math.max(now - earliest, HOUR);
    const longestEta = Math.max(0, ...runs.filter((r) => isLive(r, pods)).map((r) => progress.get(r.id)?.etaMs ?? 0));
    const future = Math.min(Math.max(past * 0.2, longestEta * 1.08, 20 * 60_000), past * 0.45);
    return [now - past * 1.04, now + future];
  }, [zoom, runs, pods, now, progress]);

  const W = Math.max(trackW, 1);
  const X = (t: number) => ((t - t0) / (t1 - t0)) * W;
  const tickStep = TICK_STEPS.find((s) => (t1 - t0) / s <= 9) ?? TICK_STEPS[TICK_STEPS.length - 1];
  const ticks: number[] = [];
  for (let t = now + Math.ceil((t0 - now) / tickStep) * tickStep; t <= t1; t += tickStep) ticks.push(t);

  /** Trials of one sweep often sit side by side: only the first in view carries the sweep's name. */
  const sweepLabelRun = (lane: string, sweep: string) => runs
    .filter((r) => r.pod_id === lane && r.sweep_id === sweep && (r.finished_at_ms ?? now) >= t0 && r.started_at_ms <= t1)
    .reduce<(typeof runs)[number] | null>((a, r) => (!a || r.started_at_ms < a.started_at_ms ? r : a), null)?.id;

  // 24h roll-up for the band.
  const day = runs.filter((r) => r.finished_at_ms && now - r.finished_at_ms < 24 * HOUR);
  const active = runs.filter((r) => isLive(r, pods));
  const staleCount = runs.filter((r) => isInFlight(r) && !isLive(r, pods)).length;
  const queuedCount = runs.filter((r) => isWaiting(r)).length;
  // Compute time in the last 24h: every job's share of the window (serves hold a node but aren't counted).
  const jobHours = runs.filter((r) => r.cluster.kind === 'job' && !isWaiting(r)).reduce((h, r) => {
    const from = Math.max(r.started_at_ms, now - 24 * HOUR), to = r.finished_at_ms ?? (isLive(r, pods) ? now : from);
    return h + Math.max(0, to - from) / HOUR;
  }, 0);

  const band = (
    <>
      <div className="flex-none flex items-center gap-2">
        <MissionViewSwitch view={view} onChange={onViewChange} />
        <div className="seg !hidden lg:!inline-flex" role="group" aria-label="Time range">
          {(['6h', '24h', '7d', 'fit'] as Zoom[]).map((z) => (
            <button key={z} type="button" aria-pressed={zoom === z} onClick={() => setZoom(z)}>{z === 'fit' ? 'Fit' : z}</button>
          ))}
        </div>
        <div className="ml-auto flex items-center gap-2">
          <button onClick={onCompare} className="btn btn-ghost !hidden lg:!inline-flex"><GitCompareArrows size={13} />Compare</button>
          <button onClick={onCreateSweep} className="btn !hidden lg:!inline-flex"><FlaskConical size={13} />Sweep</button>
          <button onClick={onStartRun} className="btn btn-primary"><Plus size={13} />New run</button>
        </div>
      </div>
      <div className="flex-none flex items-stretch gap-3 overflow-x-auto no-scrollbar">
        {[
          [String(active.length), 'In flight', [active.length ? `on ${new Set(active.map((r) => r.pod_id)).size} of ${pods.length} nodes` : 'nothing running', queuedCount ? `${queuedCount} queued` : '', staleCount ? `${staleCount} on an offline node` : ''].filter(Boolean).join(' · ')],
          [String(day.filter((r) => r.status === 'completed').length), 'Completed', 'last 24 h'],
          [String(day.filter((r) => r.status === 'failed').length), 'Failed', 'last 24 h'],
          [jobHours.toFixed(jobHours < 10 ? 1 : 0), 'Job hours', 'last 24 h'],
        ].map(([v, k, sub]) => (
          <div key={k} className="panel flex-1 min-w-[150px] px-3.5 py-3">
            <div className="caps">{k}</div>
            <div className="flex items-baseline gap-2 mt-1 min-w-0">
              <span className="text-[20px] font-semibold tracking-[-0.02em] leading-none tabular-nums">{v}</span>
              <span className="text-[11.5px] text-[var(--v-faint)] truncate">{sub}</span>
            </div>
          </div>
        ))}
      </div>
    </>
  );

  const empty = !loading && !error && runs.length === 0;
  const signedOut = !!error && /permission/i.test(error);

  return (
    <div className="flex-1 min-h-0 flex flex-col gap-3">
      {band}
      {error && !signedOut && (
        <div className="px-3.5 py-2.5 rounded-[9px] bg-[var(--v-err)]/10 text-[12px] text-[var(--v-err)]">
          Runs subscription error: <span className="font-mono">{error}</span>
        </div>
      )}

      {/* Narrow screens: stacked cards */}
      <div className="lg:hidden flex-1 min-h-0 overflow-y-auto custom-scrollbar flex flex-col gap-3">
        {empty && <NoRuns onStartRun={onStartRun} />}
        {signedOut && <p className="text-center text-[13px] text-[var(--v-dim)] py-10">Sign in to see runs.</p>}
        {runs.map((r) => (
          <RunCard key={r.id} run={r} canCancel={canAct(r)} onRegister={r.status === 'completed' ? onRegister : undefined} />
        ))}
      </div>

      {/* lg+: timeline + drawer */}
      <div className="panel hidden lg:grid flex-1 min-h-0 grid-cols-[200px_minmax(0,1fr)]">
        <div className="overflow-hidden">
          <div style={{ height: AXIS_H }} className="px-4 flex items-end pb-2 section-label">Nodes</div>
          {lanes.map(({ id, pod }) => {
            if (id === QUEUE_LANE) {
              return (
                <div key={id} style={{ height: LANE_H }} className="px-4 flex flex-col justify-center gap-1">
                  <div className="flex items-center gap-2.5 text-[13px] font-semibold">
                    <span className="w-2 h-2 rounded-full flex-none shadow-[inset_0_0_0_1.5px_var(--v-dim)]" />
                    Queue
                  </div>
                  <div className="pl-[18px] text-[11px] text-[var(--v-faint)]">{queuedCount} waiting for a node</div>
                </div>
              );
            }
            const util = pod?.utilisation?.gpu_util_pct ?? 0;
            const lit = pod && pod.status !== 'offline' ? Math.round((util / 100) * 8) : 0;
            const status = pod?.status ?? 'offline';
            const ink = podAccent(pod);
            return (
              <div key={id} style={{ height: LANE_H }} className="px-4 flex flex-col justify-center gap-1">
                <div className="flex items-center gap-2.5 text-[13px] font-semibold min-w-0">
                  <span className={`w-2 h-2 rounded-full flex-none ${
                    status === 'busy' ? 'bg-oracle-accent' : status === 'online' ? 'bg-[var(--v-ok)]' : status === 'degraded' ? 'bg-[var(--v-warn)]' : 'bg-[var(--v-faint)]'
                  }`} />
                  <span className="truncate" style={pod && pod.accent !== 'neutral' ? { color: ink.ink } : undefined}>{pod?.display_name ?? id}</span>
                </div>
                <div className="flex items-center justify-between gap-2 pl-[18px] text-[11px] text-[var(--v-faint)]">
                  <span className="truncate">{pod ? `${pod.accelerator.device_count}× ${pod.accelerator.sku}` : 'not in /pods'}</span>
                  <span className="flex gap-0.5 flex-none" title={pod?.utilisation ? `${Math.round(util)}% GPU util` : 'no utilisation reported'}>
                    {Array.from({ length: 8 }, (_, i) => (
                      <i key={i} className="block w-[3px] h-[9px] rounded-[1px]"
                        style={{ background: i < lit ? `rgba(${ink.rgb},${i < lit - 2 ? 1 : 0.45})` : 'rgba(255,255,255,0.07)' }} />
                    ))}
                  </span>
                </div>
              </div>
            );
          })}
        </div>

        <div ref={trackRef} className="relative overflow-hidden">
          {/* axis */}
          <div style={{ height: AXIS_H }} className="relative">
            {ticks.map((t) => Math.abs(t - now) > tickStep / 3 && (
              <span key={t} style={{ left: X(t) }} className="absolute top-[18px] -translate-x-1/2 text-[10.5px] text-[var(--v-faint)] tabular-nums">
                {relLabel(t - now)}
              </span>
            ))}
          </div>
          {/* what hasn't happened yet: a shade lighter */}
          <div style={{ left: X(now), top: AXIS_H }} className="absolute bottom-0 right-0 bg-white/[0.018]" />
          {/* lanes */}
          {lanes.map(({ id }) => (
            <div key={id} style={{ height: LANE_H }} className="relative">
              <div className="absolute inset-x-0 top-1/2 h-px bg-white/[0.04]" />
              {runs.filter((r) => r.pod_id === id).map((r) => {
                const end = r.finished_at_ms ?? now;
                if (end < t0 || r.started_at_ms > t1) return null;
                // A queued job hasn't run yet: draw it just past NOW, wide enough to read why it waits.
                const left = isWaiting(r) ? X(now) + 10 : X(Math.max(r.started_at_ms, t0));
                const width = isWaiting(r) ? Math.max(150, Math.min(260, W - left - 12)) : Math.max(6, X(Math.min(end, t1)) - left - 3);
                const nodeAcc = podAccent(pods.find((p) => p.id === r.pod_id));
                const p = progress.get(r.id)!;
                const live = isLive(r, pods);
                const stale = isInFlight(r) && !live;
                const sel = selected?.id === r.id;
                const queued = isWaiting(r);
                const meta = queued ? (r.cluster.reason || 'Waiting for a node')
                  : stale ? `node offline · ${RUN_STATUS[r.status].label.toLowerCase()}`
                  : live
                  ? [p.frac !== null && `${Math.round(p.frac * 100)}%`, p.etaMs !== null && `${formatDuration(p.etaMs)} left`, r.cluster.progress_label].filter(Boolean).join(' · ') || RUN_STATUS[r.status].label
                  : r.status === 'failed' ? 'failed' + (r.exit_code !== null ? ` · exit ${r.exit_code}` : '')
                  : RUN_STATUS[r.status].label;
                return (
                  <div key={r.id}>
                    {live && p.etaMs !== null && (
                      <div
                        style={{ left: X(now), width: Math.max(4, X(Math.min(now + p.etaMs, t1)) - X(now)), background: `repeating-linear-gradient(115deg, rgba(${nodeAcc.rgb},0.16) 0 3px, rgba(${nodeAcc.rgb},0.05) 3px 7px)` }}
                        className="absolute top-[13px] h-[38px] rounded-r-[7px] opacity-60"
                        title={`Projected finish in ${formatDuration(p.etaMs)} at the current pace`}
                      />
                    )}
                    <button
                      onClick={() => onSelect(r.id)}
                      style={{
                        left, width,
                        // A live bar takes its node's colour.
                        ...(live ? { background: `rgba(${nodeAcc.rgb},0.24)` } : {}),
                      }}
                      title={`${r.spec.name} · ${r.id}`}
                      className={`absolute top-[13px] h-[38px] rounded-[7px] overflow-hidden text-left transition-[background-color,box-shadow] duration-100 z-[2] ${
                        queued ? 'shadow-[inset_0_0_0_1px_rgba(255,255,255,0.14)] bg-[var(--v-s1)]'
                        : stale ? 'bg-[#2a2210]'
                        : live ? ''
                        : r.status === 'failed' ? 'bg-[#331a1c] hover:bg-[#3f2022]'
                        : r.status === 'cancelled' ? 'bg-[var(--v-s2)] opacity-60'
                        : 'bg-[var(--v-active)] hover:bg-[var(--v-hover)]'
                      } ${sel ? '!shadow-[inset_0_0_0_1.5px_rgb(var(--nexus-accent))]' : ''}`}
                    >
                      {width > 70 && (
                        <span className={`flex flex-col justify-center h-full pl-2.5 overflow-hidden ${live ? 'pr-6' : 'pr-2.5'}`}>
                          <span className="text-[12px] font-medium truncate">{r.spec.name}</span>
                          <span className="text-[10.5px] text-[var(--v-dim)] truncate">{meta}</span>
                        </span>
                      )}
                      {live && <span className="absolute right-2.5 top-1/2 -mt-[3px] w-1.5 h-1.5 rounded-full animate-nexus-breathe" style={{ background: nodeAcc.ink }} />}
                    </button>
                    {r.sweep_id && r.id === sweepLabelRun(id, r.sweep_id) && (
                      <span style={{ left: left + 2 }} className="absolute top-0 text-[9.5px] font-mono text-oracle-accent whitespace-nowrap z-[3]">
                        {r.sweep_id.slice(0, 10)}
                      </span>
                    )}
                  </div>
                );
              })}
            </div>
          ))}

          {/* now */}
          {X(now) <= W && (
            <div style={{ left: X(now) - 0.5 }} className="absolute top-[34px] bottom-0 w-px bg-oracle-accent/70 z-[4]">
              <span className="absolute -top-[18px] left-1/2 -translate-x-1/2 whitespace-nowrap rounded-[5px] px-1.5 h-[18px] inline-flex items-center text-[10px] font-semibold text-[var(--v-on-accent)] bg-oracle-accent">Now</span>
            </div>
          )}

          {(loading || empty || signedOut) && (
            <div className="absolute inset-0 flex items-center justify-center z-[5]">
              {loading ? <EmptyState icon={Loader2} spin title="Loading runs" />
                : signedOut ? <EmptyState icon={Activity} title="Sign in to see runs" message={error} />
                : <NoRuns onStartRun={onStartRun} />}
            </div>
          )}

        </div>
      </div>

      {selected && (
        <div className="hidden lg:block flex-none">
          <RunDrawer run={selected} canCancel={canAct(selected)} stale={isStale(selected, pods)} onRegister={onRegister} onOpen={() => { onSelect(selected.id); onViewChange('runs'); }} />
        </div>
      )}
    </div>
  );
};

const NoRuns = ({ onStartRun }: { onStartRun: () => void }) => (
  <EmptyState icon={Activity} title="No runs yet" message="Jobs land on this timeline as soon as the coordinator queues them, and move along it as they run.">
    <button onClick={onStartRun} className="btn btn-primary"><Play size={11} fill="currentColor" />New job</button>
  </EmptyState>
);
