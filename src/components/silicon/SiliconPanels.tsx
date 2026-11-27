// Silicon · instrument panels. One panel per node that is reporting, in the
// node's accent: three rings (GPU load outside, GPU memory, CPU inside), a
// meter per resource, a GPU-load trend and what it is running. Two nodes get
// big panels; more get a scrolling grid of compact ones.

import { useEffect, useState } from 'react';
import type { CSSProperties } from 'react';
import type { Pod } from '../../lib/fleet';
import type { Run } from '../../lib/runs';
import { podAccent } from '../../lib/nodeAccent';

const clamp01 = (v: number) => Math.max(0, Math.min(1, v));
const physicalGb = (p: Pod) => (p.accelerator.memory_gb || 0) * Math.max(1, p.accelerator.device_count || 1);
const ago = (ms: number) => { const m = Math.max(0, (Date.now() - ms) / 60000); return m < 60 ? `${Math.round(m)} min` : m < 1440 ? `${Math.round(m / 60)} h` : `${Math.round(m / 1440)} d`; };

function arc(cx: number, cy: number, r: number, f: number) {
  f = Math.min(0.9999, clamp01(f));
  const a0 = -Math.PI / 2, a1 = a0 + f * Math.PI * 2;
  return `M${cx + r * Math.cos(a0)},${cy + r * Math.sin(a0)} A${r},${r} 0 ${f > 0.5 ? 1 : 0} 1 ${cx + r * Math.cos(a1)},${cy + r * Math.sin(a1)}`;
}
function smooth(pts: [number, number][]) {
  if (pts.length < 2) return '';
  let d = `M${pts[0][0]},${pts[0][1]}`;
  for (let i = 0; i < pts.length - 1; i++) {
    const p0 = pts[i - 1] ?? pts[i], p1 = pts[i], p2 = pts[i + 1], p3 = pts[i + 2] ?? p2;
    d += `C${(p1[0] + (p2[0] - p0[0]) / 6).toFixed(1)},${(p1[1] + (p2[1] - p0[1]) / 6).toFixed(1)} ${(p2[0] - (p3[0] - p1[0]) / 6).toFixed(1)},${(p2[1] - (p3[1] - p1[1]) / 6).toFixed(1)} ${p2[0].toFixed(1)},${p2[1].toFixed(1)}`;
  }
  return d;
}

/** GPU load samples per pod while the tab is open, for pods without the coordinator's per-minute history. */
function useSamples(pods: Pod[]) {
  const [samples, setSamples] = useState(() => new Map<string, number[]>());
  useEffect(() => {
    const t = setTimeout(() => setSamples((prev) => {
      const next = new Map(prev);
      for (const p of pods) {
        if (!p.utilisation || p.status === 'offline') continue;
        next.set(p.id, [...(next.get(p.id) ?? []), p.utilisation.gpu_util_pct].slice(-90));
      }
      return next;
    }), 0);
    return () => clearTimeout(t);
  }, [pods]);
  return samples;
}

function Meter({ k, color, v, unit, frac, why }: { k: string; color: string; v: string; unit: string; frac: number | null; why?: string }) {
  return (
    <div className="min-w-0">
      {/* A value that doesn't fit beside its label drops below it, right-aligned, instead of running off the card. */}
      <div className="flex flex-wrap items-baseline gap-x-2 text-[12px]">
        <span className="flex items-center gap-2 text-oracle-muted whitespace-nowrap"><i className="w-2 h-2 rounded-[3px] inline-block flex-none" style={{ background: color }} />{k}</span>
        <span className="ml-auto font-mono whitespace-nowrap">{v}<small className="text-[var(--v-dim)]">{unit}</small></span>
      </div>
      <div className="slash-bar mt-1.5 h-1.5"><i style={{ width: `${frac === null ? 0 : clamp01(frac) * 100}%`, background: `linear-gradient(90deg, ${color}55, ${color})` }} /></div>
      {why && <div className="text-[11px] text-[var(--v-faint)] mt-1 truncate">{why}</div>}
    </div>
  );
}

function Panel({ pod, big, job, last, samples }: { pod: Pod; big: boolean; job: Run | null; last: Run | null; samples: number[] }) {
  const acc = podAccent(pod), u = pod.utilisation, sys = pod.cluster.system;
  const hasGpu = pod.accelerator.kind !== 'cpu', cap = physicalGb(pod), used = u?.vram_used_gb ?? 0;
  const gpu = u?.gpu_util_pct ?? 0, cpu = sys?.cpu_util_pct ?? null;
  const S = big ? 236 : 138, c = S / 2, sw = big ? 11 : 7.5;
  const rings: [number, number, string, number][] = [
    [S * 0.424, hasGpu ? gpu / 100 : 0, acc.ink, 1], [S * 0.347, cap ? used / cap : 0, acc.hex, 0.75], [S * 0.271, (cpu ?? 0) / 100, '#9c9aab', 0.55],
  ];
  const hist = pod.cluster.history.length >= 3 ? pod.cluster.history.map((v) => v * 100) : samples;
  const span = pod.cluster.history.length >= 3 ? 'last hour' : 'since you opened this';
  const TH = big ? 120 : 46, top = Math.max(10, Math.ceil(Math.max(0, ...hist) * 1.25 / 10) * 10);
  const line = hist.length >= 2 ? smooth(hist.map((v, i) => [i / (hist.length - 1) * 600, TH - 4 - v / top * (TH - 12)])) : '';
  const apple = pod.accelerator.kind === 'mps', id = pod.id.replace(/[^a-z0-9]/gi, '');
  const busy = !!job;
  return (
    <div className="panel relative overflow-hidden flex flex-col" style={{ padding: big ? '18px 20px 16px' : '14px 16px 12px', gap: big ? 14 : 10 }}>
      <div className="absolute inset-x-0 top-0 h-[180px] pointer-events-none" style={{ background: `radial-gradient(420px 170px at 18% 0%, rgba(${acc.rgb},.13), transparent 70%)` }} />
      <div className="relative flex items-center gap-3 min-w-0">
        <span className="w-2 h-2 rounded-full flex-none" style={{ background: acc.hex, boxShadow: `0 0 12px ${acc.hex}` }} />
        <div className="min-w-0">
          <div className={`${big ? 'text-[18px]' : 'text-[15px]'} font-medium tracking-tight`} style={{ color: acc.ink }}>{pod.display_name}{pod.machine && ` · ${pod.machine}`}</div>
          <div className="text-[12px] text-[var(--v-dim)] line-clamp-2 leading-snug">{pod.cluster.hardware || `${pod.accelerator.device_count}× ${pod.accelerator.sku}`}</div>
        </div>
        <div className="ml-auto flex gap-1.5 flex-none">
          {big && <span className="pill">{pod.cluster.role}</span>}
          <span className="pill" style={busy ? { color: acc.ink, background: `rgba(${acc.rgb},.14)` } : { color: 'var(--v-ok)', background: 'rgba(143,216,181,.09)' }}>{busy ? 'Busy' : 'Online'}</span>
        </div>
      </div>
      <div className="relative grid items-center" style={{ gridTemplateColumns: `${S}px 1fr`, gap: big ? 22 : 16 }}>
        <div className="relative" style={{ width: S, height: S }}>
          <svg viewBox={`0 0 ${S} ${S}`} className="w-full h-full">
            <defs><filter id={`gl-${id}`} x="-30%" y="-30%" width="160%" height="160%"><feGaussianBlur stdDeviation="3.5" result="b" /><feMerge><feMergeNode in="b" /><feMergeNode in="SourceGraphic" /></feMerge></filter></defs>
            {rings.map(([r, f, col, op], i) => (
              <g key={i}>
                <circle cx={c} cy={c} r={r} fill="none" stroke="rgba(255,255,255,.045)" strokeWidth={sw} />
                {f > 0.003 && <path d={arc(c, c, r, f)} fill="none" stroke={col} strokeOpacity={op} strokeWidth={sw} strokeLinecap="round" filter={i === 0 ? `url(#gl-${id})` : undefined} style={{ transition: 'd .8s' }} />}
              </g>
            ))}
          </svg>
          <div className="absolute inset-0 grid place-content-center text-center">
            <div className="font-light tracking-tighter leading-none" style={{ fontSize: S * 0.17 }}>{hasGpu ? (u ? gpu.toFixed(0) : '—') : cpu !== null ? cpu.toFixed(0) : '—'}<small className="text-[var(--v-dim)]" style={{ fontSize: '.4em' }}>%</small></div>
            <div className="text-[11px] text-[var(--v-dim)] mt-1.5">{hasGpu ? 'GPU load' : 'CPU load'}</div>
          </div>
        </div>
        <div className="grid min-w-0" style={{ gap: big ? 14 : 8 }}>
          {big && hasGpu && <Meter k="GPU load" color={acc.ink} v={u ? gpu.toFixed(0) : '—'} unit=" %" frac={u ? gpu / 100 : null} />}
          {hasGpu
            ? <Meter k="GPU memory" color={acc.hex} v={used.toFixed(1)} unit={` / ${cap.toFixed(cap % 1 ? 1 : 0)} GB`} frac={cap ? used / cap : null}
                     why={big ? (apple ? `The scheduler may use ${pod.cluster.gpu_memory_gb.toFixed(1)} GB; the rest is shared with macOS` : `${pod.cluster.gpu_memory_gb.toFixed(1)} GB schedulable`) : undefined} />
            : <Meter k="GPU" color="#3b3a47" v="—" unit="" frac={null} why="No GPU · CPU jobs only" />}
          <Meter k="CPU" color="#9c9aab" v={cpu !== null ? cpu.toFixed(0) : '—'} unit={` % · ${pod.cluster.cpu_threads} thr`} frac={cpu !== null ? cpu / 100 : null} />
          <Meter k="RAM" color="#9c9aab" v={sys ? sys.ram_used_gb.toFixed(1) : '—'} unit={sys ? ` / ${sys.ram_total_gb.toFixed(0)} GB` : ''} frac={sys ? sys.ram_used_gb / sys.ram_total_gb : null} />
          {u?.temperature_c == null
            ? <Meter k="Temp · power" color="#3b3a47" v="—" unit="" frac={null} why={big && apple ? 'macOS doesn’t report these without root' : undefined} />
            : <Meter k="Temp · power" color={u.temperature_c >= 75 ? '#ee9a9a' : '#eac58a'} v={`${u.temperature_c.toFixed(0)}°C`} unit={u.power_w != null ? ` · ${u.power_w.toFixed(0)} W` : ''} frac={u.temperature_c / 90} />}
        </div>
      </div>
      <div className="relative mt-auto">
        <div className="flex justify-between text-[11px] text-[var(--v-dim)] mb-1.5"><span>GPU load · {span} · 0–{top}%</span><span className="font-mono">peak {Math.max(0, ...hist).toFixed(0)}%</span></div>
        <svg viewBox={`0 0 600 ${TH}`} preserveAspectRatio="none" className="w-full block" style={{ height: TH }}>
          <defs><linearGradient id={`ar-${id}`} x1="0" y1="0" x2="0" y2="1"><stop offset="0" stopColor={acc.hex} stopOpacity=".28" /><stop offset="1" stopColor={acc.hex} stopOpacity="0" /></linearGradient></defs>
          {line && <><path d={`${line} L600,${TH} L0,${TH} Z`} fill={`url(#ar-${id})`} /><path d={line} fill="none" stroke={acc.ink} strokeWidth="1.8" vectorEffect="non-scaling-stroke" /></>}
        </svg>
      </div>
      <div className="flex items-center gap-2.5 rounded-[14px] px-3 py-2.5 bg-white/[0.022] text-[12px] text-oracle-muted whitespace-nowrap min-w-0">
        {job ? <>
          <span className="w-2 h-2 rounded-full flex-none" style={{ background: acc.hex }} /><b className="font-medium text-oracle-text truncate min-w-0">{job.spec.name}</b>
          <div className="slash-bar flex-1 max-w-[160px] min-w-[40px] h-1"><i style={{ width: `${(job.cluster.progress ?? 0) * 100}%`, background: acc.ink }} /></div>
          <span className="font-mono">{job.cluster.progress != null ? `${Math.round(job.cluster.progress * 100)}%` : ''}</span>
        </> : <><span className="w-2 h-2 rounded-full flex-none bg-[var(--v-faint)]" /><span className="flex-none">Nothing running{last ? ' · last' : ''}</span>
          {last && <><b className="font-medium text-oracle-text truncate min-w-0">{last.spec.name}</b><span className="flex-none">{ago(last.finished_at_ms ?? last.started_at_ms)} ago</span></>}</>}
      </div>
    </div>
  );
}

export function SiliconPanels({ pods, runs }: { pods: Pod[]; runs: Run[] }) {
  const live = pods.filter((p) => p.status !== 'offline' && p.utilisation);
  const samples = useSamples(pods);
  const gpuNodes = live.filter((p) => p.accelerator.kind !== 'cpu');
  const util = gpuNodes.length ? gpuNodes.reduce((s, p) => s + (p.utilisation?.gpu_util_pct ?? 0), 0) / gpuNodes.length : null;
  const mem = gpuNodes.reduce((s, p) => s + (p.utilisation?.vram_used_gb ?? 0), 0);
  const sched = gpuNodes.reduce((s, p) => s + (p.cluster.gpu_memory_gb || physicalGb(p)), 0);
  const temps = live.filter((p) => p.utilisation?.temperature_c != null), hot = temps.reduce<Pod | null>((a, p) => (!a || p.utilisation!.temperature_c! > a.utilisation!.temperature_c! ? p : a), null);
  const power = live.filter((p) => p.utilisation?.power_w != null), watts = power.reduce((s, p) => s + p.utilisation!.power_w!, 0);
  const running = runs.filter((r) => r.status === 'running' || r.status === 'starting'), queued = runs.filter((r) => r.status === 'queued').length;
  const jobOn = (id: string) => running.find((r) => r.pod_id === id) ?? null;
  const lastOn = (id: string) => runs.filter((r) => r.pod_id === id && r.finished_at_ms).sort((a, b) => (b.finished_at_ms ?? 0) - (a.finished_at_ms ?? 0))[0] ?? null;
  const big = live.length <= 2, offline = pods.length - live.length;
  const tiles: [string, string, string][] = [
    ['Cluster GPU load', util !== null ? util.toFixed(0) : '—', util !== null ? `% · ${gpuNodes.length} GPU node${gpuNodes.length === 1 ? '' : 's'}` : ''],
    ['GPU memory', mem.toFixed(1), `/ ${sched.toFixed(1)} GB schedulable`],
    ['Jobs', String(running.length), `running · ${queued} queued`],
    ['Hottest', hot ? hot.utilisation!.temperature_c!.toFixed(0) : '—', hot ? `°C · ${hot.display_name}` : ''],
    ['Power', power.length ? watts.toFixed(0) : '—', `W · ${power.length} of ${live.length} report`],
  ];
  return (
    <div className="flex-1 min-h-0 flex flex-col gap-3.5">
      <div className="panel flex-none flex flex-row flex-wrap items-center py-4 px-2">
        {tiles.map(([k, v, s]) => (
          <div key={k} className="flex-1 min-w-[150px] px-4 border-r border-white/[0.04] last:border-0">
            <div className="caps">{k}</div>
            <div className="flex flex-wrap items-baseline gap-x-1 mt-0.5"><span className="text-[20px] font-light tracking-tight">{v}</span><small className="text-[11.5px] text-[var(--v-dim)] font-normal">{s}</small></div>
          </div>
        ))}
      </div>
      {live.length === 0 ? (
        <div className="panel flex-1 grid place-items-center text-sm text-[var(--v-dim)]">No node is reporting right now.</div>
      ) : (
        <div className={`flex-1 min-h-0 grid gap-3.5 ${big ? 'md:grid-cols-2 overflow-y-auto no-scrollbar' : 'overflow-y-auto no-scrollbar content-start'}`}
             style={big ? undefined : ({ gridTemplateColumns: 'repeat(auto-fill, minmax(330px, 1fr))', gridAutoRows: 'max-content' } as CSSProperties)}>
          {live.map((p) => <Panel key={p.id} pod={p} big={big} job={jobOn(p.id)} last={lastOn(p.id)} samples={samples.get(p.id) ?? []} />)}
        </div>
      )}
      {offline > 0 && <div className="text-[11px] text-[var(--v-faint)] px-1 -mt-1.5">{offline} pod{offline === 1 ? '' : 's'} offline and not shown</div>}
    </div>
  );
}
