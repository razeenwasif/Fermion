// Compare: two to ten runs side by side, wandb-style. Every metric they logged is overlaid in
// its own chart (grouped by prefix, as in a run's workspace), then the config diff puts the
// values that differ first, and the summary table lines up their results.

import { useEffect, useMemo, useState } from 'react';
import { GitCompareArrows, Search, X } from 'lucide-react';
import type { Run } from '../lib/runs';
import { formatRuntime } from '../lib/runs';
import { fmtValue, groupOf, isSystem, useManyRunMetrics, type Series } from '../lib/tracking';
import { formatAgo } from '../lib/format';
import { ZoomChart } from './tracking/MetricChart';
import { RUN_STATUS } from './mission/runStatus';

interface CompareProps {
  runs: Run[];
  /** Pre-select a sweep's trials once (from the Sweeps tab), then call onPreselectConsumed. */
  preselectSweepId?: string | null;
  /** Pre-select these runs once (from the Runs table). */
  preselectIds?: string[] | null;
  onPreselectConsumed?: () => void;
}

const MAX = 10;
const RUN_COLORS = ['#B4C6E6', '#E9A15B', '#A99AF5', '#6FD3C1', '#EE8FA8', '#E5C85F', '#7DB7EE', '#F08A6E', '#7FC98F', '#D49BE8'];

const show = (v: unknown) => (v === null || v === undefined ? '—' : typeof v === 'number' ? fmtValue(v) : typeof v === 'object' ? JSON.stringify(v) : String(v));
const readSmoothing = () => { try { return Number(localStorage.getItem('nexus.smoothing') ?? 0) || 0; } catch { return 0; } };

export const Compare = ({ runs, preselectSweepId, preselectIds, onPreselectConsumed }: CompareProps) => {
  const pickable = useMemo(() => runs.filter((r) => r.cluster.kind === 'job'), [runs]);
  const [ids, setIds] = useState<string[]>([]);
  const [query, setQuery] = useState('');
  const [metricQuery, setMetricQuery] = useState('');
  const [smoothing, setSmoothingState] = useState(readSmoothing);
  const [onlyDiff, setOnlyDiff] = useState(true);
  const setSmoothing = (v: number) => { setSmoothingState(v); try { localStorage.setItem('nexus.smoothing', String(v)); } catch { /* blocked */ } };

  // Hand-offs from the Sweeps tab and the Runs table, consumed once.
  useEffect(() => {
    if (!preselectSweepId && !preselectIds?.length) return;
    const next = preselectIds?.length ? preselectIds : pickable.filter((r) => r.sweep_id === preselectSweepId).map((r) => r.id);
    const t = setTimeout(() => { if (next.length) setIds(next.slice(0, MAX)); onPreselectConsumed?.(); }, 0);
    return () => clearTimeout(t);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [preselectSweepId, preselectIds]);

  const selected = ids.map((id) => pickable.find((r) => r.id === id)).filter((r): r is Run => !!r);
  const color = (id: string) => RUN_COLORS[ids.indexOf(id) % RUN_COLORS.length];
  const toggle = (id: string) => setIds((prev) => (prev.includes(id) ? prev.filter((x) => x !== id) : prev.length >= MAX ? prev : [...prev, id]));
  const metrics = useManyRunMetrics(selected.map((r) => r.id));

  const seriesOf = (r: Run): Record<string, Series> => {
    const m = metrics[r.id];
    if (m && Object.keys(m.series).length) return m.series;
    const dm = r.cluster.metric;
    return dm && dm.values.length ? { [dm.name]: { step: dm.values.map((_, i) => i), value: dm.values } } : {};
  };

  const groups = (() => {
    const q = metricQuery.trim().toLowerCase();
    const names = new Set<string>();
    for (const r of selected) for (const n of Object.keys(seriesOf(r))) if (!q || n.toLowerCase().includes(q)) names.add(n);
    const by = new Map<string, string[]>();
    for (const n of [...names].sort()) by.set(groupOf(n), [...(by.get(groupOf(n)) ?? []), n]);
    return [...by.entries()].sort(([a], [b]) => (a === 'System' ? 1 : b === 'System' ? -1 : a.localeCompare(b)));
  })();

  const configOf = (r: Run) => ({ ...(r.cluster.trial ?? {}), ...r.cluster.config });
  const configKeys = [...new Set(selected.flatMap((r) => Object.keys(configOf(r))))].sort();
  const differs = (k: string) => new Set(selected.map((r) => show(configOf(r)[k]))).size > 1;
  const shownConfig = onlyDiff ? configKeys.filter(differs) : configKeys;
  const summaryKeys = [...new Set(selected.flatMap((r) => Object.keys(r.cluster.summary)))].filter((k) => !isSystem(k)).sort();
  // The best value of each summary metric across the selected runs (lowest for loss-like names).
  const best = (k: string) => {
    const vals = selected.map((r) => r.cluster.summary[k]).filter((v): v is number => typeof v === 'number' && Number.isFinite(v));
    if (vals.length < 2) return null;
    return /loss|err|perplex|mse|mae/i.test(k) ? Math.min(...vals) : Math.max(...vals);
  };

  const q = query.trim().toLowerCase();
  const list = pickable.filter((r) => !q || [r.spec.name, r.id, r.pod_id, r.sweep_id ?? '', ...(r.cluster.tracked?.tags ?? []), r.cluster.tracked?.project ?? '']
    .some((x) => x.toLowerCase().includes(q)));

  return (
    <div className="flex-1 min-h-0 grid gap-3.5 lg:grid-cols-[300px_minmax(0,1fr)] overflow-y-auto lg:overflow-hidden no-scrollbar">
      <aside className="panel flex flex-col min-h-0 p-3">
        <div className="flex items-center gap-2 px-1.5 pt-1 pb-2.5">
          <GitCompareArrows size={14} className="text-oracle-accent" />
          <h2 className="text-[13px] font-medium">Compare</h2>
          <span className="ml-auto text-[11px] text-[var(--v-dim)]">{ids.length}/{MAX}</span>
          {ids.length > 0 && <button type="button" className="text-[11px] text-oracle-accent hover:underline" onClick={() => setIds([])}>Clear</button>}
        </div>
        <label className="flex items-center gap-1.5 h-[30px] px-2.5 mx-1 mb-2 rounded-full bg-white/[0.03] text-[12px]">
          <Search size={12} className="text-[var(--v-dim)]" />
          <input value={query} onChange={(e) => setQuery(e.target.value)} placeholder="Name, node, sweep, tag" className="bg-transparent outline-none flex-1 min-w-0" />
        </label>
        <div className="flex-1 min-h-0 overflow-y-auto no-scrollbar grid content-start auto-rows-max gap-0.5">
          {list.map((r) => {
            const on = ids.includes(r.id), st = RUN_STATUS[r.status];
            return (
              <button key={r.id} type="button" onClick={() => toggle(r.id)} disabled={!on && ids.length >= MAX}
                      className={`text-left rounded-2xl px-3 py-2 transition-colors disabled:opacity-40 ${on ? 'bg-white/[0.05]' : 'hover:bg-white/[0.025]'}`}>
                <div className="flex items-center gap-2">
                  <span className="w-2.5 h-2.5 rounded-[4px] flex-none" style={on ? { background: color(r.id) } : { boxShadow: 'inset 0 0 0 1.5px var(--v-faint)' }} />
                  <span className="text-[12.5px] font-medium truncate flex-1">{r.spec.name}</span>
                  <span className={`w-1.5 h-1.5 rounded-full ${st.dot}`} />
                </div>
                <div className="text-[11px] text-[var(--v-dim)] pl-[18px] mt-0.5 truncate">
                  {r.pod_id}{r.sweep_id ? ` · ${r.sweep_id.slice(0, 8)}` : ''} · {formatAgo(r.finished_at_ms ?? r.started_at_ms)}
                </div>
              </button>
            );
          })}
          {list.length === 0 && <p className="px-3 py-6 text-[12px] text-[var(--v-dim)]">No cluster runs match.</p>}
        </div>
      </aside>

      <main className="grid content-start auto-rows-max gap-3.5 min-h-0 overflow-y-auto no-scrollbar">
        {selected.length < 2 ? (
          <div className="panel px-6 py-10 text-center">
            <p className="text-[14px] font-medium">Pick two or more runs</p>
            <p className="text-[12.5px] text-[var(--v-dim)] mt-1.5">Their metrics are overlaid here, followed by what differs in their config and how their results line up.</p>
          </div>
        ) : <>
          <div className="panel flex items-center gap-2 px-[18px] py-3 flex-wrap">
            {selected.map((r) => (
              <span key={r.id} className="h-[26px] pl-2.5 pr-1.5 rounded-full inline-flex items-center gap-1.5 text-[11.5px] bg-white/[0.04]">
                <span className="w-2 h-2 rounded-full" style={{ background: color(r.id) }} />
                <span className="max-w-[180px] truncate">{r.spec.name}</span>
                <button type="button" aria-label={`Remove ${r.spec.name}`} onClick={() => toggle(r.id)} className="text-[var(--v-dim)] hover:text-oracle-text"><X size={12} /></button>
              </span>
            ))}
            <label className="ml-auto flex items-center gap-2 text-[11.5px] text-[var(--v-dim)]">
              Smoothing
              <input type="range" min={0} max={0.99} step={0.01} value={smoothing} onChange={(e) => setSmoothing(Number(e.target.value))} className="w-24" />
              <span className="font-mono w-8 text-right">{smoothing.toFixed(2)}</span>
            </label>
            <label className="flex items-center gap-1.5 h-[28px] px-2.5 rounded-full bg-white/[0.03] text-[12px]">
              <Search size={12} className="text-[var(--v-dim)]" />
              <input value={metricQuery} onChange={(e) => setMetricQuery(e.target.value)} placeholder="Filter metrics" className="bg-transparent outline-none w-28" />
            </label>
          </div>

          {groups.map(([group, names]) => (
            <section key={group}>
              <div className="caps px-1 pb-2">{group} · {names.length}</div>
              <div className="grid gap-3.5 grid-cols-1 xl:grid-cols-2">
                {names.map((n) => {
                  const lines = selected.flatMap((r) => { const s = seriesOf(r)[n]; return s ? [{ key: r.id, label: r.spec.name, color: color(r.id), series: s, runId: r.id, metric: n }] : []; });
                  return (
                    <div key={n} className="panel px-3 pt-3 pb-2 min-w-0">
                      <div className="flex items-baseline gap-2 px-1.5 pb-1">
                        <span className="text-[12.5px] font-medium truncate" title={n}>{n}</span>
                        <span className="ml-auto text-[11px] text-[var(--v-dim)]">{lines.length} of {selected.length} runs</span>
                      </div>
                      <ZoomChart lines={lines} smoothing={isSystem(n) ? 0 : smoothing} seconds={isSystem(n)} height={190} />
                    </div>
                  );
                })}
              </div>
            </section>
          ))}

          <div className="panel overflow-x-auto no-scrollbar">
            <div className="flex items-center gap-3 px-4 pt-3.5 pb-2">
              <h4 className="text-[13px] font-medium">Config</h4>
              <span className="text-[11.5px] text-[var(--v-dim)]">{configKeys.filter(differs).length} of {configKeys.length} differ</span>
              <label className="ml-auto flex items-center gap-1.5 text-[11.5px] text-[var(--v-dim)]">
                <input type="checkbox" checked={onlyDiff} onChange={(e) => setOnlyDiff(e.target.checked)} />Only what differs
              </label>
            </div>
            <Table runs={selected} color={color} rows={[
              ...shownConfig.map((k) => ({ key: k, cells: selected.map((r) => show(configOf(r)[k])), hot: differs(k) })),
              { key: 'node', cells: selected.map((r) => r.pod_id), hot: false },
              { key: 'runtime', cells: selected.map((r) => formatRuntime(r)), hot: false },
            ]} />
          </div>

          {summaryKeys.length > 0 && (
            <div className="panel overflow-x-auto no-scrollbar">
              <h4 className="text-[13px] font-medium px-4 pt-3.5 pb-2">Summary</h4>
              <Table runs={selected} color={color} rows={summaryKeys.map((k) => {
                const b = best(k);
                return { key: k, cells: selected.map((r) => show(r.cluster.summary[k])), best: selected.map((r) => b !== null && r.cluster.summary[k] === b) };
              })} />
            </div>
          )}
        </>}
      </main>
    </div>
  );
};

function Table({ runs, color, rows }: {
  runs: Run[]; color: (id: string) => string;
  rows: { key: string; cells: string[]; hot?: boolean; best?: boolean[] }[];
}) {
  return (
    <table className="w-full text-[12px]">
      <thead><tr className="text-left text-[11px] text-[var(--v-dim)]">
        <th className="font-medium px-4 py-2" />
        {runs.map((r) => <th key={r.id} className="font-medium px-3 py-2 whitespace-nowrap">
          <span className="inline-flex items-center gap-1.5"><span className="w-2 h-2 rounded-full" style={{ background: color(r.id) }} /><span className="max-w-[140px] truncate">{r.spec.name}</span></span></th>)}
      </tr></thead>
      <tbody>
        {rows.map((row) => (
          <tr key={row.key} className={`border-t border-white/[0.04] ${row.hot ? 'bg-oracle-accent/[0.05]' : ''}`}>
            <td className="px-4 py-2 font-mono text-[var(--v-dim)] whitespace-nowrap">{row.key}</td>
            {row.cells.map((c, i) => <td key={i} className={`px-3 py-2 font-mono whitespace-nowrap ${row.best?.[i] ? 'text-[var(--v-ok)] font-medium' : ''}`}>{c}</td>)}
          </tr>
        ))}
      </tbody>
    </table>
  );
}
