// Fleet · Card table. Every node is a holographic trading card in its own
// accent: GPU load lights the cores, memory in use fills the window, the
// back has specs, health and recent jobs. While the New job sheet is open
// the cards show the placement preview: the best fit rises with a stamp,
// nodes that can't take the job grey out with the reason.

import { useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import type { CSSProperties } from 'react';
import { CloudOff, LayoutGrid, Loader2, Plus } from 'lucide-react';
import { startAgent, useBridgeStatus, type Pod, type PodHealthCheck } from '../../lib/fleet';
import { useAuth } from '../../lib/auth';
import type { Run } from '../../lib/runs';
import { podAccent } from '../../lib/nodeAccent';
import type { JobAccelerator } from '../../lib/placement';
import { NexusMark } from '../NexusMark';
import { EmptyState } from '../shell/EmptyState';
import './cardTable.css';

export interface FitPreview { best: string | null; why: Record<string, string | null> }
export interface JobPreset { accelerator?: JobAccelerator; gpu_memory_gb?: number; name?: string; node?: string; sweep?: boolean }

// Every node quiet for this long while an app is open (and so asking for 30 s heartbeats): the coordinator is down.
const QUIET_AFTER_MS = 3 * 60_000;

const FLAVOUR: Record<string, string> = {
  forge: 'The head of the house. Naps if you let it.', atlas: 'Holds up the cluster. Always awake, keeps the queue.', studio: 'Unified memory, unified calm.',
  vega: 'Runs hot. Runs fast. Runs again.', nova: 'Patient. Mostly.', kepler: 'Two GPUs, one opinion: bigger batches.',
  halo: 'Edge-sized, ambition-sized.', ember: 'Small GPU, big heart.', quartz: 'Lives on a lap. Mind the battery.',
  drift: 'Old reliable.', pip: 'No GPU, no problem.',
};
const CHIPS: [string, JobPreset, string][] = [
  ['CUDA job', { accelerator: 'cuda', gpu_memory_gb: 8 }, '#E9A15B'],
  ['Apple GPU job', { accelerator: 'appleGPU', gpu_memory_gb: 4 }, '#A99AF5'],
  ['Any GPU', { accelerator: 'any', gpu_memory_gb: 8 }, '#7DB7EE'],
  ['CPU task', { accelerator: 'cpu' }, '#8DBF6A'],
];

const physicalGb = (p: Pod) => (p.accelerator.memory_gb || 0) * Math.max(1, p.accelerator.device_count || 1);
const schedulableGb = (p: Pod) => p.cluster.gpu_memory_gb || physicalGb(p);
const stars = (gb: number) => '★'.repeat(gb >= 44 ? 4 : gb >= 22 ? 3 : gb >= 11 ? 2 : 1);
const flagged = (p: Pod): PodHealthCheck[] => p.cluster.health.filter((h) => h.status !== 'pass');
const accelLabel = (p: Pod) => (p.accelerator.kind === 'cuda' ? 'CUDA' : p.accelerator.kind === 'mps' ? 'Apple GPU' : p.accelerator.kind === 'tpu' ? 'TPU' : 'CPU');
const presetFor = (p: Pod): JobPreset => ({ accelerator: p.accelerator.kind === 'cuda' ? 'cuda' : p.accelerator.kind === 'mps' ? 'appleGPU' : 'cpu', node: p.id });
const ago = (ms: number) => { const m = Math.max(0, (Date.now() - ms) / 60000); return m < 60 ? `${Math.round(m)} min` : m < 1440 ? `${Math.round(m / 60)} h` : `${Math.round(m / 1440)} d`; };

/** A stable shuffle per card, so the same cores light up as load rises. */
const coreOrder = (id: string) => {
  let h = [...id].reduce((a, c) => (a * 31 + c.charCodeAt(0)) >>> 0, 7);
  const o = [...Array(48).keys()];
  for (let i = o.length - 1; i > 0; i--) { h = (h * 1103515245 + 12345) >>> 0; const j = h % (i + 1); [o[i], o[j]] = [o[j], o[i]]; }
  const rank = new Array<number>(48);
  o.forEach((cell, k) => { rank[cell] = k; });
  return rank;
};

function NodeCard({ pod, index, total, job, recent, win, fit, best, onNewJob, onOpenMission, canSubmit }: {
  pod: Pod; index: number; total: number; job: Run | null; recent: Run[]; win: boolean;
  fit: string | null | undefined; best: boolean; canSubmit: boolean;
  onNewJob: (p: JobPreset) => void; onOpenMission: () => void;
}) {
  const [flipped, setFlipped] = useState(false);
  // Start agent (offline cluster nodes): the coordinator starts it over SSH and says how it went.
  const { user } = useAuth();
  const [starting, setStarting] = useState<{ busy: boolean; ok?: boolean; message?: string }>({ busy: false });
  const start = async () => {
    if (!user) return;
    setStarting({ busy: true });
    const r = await startAgent(pod.id, user.uid).catch((e: Error) => ({ ok: false, message: e.message }));
    setStarting({ busy: false, ok: r.ok, message: r.message });
  };
  const cardRef = useRef<HTMLDivElement>(null), inRef = useRef<HTMLDivElement>(null);
  const acc = podAccent(pod), order = useMemo(() => coreOrder(pod.id), [pod.id]);
  const u = pod.utilisation, off = pod.status === 'offline', gpuPct = u?.gpu_util_pct ?? 0;
  const cap = physicalGb(pod), used = u?.vram_used_gb ?? 0, hasGpu = pod.accelerator.kind !== 'cpu';
  const cpuPct = pod.cluster.system?.cpu_util_pct ?? null, warns = flagged(pod);
  const lit = Math.round((hasGpu ? gpuPct : cpuPct ?? 0) / 100 * 48);
  const progress = job?.cluster.progress ?? null;

  const flipT = (f: boolean) => (f ? 'rotateY(180deg)' : '');
  useEffect(() => { if (inRef.current) inRef.current.style.transform = flipT(flipped); }, [flipped]);
  const onMove = (e: React.PointerEvent) => {
    const el = cardRef.current!, r = el.getBoundingClientRect(), x = (e.clientX - r.left) / r.width, y = (e.clientY - r.top) / r.height;
    el.classList.add('tilting'); el.style.setProperty('--mx', `${x * 100}%`); el.style.setProperty('--my', `${y * 100}%`);
    inRef.current!.style.transform = `${flipT(flipped)} rotateX(${(0.5 - y) * 16}deg) rotateY(${(x - 0.5) * (flipped ? -20 : 20)}deg) translateZ(10px)`;
  };
  const onLeave = () => { cardRef.current?.classList.remove('tilting'); if (inRef.current) inRef.current.style.transform = flipT(flipped); };

  const stat = (k: string, v: string, unit: string, f: number, na = false) => (
    <div className="ct-stat"><div className="k">{k}</div><div className={`v ${na ? 'na' : ''}`}>{v}<small>{unit}</small></div><div className="mb"><i style={{ width: `${na ? 0 : Math.min(1, Math.max(0, f)) * 100}%` }} /></div></div>
  );
  const style = {
    '--c': acc.rgb, '--ink': acc.ink, '--hex': acc.hex, '--d': `${index * 70}ms`, '--fx': `${(total / 2 - index) * 40}px`,
    ...(total === 2 ? { '--rot': `${index ? 3 : -3}deg`, transform: `rotate(${index ? 3 : -3}deg)` } : {}),
  } as CSSProperties;
  const cls = ['ct-card', job && 'busy', off && 'offline', win && 'win', flipped && 'flipped',
    fit !== undefined && (fit ? 'nofit' : 'fit'), best && 'best'].filter(Boolean).join(' ');
  const flavour = FLAVOUR[pod.id] ?? 'New here. Ready to work.';

  return (
    <div ref={cardRef} className={cls} style={style} onPointerMove={onMove} onPointerLeave={onLeave}
         onClick={(e) => { if ((e.target as HTMLElement).closest('button')) return; setFlipped((f) => !f); onLeave(); }}
         role="button" tabIndex={0} aria-label={`${pod.display_name}: ${flipped ? 'details' : 'summary'}. Press to flip.`}
         onKeyDown={(e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); setFlipped((f) => !f); } }}>
      <div ref={inRef} className="ct-in">
        <div className="ct-face ct-front">
          <div className="ct-foil" />
          <div className="ct-hd">
            <span className="nm">{pod.display_name}{pod.machine && ` · ${pod.machine}`}</span>
            {hasGpu && <span className="stars">{stars(schedulableGb(pod))}</span>}
            <span className={`ct-pill ${off ? 'off' : job ? 'live' : 'ok'}`}>{off ? 'Offline' : job ? 'Busy' : 'Online'}</span>
          </div>
          <div className="ct-art">
            {hasGpu ? (
              <div className="ct-cores">{order.map((rank, k) => <i key={k} className={rank < lit ? 'on' : ''} style={{ '--fd': `${(k * 137 % 100) / 60}s` } as CSSProperties} />)}</div>
            ) : <div className="ct-cpu">no GPU · {pod.cluster.cpu_threads} threads</div>}
            <div className="ct-liquid" style={{ '--lvl': `${cap ? Math.min(1, used / cap) * 100 : pod.cluster.system ? pod.cluster.system.ram_used_gb / pod.cluster.system.ram_total_gb * 100 : 0}%` } as CSSProperties}>
              <svg viewBox="0 0 200 10" preserveAspectRatio="none"><path d="M0 5 Q 12.5 0 25 5 T 50 5 T 75 5 T 100 5 T 125 5 T 150 5 T 175 5 T 200 5 V10 H0 Z" fill={`rgba(${acc.rgb},.45)`} /></svg>
            </div>
            <span className="tl">{cap ? `${used.toFixed(1)} / ${cap.toFixed(cap % 1 ? 1 : 0)} GB` : pod.cluster.system ? `RAM ${pod.cluster.system.ram_used_gb.toFixed(1)} / ${pod.cluster.system.ram_total_gb.toFixed(0)} GB` : ''}</span>
            <span className="tr">{pod.accelerator.device_count > 1 ? `${pod.accelerator.device_count}× GPU` : accelLabel(pod)}</span>
          </div>
          <div className="ct-type"><span>{pod.accelerator.sku}</span><span>{pod.cluster.role}</span></div>
          <div className="ct-stats">
            {hasGpu ? stat('LOAD', u ? gpuPct.toFixed(0) : '—', u ? '%' : '', gpuPct / 100, !u) : stat('CPU', cpuPct !== null ? cpuPct.toFixed(0) : '—', '%', (cpuPct ?? 0) / 100, cpuPct === null)}
            {stat(hasGpu ? 'VRAM' : 'RAM', hasGpu ? used.toFixed(1) : (pod.cluster.system?.ram_used_gb ?? 0).toFixed(1), ` /${hasGpu ? cap.toFixed(0) : (pod.cluster.system?.ram_total_gb ?? 0).toFixed(0)}`, hasGpu ? (cap ? used / cap : 0) : (pod.cluster.system ? pod.cluster.system.ram_used_gb / pod.cluster.system.ram_total_gb : 0), !u && hasGpu)}
            {stat('HEAT', u?.temperature_c != null ? u.temperature_c.toFixed(0) : '—', u?.temperature_c != null ? '°C' : '', (u?.temperature_c ?? 0) / 90, u?.temperature_c == null)}
            {stat('POWER', u?.power_w != null ? u.power_w.toFixed(0) : '—', u?.power_w != null ? 'W' : '', (u?.power_w ?? 0) / 700, u?.power_w == null)}
          </div>
          <div className="ct-ability">
            {job ? <><b>{job.spec.name}</b><div className="pb"><i style={{ width: `${Math.round((progress ?? 0) * 100)}%` }} /></div></>
              : off ? (
                <div className="ct-revive">
                  <em>{starting.busy ? `Starting ${pod.display_name}'s agent…` : starting.message ?? `Last seen ${ago(pod.last_heartbeat_ms)} ago.`}</em>
                  {canSubmit && !starting.busy && (
                    <button type="button" className="btn" onClick={start}
                            title="Asks the coordinator to start this node's agent over SSH. Works while the machine is on, awake and on the network.">
                      {starting.ok === false ? 'Try again' : 'Start agent'}</button>
                  )}
                </div>
              ) : <em>{flavour}</em>}
          </div>
          <span className="ct-num">{String(index + 1).padStart(2, '0')}/{String(total).padStart(2, '0')}</span>
        </div>
        <div className="ct-face ct-back">
          <div className="bh"><span className="w-[1.9em] h-[1.9em] rounded-[.6em] grid place-items-center bg-white/[0.05]"><NexusMark size={12} /></span><span className="nm">{pod.display_name}{pod.machine && ` · ${pod.machine}`}</span><span className="tag">{pod.accent}</span></div>
          <h6>SPECS</h6>
          <dl>
            <dt>Hardware</dt><dd>{pod.cluster.hardware || pod.accelerator.sku}</dd>
            <dt>GPU memory</dt><dd>{hasGpu ? `${schedulableGb(pod).toFixed(1)} GB schedulable` : 'none'}</dd>
            <dt>CPU</dt><dd>{pod.cluster.cpu_threads} threads{cpuPct !== null ? ` · ${cpuPct.toFixed(0)}% busy` : ''}</dd><dt>RAM</dt><dd>{pod.cluster.ram_gb.toFixed(0)} GB</dd>
            <dt>Agent</dt><dd>{pod.agent_version || '—'}</dd>
            {pod.host?.tailscale_ip && <><dt>Tailscale</dt><dd className="font-mono">{pod.host.tailscale_ip}</dd></>}
          </dl>
          <h6>HEALTH · {warns.length ? `${warns.length} TO LOOK AT` : 'ALL GOOD'}</h6>
          <div className="ct-hl">
            {warns.map((h) => <div key={h.id} className={h.status === 'fail' ? 'f' : 'w'} title={h.detail}><span>{h.title}</span></div>)}
            {pod.cluster.health.filter((h) => h.status === 'pass').slice(0, Math.max(1, 3 - warns.length)).map((h) => <div key={h.id}><span>{h.title}</span></div>)}
          </div>
          <h6>RECENT</h6>
          <div className="ct-hl">{recent.length ? recent.slice(0, 2).map((r) => <div key={r.id} className={r.status === 'failed' ? 'f' : ''}><span>{r.spec.name} · {ago(r.finished_at_ms ?? r.started_at_ms)}</span></div>) : <div><span>No jobs yet</span></div>}</div>
          <div className="ct-acts">
            <button type="button" className="btn btn-primary" disabled={!canSubmit || off} onClick={() => onNewJob(presetFor(pod))}
                    title={`A job that runs only on ${pod.display_name}`}>Run here</button>
            <button type="button" className="btn" onClick={onOpenMission}>Mission</button>
          </div>
        </div>
        <div className={`ct-stamp ${best ? 'good' : ''}`}><span>{best ? 'best fit' : fit ?? ''}</span></div>
      </div>
      {warns.length > 0 && <span className="ct-badge" title={warns.map((w) => w.title).join(' · ')}>{warns.length}</span>}
    </div>
  );
}

export function CardTable({ pods, runs, loading, error, canSubmit, preview, onNewJob, onOpenMission }: {
  pods: Pod[]; runs: Run[]; loading: boolean; error: string | null; canSubmit: boolean; preview: FitPreview | null;
  onNewJob: (preset?: JobPreset) => void; onOpenMission: () => void;
}) {
  // The head node first, then the workers.
  const table = useMemo(() => [...pods].sort((a, b) => Number(b.cluster.role === 'head') - Number(a.cluster.role === 'head')), [pods]);
  const jobOn = useMemo(() => {
    const m = new Map<string, Run>();
    for (const r of runs) if ((r.status === 'running' || r.status === 'starting') && !m.has(r.pod_id)) m.set(r.pod_id, r);
    return m;
  }, [runs]);
  const recentOn = (id: string) => runs.filter((r) => r.pod_id === id && r.finished_at_ms).sort((a, b) => (b.finished_at_ms ?? 0) - (a.finished_at_ms ?? 0));
  const queued = runs.filter((r) => r.status === 'queued').length, running = runs.filter((r) => r.status === 'running').length;

  // The coordinator's own health: today's Firestore writes, and whether it has gone quiet (atlas down or
  // offline): every node's last heartbeat is old while this app is open and asking for 30 s ones.
  const bridge = useBridgeStatus();
  const [now, setNow] = useState(0);
  useEffect(() => {
    const tick = () => setNow(Date.now());
    const t0 = setTimeout(tick, 0), t = setInterval(tick, 15_000);
    return () => { clearTimeout(t0); clearInterval(t); };
  }, []);
  const newest = Math.max(0, ...pods.map((p) => p.last_heartbeat_ms));
  const quietMin = now && newest && now - newest > QUIET_AFTER_MS ? Math.round((now - newest) / 60_000) : 0;
  const writesShare = bridge ? bridge.writesToday / bridge.quota : 0;

  // A card shimmers when one of its jobs completes.
  const seen = useRef(new Map<string, string>());
  const [wins, setWins] = useState<Set<string>>(new Set());
  useEffect(() => {
    const done: string[] = [];
    for (const r of runs) {
      const prev = seen.current.get(r.id);
      if (prev && prev !== 'completed' && r.status === 'completed') done.push(r.pod_id);
      seen.current.set(r.id, r.status);
    }
    if (!done.length) return;
    const t0 = setTimeout(() => setWins(new Set(done)), 0), t1 = setTimeout(() => setWins(new Set()), 1400);
    return () => { clearTimeout(t0); clearTimeout(t1); };
  }, [runs]);

  // Size the cards to the table: up to 6 across, never smaller than a readable card.
  const tableRef = useRef<HTMLDivElement>(null);
  const [box, setBox] = useState({ w: 1000, h: 600 });
  useLayoutEffect(() => {
    const el = tableRef.current; if (!el) return;
    const ro = new ResizeObserver(([e]) => setBox({ w: e.contentRect.width, h: e.contentRect.height }));
    ro.observe(el);
    return () => ro.disconnect();
  }, []);
  const N = Math.max(1, table.length), maxCols = Math.max(1, Math.floor((box.w + 20) / 170));
  const cols = Math.min(N, maxCols, N <= 2 ? 2 : N <= 4 ? 4 : 6), rows = Math.ceil(N / cols), gap = N <= 4 ? 30 : 18;
  let cw = Math.min(N <= 2 ? 300 : 260, (box.w - gap * (cols - 1)) / cols);
  const fitH = (box.h - 24 - gap * (rows - 1)) / rows / 1.4;
  if (fitH < cw) cw = Math.max(150, fitH);
  cw = Math.floor(cw);

  return (
    <div className="flex-1 min-h-0 flex flex-col overflow-hidden relative">
      <div className="flex items-center gap-3 pl-1 min-h-7 flex-wrap">
        {/* What the cluster is doing: nodes up, then the coordinator's queue. */}
        <span className="text-[12px] text-[var(--v-dim)]">
          {error || loading ? null : <><b className="font-semibold text-oracle-text">{pods.filter((p) => p.status !== 'offline').length} of {pods.length}</b> online</>}</span>
        {!error && !loading && <>
          <span className="text-[12px] text-[var(--v-dim)]"><b className="font-semibold text-oracle-text">{running}</b> running</span>
          <span className="text-[12px] text-[var(--v-dim)]">{queued ? <><b className="font-semibold text-oracle-text">{queued}</b> waiting</> : 'Queue empty'}</span>
        </>}
        {bridge && <span className={`text-[11px] font-mono ${writesShare > 0.8 ? 'text-[var(--v-warn)]' : 'text-[var(--v-faint)]'}`}
                         title="Firestore writes the coordinator has made today; the free tier allows 20,000 a day (resets at midnight Pacific)">
          {(bridge.writesToday / 1000).toFixed(1)}k / {bridge.quota / 1000}k writes today</span>}
        <button type="button" className="btn btn-primary ml-auto" onClick={() => onNewJob()} disabled={!canSubmit} title={canSubmit ? 'New job' : 'Only the cluster owner can submit jobs'}>
          <Plus size={13} />New job
        </button>
      </div>

      {quietMin > 0 && (
        <div className="mt-3 rounded-[9px] px-3.5 py-2.5 text-[12px] leading-relaxed bg-[var(--v-warn)]/10 text-[var(--v-warn)]" role="status">
          The coordinator on atlas hasn't reported for {quietMin} min, so what you see here is out of date and new jobs wait.
          Is atlas asleep, off or off the network? <span className="text-oracle-muted">Check with scripts/deploy.sh status mini.</span>
        </div>
      )}

      <div ref={tableRef} className="flex-1 min-h-0 overflow-y-auto no-scrollbar px-4 md:px-6 pt-8 pb-24">
        {table.length === 0 ? (
          error ? <EmptyState icon={CloudOff} title={/permission|sign in/i.test(error) ? 'Sign in to see the fleet' : "Can't reach the coordinator"} message={error} />
          : loading ? <EmptyState icon={Loader2} spin title="Connecting to the coordinator" message="Your machines appear here as soon as it answers." />
          : <EmptyState icon={LayoutGrid} title="No nodes yet" message="Start the coordinator on atlas (cluster/README.md). Each machine running the agent gets a card here." />
        ) : (
          <div className="ct-grid" style={{ '--cols': cols, '--cw': `${cw}px`, '--gap': `${gap}px`, '--k': cw / 260 } as CSSProperties}>
            {table.map((p, i) => (
              <NodeCard key={`${p.id}-${table.length}`} pod={p} index={i} total={table.length} job={jobOn.get(p.id) ?? null} recent={recentOn(p.id)}
                        win={wins.has(p.id)} fit={preview ? preview.why[p.id] ?? null : undefined}
                        best={!!preview && preview.best === p.id} canSubmit={canSubmit}
                        onNewJob={onNewJob} onOpenMission={onOpenMission} />
            ))}
          </div>
        )}
      </div>

      <div className="absolute left-1/2 -translate-x-1/2 bottom-2 flex items-center gap-0.5 p-1 rounded-[11px] bg-[var(--v-s1)] z-10 max-w-full overflow-x-auto no-scrollbar">
        <span className="text-[11.5px] text-[var(--v-faint)] px-2.5 whitespace-nowrap">Deal a job</span>
        {CHIPS.map(([label, preset, color]) => (
          <button key={label} type="button" className="ct-chipbtn flex items-center gap-2 pr-3 pl-1.5 h-10 rounded-lg hover:bg-[var(--v-s3)] text-[12px] whitespace-nowrap transition-colors duration-100 disabled:opacity-40"
                  disabled={!canSubmit} onClick={() => onNewJob(preset)}>
            <span className="ct-chip" style={{ '--cc': color } as CSSProperties} />{label}
          </button>
        ))}
      </div>
    </div>
  );
}
