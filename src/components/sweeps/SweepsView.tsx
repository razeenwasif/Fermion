// Sweeps · the coordinator's sweeps. A sweep is a New job with parameters:
// the coordinator runs one trial per combination (as /runs sharing a
// sweep_id), one at a time. This groups them back together: progress, the
// best trial on any metric the trials report (fermion_track's summary, or the
// job's DUET_METRIC), parallel coordinates and parameter importance, every
// trial's parameters, and actions on the whole sweep.

import { useMemo, useState } from 'react';
import { GitCompareArrows, Loader2, Plus, Square, Trash2, Trophy } from 'lucide-react';
import type { Pod } from '../../lib/fleet';
import type { Run } from '../../lib/runs';
import { cancelRun, deleteRun, formatRuntime } from '../../lib/runs';
import { podAccent } from '../../lib/nodeAccent';
import { formatAgo } from '../../lib/format';
import { RUN_STATUS } from '../mission/runStatus';
import { fmtValue, useManyRunMetrics } from '../../lib/tracking';
import { SweepAnalysis } from './SweepAnalysis';

interface Sweep {
  id: string; name: string; trials: Run[]; params: string[];
  done: number; failed: number; running: number; queued: number; startedMs: number;
}

/** What a trial reports for `metric`: its summary value, else the last DUET_METRIC value of that name. */
const valueOf = (r: Run, metric: string | null): number | null => {
  if (!metric) return null;
  const s = r.cluster.summary[metric];
  if (typeof s === 'number') return s;
  const m = r.cluster.metric;
  return m && m.name === metric && m.values.length ? m.values[m.values.length - 1] : null;
};
const lowerBetter = (metric: string | null) => !metric || /loss|err|perplex|mse|mae|time/i.test(metric);
/** Metrics a sweep's trials report, loss-like first. */
const metricsOf = (trials: Run[]): string[] => {
  const names = new Set<string>();
  for (const t of trials) {
    for (const [k, v] of Object.entries(t.cluster.summary)) if (typeof v === 'number' && !k.startsWith('system/')) names.add(k);
    if (t.cluster.metric) names.add(t.cluster.metric.name);
  }
  return [...names].sort((a, b) => Number(!/loss/i.test(a)) - Number(!/loss/i.test(b)) || a.localeCompare(b));
};
const fmtMetric = (v: number | null) => (v === null ? '—' : fmtValue(v));

function group(runs: Run[]): Sweep[] {
  const by = new Map<string, Run[]>();
  for (const r of runs) if (r.sweep_id) by.set(r.sweep_id, [...(by.get(r.sweep_id) ?? []), r]);
  return [...by.entries()].map(([id, trials]) => {
    trials.sort((a, b) => (a.cluster.queued_at_ms || a.started_at_ms) - (b.cluster.queued_at_ms || b.started_at_ms));
    const params = [...new Set(trials.flatMap((t) => Object.keys(t.cluster.trial ?? {})))];
    return {
      id, name: trials[0].spec.name.split(' · ')[0], trials, params,
      done: trials.filter((t) => t.status === 'completed').length, failed: trials.filter((t) => t.status === 'failed').length,
      running: trials.filter((t) => t.status === 'running' || t.status === 'starting').length, queued: trials.filter((t) => t.status === 'queued').length,
      startedMs: Math.min(...trials.map((t) => t.cluster.queued_at_ms || t.started_at_ms)),
    };
  }).sort((a, b) => b.startedMs - a.startedMs);
}

function Spark({ values, color }: { values: number[]; color: string }) {
  if (values.length < 2) return <span className="text-[var(--v-faint)]">—</span>;
  const lo = Math.min(...values), hi = Math.max(...values), w = 80, h = 22;
  const pts = values.map((v, i) => `${(i / (values.length - 1)) * w},${h - 2 - ((v - lo) / (hi - lo || 1)) * (h - 4)}`).join(' ');
  return <svg width={w} height={h} className="block"><polyline points={pts} fill="none" stroke={color} strokeWidth="1.5" strokeLinejoin="round" /></svg>;
}

export function SweepsView({ runs, pods, canAct, onNewSweep, onCompare, onOpenRun }: {
  runs: Run[]; pods: Pod[]; canAct: (r: Run) => boolean;
  onNewSweep: () => void; onCompare: (sweepId: string) => void; onOpenRun: (runId: string) => void;
}) {
  const sweeps = useMemo(() => group(runs), [runs]);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [busy, setBusy] = useState<'stop' | 'delete' | null>(null);
  const [armed, setArmed] = useState<'stop' | 'delete' | null>(null);
  const [error, setError] = useState<string | null>(null);
  const s = sweeps.find((x) => x.id === selectedId) ?? sweeps[0] ?? null;
  const acc = (id: string) => podAccent(pods.find((p) => p.id === id));
  const [pickedMetric, setPickedMetric] = useState<string | null>(null);
  const metrics = s ? metricsOf(s.trials) : [];
  const metric = pickedMetric && metrics.includes(pickedMetric) ? pickedMetric : metrics[0] ?? null;
  const lowerIsBetter = lowerBetter(metric);
  // A crashed trial's last value isn't a result.
  const scored = s ? s.trials.filter((t) => t.status !== 'failed' && valueOf(t, metric) !== null) : [];
  const best = scored.reduce<Run | null>((b, t) => {
    if (!b) return t;
    const v = valueOf(t, metric)!, bv = valueOf(b, metric)!;
    return (lowerIsBetter ? v < bv : v > bv) ? t : b;
  }, null);
  const curves = useManyRunMetrics(s ? s.trials.slice(0, 30).map((t) => t.id) : []);
  const curveOf = (t: Run): number[] => {
    const sr = metric ? curves[t.id]?.series[metric] : undefined;
    if (sr) return sr.value;
    return t.cluster.metric && t.cluster.metric.name === metric ? t.cluster.metric.values : [];
  };

  const act = async (kind: 'stop' | 'delete') => {
    if (!s) return;
    if (armed !== kind) { setArmed(kind); setTimeout(() => setArmed((a) => (a === kind ? null : a)), 3000); return; }
    setArmed(null); setBusy(kind); setError(null);
    const targets = s.trials.filter((t) => canAct(t) && (kind === 'stop'
      ? (t.status === 'queued' || t.status === 'running' || t.status === 'starting') && !t.cancel_requested
      : t.status === 'completed' || t.status === 'failed' || t.status === 'cancelled'));
    const failed = (await Promise.allSettled(targets.map((t) => (kind === 'stop' ? cancelRun(t.id) : deleteRun(t.id))))).filter((x) => x.status === 'rejected').length;
    setBusy(null);
    if (failed) setError(`${failed} of ${targets.length} trials could not be ${kind === 'stop' ? 'stopped' : 'deleted'}.`);
  };

  if (!s) {
    return (
      <div className="panel flex-1 grid place-items-center text-center px-6">
        <div>
          <p className="text-[14px] font-medium">No sweeps yet</p>
          <p className="text-[12.5px] text-[var(--v-dim)] mt-1.5 max-w-[440px] leading-relaxed">A sweep is a New job with parameters: give it values like <span className="font-mono">lr = 1e-4, 3e-4</span> and the coordinator runs one trial per combination, each adding <span className="font-mono">--lr …</span> to the command.</p>
          <button type="button" className="btn btn-primary mt-4" onClick={onNewSweep}><Plus size={13} />New sweep</button>
        </div>
      </div>
    );
  }

  const total = s.trials.length, live = s.running + s.queued;
  return (
    <div className="flex-1 min-h-0 grid gap-3.5 lg:grid-cols-[280px_minmax(0,1fr)] overflow-y-auto lg:overflow-hidden no-scrollbar">
      <aside className="panel flex flex-col min-h-0 p-3">
        <div className="flex items-center px-1.5 pt-1 pb-2.5"><h2 className="text-[13px] font-medium">Sweeps</h2>
          <button type="button" className="btn !w-[30px] !h-[30px] !px-0 ml-auto" onClick={onNewSweep} title="New sweep" aria-label="New sweep"><Plus size={14} /></button></div>
        <div className="flex-1 min-h-0 overflow-y-auto no-scrollbar grid content-start auto-rows-max gap-1">
          {sweeps.map((x) => (
            <button key={x.id} type="button" onClick={() => { setSelectedId(x.id); setArmed(null); setError(null); }}
                    className={`text-left rounded-2xl px-3 py-2.5 transition-colors ${x.id === s.id ? 'bg-gradient-to-br from-oracle-accent/[0.13] to-oracle-accent/[0.05]' : 'hover:bg-white/[0.025]'}`}>
              <div className="flex items-center gap-2"><span className="text-[13px] font-medium truncate flex-1">{x.name}</span>
                {x.running + x.queued > 0 && <span className="w-1.5 h-1.5 rounded-full bg-oracle-accent animate-pulse" />}</div>
              <div className="text-[11px] text-[var(--v-dim)] mt-0.5 flex gap-2">
                <span>{x.done}/{x.trials.length} done{x.failed ? ` · ${x.failed} failed` : ''}</span>
                <span className="ml-auto">{formatAgo(x.startedMs)}</span></div>
              <div className="slash-bar !h-1 mt-1.5"><i style={{ width: `${(x.done / x.trials.length) * 100}%` }} /></div>
            </button>
          ))}
        </div>
      </aside>

      <main className="grid content-start auto-rows-max gap-3.5 min-h-0 overflow-y-auto no-scrollbar">
        <div className="panel px-5 py-4 flex items-start gap-4 flex-wrap">
          <div className="min-w-0 flex-1">
            <h1 className="text-[20px] font-medium tracking-tight truncate">{s.name}</h1>
            <p className="text-[12px] text-[var(--v-dim)] mt-1">
              {total} trials · {s.params.length ? s.params.join(' × ') : 'no parameters'} · {s.done} done{s.failed ? ` · ${s.failed} failed` : ''}{s.running ? ` · ${s.running} running` : ''}{s.queued ? ` · ${s.queued} waiting` : ''} · started {formatAgo(s.startedMs)}
            </p>
            <div className="slash-bar mt-3 max-w-[420px]"><i style={{ width: `${(s.done / total) * 100}%` }} /></div>
          </div>
          <div className="flex gap-2 flex-wrap">
            <button type="button" className="btn" onClick={() => onCompare(s.id)}><GitCompareArrows size={13} />Compare</button>
            {live > 0 && <button type="button" className={`btn ${armed === 'stop' ? '!bg-rose-500/30 animate-pulse' : 'btn-danger'}`} disabled={busy !== null} onClick={() => act('stop')}>
              {busy === 'stop' ? <Loader2 size={12} className="animate-spin" /> : <Square size={12} />}{armed === 'stop' ? `Stop ${live}?` : 'Stop the rest'}</button>}
            {live === 0 && <button type="button" className={`btn ${armed === 'delete' ? '!bg-rose-500/30 animate-pulse' : 'btn-ghost'}`} disabled={busy !== null} onClick={() => act('delete')}>
              {busy === 'delete' ? <Loader2 size={12} className="animate-spin" /> : <Trash2 size={12} />}{armed === 'delete' ? `Delete ${total}?` : 'Delete'}</button>}
          </div>
          {error && <p className="w-full text-[11.5px] text-[var(--v-err)]">{error}</p>}
        </div>

        {best && (
          <div className="panel px-5 py-4 flex items-center gap-4 flex-wrap" style={{ background: 'linear-gradient(160deg, rgba(143,216,181,.08), rgba(143,216,181,.02))' }}>
            <Trophy size={18} className="text-[var(--v-ok)]" />
            <div className="min-w-0">
              <div className="caps">Best so far · {lowerIsBetter ? 'lowest' : 'highest'} {metric}</div>
              <div className="text-[15px] font-medium mt-0.5 font-mono">{Object.entries(best.cluster.trial ?? {}).map(([k, v]) => `${k}=${v}`).join('  ') || best.spec.name}</div>
            </div>
            <div className="ml-auto text-right"><div className="text-[24px] font-light tracking-tight">{fmtMetric(valueOf(best, metric))}</div>
              <button type="button" className="text-[11.5px] text-oracle-accent hover:underline" onClick={() => onOpenRun(best.id)}>Open the run</button></div>
          </div>
        )}

        {metrics.length > 0 && (
          <div className="flex items-center gap-2 px-1 text-[11.5px] text-[var(--v-dim)]">
            Judge trials by
            <select value={metric ?? ''} onChange={(e) => setPickedMetric(e.target.value)} className="bg-white/[0.03] rounded-full h-[28px] px-2.5 text-oracle-text font-mono outline-none">
              {metrics.map((m) => <option key={m} value={m}>{m}</option>)}
            </select>
            <span>{lowerIsBetter ? 'lower is better' : 'higher is better'}</span>
          </div>
        )}
        {metric && s.params.length > 0 && (
          <SweepAnalysis metric={metric} lowerIsBetter={lowerIsBetter} params={s.params}
                         trials={s.trials.map((t) => ({ id: t.id, params: t.cluster.trial ?? {}, value: t.status === 'failed' ? null : valueOf(t, metric) }))} />
        )}

        <div className="panel overflow-x-auto no-scrollbar">
          <table className="w-full text-[12px]">
            <thead><tr className="text-left text-[var(--v-dim)] text-[11px]">
              <th className="font-medium px-4 py-3">Trial</th>
              {s.params.map((p) => <th key={p} className="font-medium px-3 py-3 font-mono whitespace-nowrap">{p}</th>)}
              <th className="font-medium px-3 py-3">{metric ?? 'Metric'}</th><th className="font-medium px-3 py-3">Curve</th>
              <th className="font-medium px-3 py-3">Node</th><th className="font-medium px-3 py-3">Time</th></tr></thead>
            <tbody>
              {s.trials.map((t, i) => {
                const st = RUN_STATUS[t.status], a = acc(t.pod_id), isBest = best?.id === t.id, prog = t.cluster.progress;
                return (
                  <tr key={t.id} className={`border-t border-white/[0.04] cursor-pointer hover:bg-white/[0.02] ${isBest ? 'bg-[rgba(143,216,181,.05)]' : ''}`} onClick={() => onOpenRun(t.id)}>
                    <td className="px-4 py-2.5 whitespace-nowrap"><span className="inline-flex items-center gap-2"><span className={`w-2 h-2 rounded-full ${st.dot}`} /><span className={st.text}>{i + 1}</span>
                      {(t.status === 'running' || t.status === 'starting') && prog != null && <span className="font-mono text-[10.5px] text-[var(--v-dim)]">{Math.round(prog * 100)}%</span>}</span></td>
                    {s.params.map((p) => <td key={p} className="px-3 py-2.5 font-mono whitespace-nowrap">{t.cluster.trial?.[p] ?? '—'}</td>)}
                    <td className={`px-3 py-2.5 font-mono whitespace-nowrap ${isBest ? 'text-[var(--v-ok)] font-medium' : ''}`}>{fmtMetric(valueOf(t, metric))}</td>
                    <td className="px-3 py-1.5"><Spark values={curveOf(t)} color={isBest ? '#8fd8b5' : a.ink} /></td>
                    <td className="px-3 py-2.5 whitespace-nowrap">{t.pod_id === 'queue' ? <span className="text-[var(--v-dim)]">waiting</span> : <span style={{ color: a.ink }}>{t.pod_id}</span>}</td>
                    <td className="px-3 py-2.5 whitespace-nowrap text-[var(--v-dim)]">{t.status === 'queued' ? '—' : formatRuntime(t)}</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      </main>
    </div>
  );
}
