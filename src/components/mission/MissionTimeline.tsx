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
import type { MissionView } from './MissionViewSwitch';

// Mission — time as the primary axis. One lane per pod, one slanted bar
// per run (the slash of the Fermion mark), a live head on in-flight runs,
// a dashed forecast to their ETA, sweep tags and retry links drawn in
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
    <div className="flex-none flex items-stretch gap-3.5 overflow-x-auto no-scrollbar">
      <div className="panel hidden lg:flex items-center px-3 flex-none"><MissionViewSwitch view={view} onChange={onViewChange} /></div>
      {[
        [String(active.length), 'in flight', [active.length ? `on ${new Set(active.map((r) => r.pod_id)).size} of ${pods.length} pods` : 'nothing running', queuedCount ? `${queuedCount} queued` : '', staleCount ? `${staleCount} on an offline node` : ''].filter(Boolean).join(' · ')],
        [String(day.filter((r) => r.status === 'completed').length), 'completed', 'last 24h'],
        [String(day.filter((r) => r.status === 'failed').length), 'failed', 'last 24h'],
        [jobHours.toFixed(jobHours < 10 ? 1 : 0), 'job hours', 'last 24h'],
      ].map(([v, k, sub]) => (
        <div key={k} className="panel flex-1 min-w-[170px] px-5 py-4">
          <div className="text-[28px] font-light tracking-[-0.03em] leading-none tabular-nums">
            {v}<span className="text-[13px] text-[var(--v-dim)] font-normal ml-1.5">{k}</span>
          </div>
          <div className="caps mt-2 truncate">{sub}</div>
        </div>
      ))}
      <div className="lg:hidden flex items-center gap-2 flex-none">
        <button onClick={onStartRun} className="btn btn-primary"><Plus size={13} />New run</button>
      </div>
    </div>
  );

  const empty = !loading && !error && runs.length === 0;
  const signedOut = !!error && /permission/i.test(error);

  return (
    <div className="flex-1 min-h-0 flex flex-col gap-3.5">
      {band}
      {error && !signedOut && (
        <div className="px-4 py-2.5 rounded-full bg-[var(--v-err)]/[0.07] text-[12px] text-[var(--v-err)]">
          Runs subscription error: <span className="font-mono">{error}</span>
        </div>
      )}

      {/* Narrow screens: stacked cards */}
      <div className="lg:hidden flex-1 min-h-0 overflow-y-auto custom-scrollbar flex flex-col gap-3">
        {empty && <EmptyState onStartRun={onStartRun} />}
        {signedOut && <p className="text-center text-[13px] text-[var(--v-dim)] py-10">Sign in to see runs.</p>}
        {runs.map((r) => (
          <RunCard key={r.id} run={r} canCancel={canAct(r)} onRegister={r.status === 'completed' ? onRegister : undefined} />
        ))}
      </div>

      {/* lg+: timeline + drawer */}
      <div className="panel hidden lg:grid flex-1 min-h-0 grid-cols-[200px_minmax(0,1fr)]">
        <div className="overflow-hidden">
          <div style={{ height: AXIS_H }} className="px-5 flex items-end pb-1.5 caps">Pods</div>
          {lanes.map(({ id, pod }) => {
            if (id === QUEUE_LANE) {
              return (
                <div key={id} style={{ height: LANE_H }} className="px-5 flex flex-col justify-center gap-1">
                  <div className="flex items-center gap-2.5 text-[13px] font-medium">
                    <span className="w-2 h-2 rounded-full flex-none shadow-[inset_0_0_0_1.5px_rgb(var(--nexus-muted))]" />
                    Queue
                  </div>
                  <div className="pl-[18px] text-[11px] font-mono text-[var(--v-dim)]">{queuedCount} waiting for a node</div>
                </div>
              );
            }
            const util = pod?.utilisation?.gpu_util_pct ?? 0;
            const lit = pod && pod.status !== 'offline' ? Math.round((util / 100) * 8) : 0;
            const status = pod?.status ?? 'offline';
            const ink = podAccent(pod);
            return (
              <div key={id} style={{ height: LANE_H }} className="px-5 flex flex-col justify-center gap-1">
                <div className="flex items-center gap-2.5 text-[13px] font-medium min-w-0">
                  <span className={`w-2 h-2 rounded-full flex-none ${
                    status === 'busy' ? 'bg-oracle-accent shadow-[0_0_8px_rgb(var(--nexus-accent)/0.7)]' : status === 'online' ? 'bg-[var(--v-ok)]' : status === 'degraded' ? 'bg-[var(--v-warn)]' : 'bg-[var(--v-faint)]'
                  }`} />
                  <span className="truncate" style={pod && pod.accent !== 'neutral' ? { color: ink.ink } : undefined}>{pod?.display_name ?? id}</span>
                </div>
                <div className="flex items-center justify-between gap-2 pl-[18px] text-[11px] font-mono text-[var(--v-dim)]">
                  <span className="truncate">{pod ? `${pod.accelerator.device_count}× ${pod.accelerator.sku}` : 'not in /pods'}</span>
                  <span className="flex gap-0.5 flex-none" title={pod?.utilisation ? `${Math.round(util)}% GPU util` : 'no utilisation reported'}>
                    {Array.from({ length: 8 }, (_, i) => (
                      <i key={i} className="block w-[5px] h-[5px] rounded-full"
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
              <span key={t} style={{ left: X(t) }} className="absolute top-[18px] -translate-x-1/2 text-[10.5px] font-mono text-[var(--v-dim)]">
                {relLabel(t - now)}
              </span>
            ))}
          </div>
          {/* future: a soft accent wash */}
          <div style={{ left: X(now), top: AXIS_H }} className="absolute bottom-0 right-0 bg-gradient-to-r from-oracle-accent/[0.035] to-transparent" />
          {/* lanes */}
          {lanes.map(({ id }, li) => (
            <div key={id} style={{ height: LANE_H }} className="relative">
              {/* faint lane guide, fading at both ends */}
              <div className={`absolute left-0 right-4 top-1/2 h-px bg-gradient-to-r from-transparent ${li % 2 ? 'via-white/[0.03]' : 'via-white/[0.04]'} to-transparent`} />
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
                        style={{ left: X(now), width: Math.max(4, X(Math.min(now + p.etaMs, t1)) - X(now)) }}
                        className="absolute top-[13px] h-[38px] rounded-full bg-gradient-to-r from-oracle-accent/20 via-oracle-accent/[0.05] to-transparent shadow-[inset_0_0_0_1px_rgb(var(--nexus-accent)/0.1)]"
                        title={`Projected finish in ${formatDuration(p.etaMs)} at the current pace`}
                      />
                    )}
                    <button
                      onClick={() => onSelect(r.id)}
                      style={{
                        left, width,
                        // Live bars glow in their node's colour (forge copper, mini lavender).
                        ...(live && !sel ? {
                          background: `linear-gradient(90deg, rgba(${nodeAcc.rgb},0.08), rgba(${nodeAcc.rgb},0.32))`,
                          boxShadow: `inset 0 1px 0 rgba(255,255,255,0.08), 0 0 24px -6px rgba(${nodeAcc.rgb},0.55)`,
                        } : {}),
                      }}
                      title={`${r.spec.name} · ${r.id}`}
                      className={`absolute top-[13px] h-[38px] rounded-full overflow-hidden text-left transition-shadow z-[2] ${
                        queued ? 'bg-white/[0.025] shadow-[inset_0_0_0_1px_rgba(255,255,255,0.1)]'
                        : stale ? 'bg-[var(--v-warn)]/[0.05] shadow-[inset_0_0_0_1px_rgb(234_197_138/0.25)]'
                        : live ? 'bg-gradient-to-r from-oracle-accent/[0.08] to-oracle-accent/[0.32] shadow-[inset_0_1px_0_rgba(255,255,255,0.08),0_0_24px_-6px_rgb(var(--nexus-accent)/0.55)]'
                        : r.status === 'failed' ? 'bg-gradient-to-r from-[var(--v-err)]/[0.05] to-[var(--v-err)]/20 shadow-[inset_0_1px_0_rgba(255,255,255,0.05)]'
                        : r.status === 'cancelled' ? 'bg-white/[0.04] opacity-50'
                        : 'bg-gradient-to-br from-white/[0.08] to-white/[0.035] shadow-[inset_0_1px_0_rgba(255,255,255,0.06),0_10px_20px_-12px_rgba(0,0,0,0.9)] hover:from-white/[0.11]'
                      } ${sel ? '!shadow-[inset_0_0_0_1.5px_rgba(255,255,255,0.7),0_0_28px_-6px_rgb(var(--nexus-accent)/0.6)]' : ''}`}
                    >
                      {width > 70 && (
                        <span className={`flex flex-col justify-center h-full pl-4 overflow-hidden ${live ? 'pr-7' : 'pr-4'}`}>
                          <span className="text-[12px] font-medium truncate">{r.spec.name}</span>
                          <span className="text-[10.5px] font-mono text-[var(--v-dim)] truncate">{meta}</span>
                        </span>
                      )}
                      {live && <span className="absolute right-[9px] top-1/2 -mt-[4.5px] w-[9px] h-[9px] rounded-full bg-white shadow-[0_0_12px_rgb(var(--nexus-accent)),0_0_4px_#fff] animate-nexus-breathe" />}
                    </button>
                    {r.sweep_id && (
                      <span style={{ left: left + 16 }} className="absolute -top-px text-[9.5px] font-mono font-medium tracking-wide text-oracle-accent whitespace-nowrap z-[3]">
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
            <div style={{ left: X(now) - 1 }} className="absolute top-3.5 bottom-0 w-[2px] rounded-full bg-gradient-to-b from-oracle-accent to-oracle-accent/10 shadow-[0_0_14px_rgb(var(--nexus-accent)/0.7)] z-[4]">
              <span className="absolute -top-1 left-1/2 -translate-x-1/2 whitespace-nowrap rounded-full px-2.5 py-[3px] text-[10px] font-mono font-semibold text-[#0c0c11] bg-oracle-accent shadow-[0_6px_16px_-6px_rgb(var(--nexus-accent)/0.9)]">NOW</span>
            </div>
          )}

          {(loading || empty || signedOut) && (
            <div className="absolute inset-0 flex items-center justify-center z-[5]">
              {loading ? (
                <div className="flex items-center gap-2 text-[12px] text-[var(--v-dim)]"><Loader2 size={14} className="animate-spin" />Subscribing to /runs…</div>
              ) : signedOut ? (
                <div className="text-center">
                  <p className="text-[13px] font-medium">Sign in to see runs</p>
                  <p className="text-[12px] font-mono text-[var(--v-dim)] mt-1">{error}</p>
                </div>
              ) : <EmptyState onStartRun={onStartRun} />}
            </div>
          )}

          {/* dock */}
          <div className="hud !rounded-full absolute left-1/2 -translate-x-1/2 bottom-4 z-[6] flex items-center gap-1.5 p-[7px]">
            <button onClick={onStartRun} className="btn btn-primary"><Plus size={13} />New run</button>
            <button onClick={onCreateSweep} className="btn btn-ghost"><FlaskConical size={13} />Sweep</button>
            <button onClick={onCompare} className="btn btn-ghost"><GitCompareArrows size={13} />Compare</button>
            <div className="sunk flex p-[3px] rounded-full ml-1">
              {(['6h', '24h', '7d', 'fit'] as Zoom[]).map((z) => (
                <button key={z} onClick={() => setZoom(z)} className={`px-2.5 h-[26px] rounded-full text-[11px] font-mono transition-colors ${zoom === z ? 'bg-[var(--v-s3)] text-oracle-text shadow-[inset_0_1px_0_rgba(255,255,255,0.06)]' : 'text-[var(--v-dim)] hover:text-oracle-text'}`}>{z}</button>
              ))}
            </div>
          </div>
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

const EmptyState = ({ onStartRun }: { onStartRun: () => void }) => (
  <div className="flex flex-col items-center text-center gap-2 max-w-sm px-6 py-8">
    <Activity size={18} className="text-[var(--v-dim)]" />
    <p className="text-[13px] font-medium">No runs yet</p>
    <p className="text-[12px] text-[var(--v-dim)] leading-relaxed">
      Jobs land on this timeline as soon as the coordinator queues them, and move along it as they run.
    </p>
    <button onClick={onStartRun} className="btn btn-primary mt-2"><Play size={11} fill="currentColor" />New job</button>
  </div>
);
