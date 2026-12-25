// A run's charts, wandb-style: every tracked metric in its own panel, grouped by its prefix
// ("train/loss" → train), system metrics last, with a search box and smoothing shared by all.

import { useMemo, useState } from 'react';
import { Activity, Search } from 'lucide-react';
import type { Run } from '../../lib/runs';
import { fmtValue, groupOf, isSystem, useRunSeries } from '../../lib/tracking';
import { THEME_COLORS } from '../../lib/site';
import { formatAgo } from '../../lib/format';
import { ZoomChart } from './MetricChart';
import { MediaPanel } from './MediaPanel';

const SYSTEM_LABELS: Record<string, string> = {
  'system/gpu': 'GPU load', 'system/cpu': 'CPU load', 'system/gpu_memory_gb': 'GPU memory · GB',
  'system/ram_gb': 'RAM · GB', 'system/gpu_temp_c': 'GPU temperature · °C', 'system/gpu_power_w': 'GPU power · W',
};

const readSmoothing = () => { try { return Number(localStorage.getItem('nexus.smoothing') ?? 0) || 0; } catch { return 0; } };

const labelOf = (name: string) => SYSTEM_LABELS[name] ?? (name.includes('/') ? name.slice(name.lastIndexOf('/') + 1) : name);

export function RunWorkspace({ run, live, systemColor, compact = false }: {
  run: Run; live: boolean; systemColor?: string; compact?: boolean;
}) {
  const { series, metrics, loading } = useRunSeries(run, live);
  const [query, setQuery] = useState('');
  const [smoothing, setSmoothingState] = useState(readSmoothing);
  const setSmoothing = (v: number) => { setSmoothingState(v); try { localStorage.setItem('nexus.smoothing', String(v)); } catch { /* blocked */ } };

  const groups = useMemo(() => {
    const q = query.trim().toLowerCase();
    const names = Object.keys(series).filter((n) => !q || n.toLowerCase().includes(q)).sort();
    const by = new Map<string, string[]>();
    for (const n of names) by.set(groupOf(n), [...(by.get(groupOf(n)) ?? []), n]);
    return [...by.entries()].sort(([a], [b]) => (a === 'System' ? 1 : b === 'System' ? -1 : a === 'Charts' ? -1 : b === 'Charts' ? 1 : a.localeCompare(b)));
  }, [series, query]);

  const total = Object.keys(series).length;
  const media = Object.entries(metrics?.media ?? {}).filter(([k]) => !query.trim() || k.toLowerCase().includes(query.trim().toLowerCase()));
  if (!total && !media.length) {
    return (
      <div className="panel p-4">
        <div className="flex items-center gap-2"><Activity size={14} className="text-[var(--v-dim)]" /><h4 className="text-[13px] font-semibold">Charts</h4></div>
        {loading ? <p className="text-[12px] text-[var(--v-dim)] mt-2">Loading…</p> : (
          <div className="text-[12px] text-[var(--v-dim)] mt-2 leading-relaxed">
            <p>{run.status === 'queued' || run.status === 'starting' ? 'Nothing logged yet.' : 'This run logged no metrics.'} Log them from the job with fermion_track, which every cluster job can import:</p>
            <pre className="sunk mt-2.5 rounded-lg px-3.5 py-3 text-[11px] font-mono text-oracle-muted whitespace-pre leading-relaxed overflow-x-auto">{`import fermion_track as wandb     # wandb's API, free
wandb.init(config={"lr": 3e-4})
wandb.log({"train/loss": loss}, step=step)`}</pre>
          </div>
        )}
      </div>
    );
  }

  return (
    <div className="flex flex-col gap-3">
      <div className="panel flex items-center gap-3 pl-4 pr-2.5 py-2.5 flex-wrap">
        <h4 className="text-[13px] font-semibold">Charts</h4>
        <span className="text-[11.5px] text-[var(--v-dim)]">
          {total} metric{total === 1 ? '' : 's'}{media.length ? ` · ${media.length} image key${media.length === 1 ? '' : 's'}` : ''}{metrics?.updatedMs ? ` · updated ${formatAgo(metrics.updatedMs)}` : ''}{live && metrics && !metrics.done ? ' · live' : ''}
        </span>
        <label className="ml-auto flex items-center gap-2 text-[11.5px] text-[var(--v-dim)]" title="Exponential moving average, as in wandb">
          Smoothing
          <input type="range" min={0} max={0.99} step={0.01} value={smoothing} onChange={(e) => setSmoothing(Number(e.target.value))} className="w-16" />
          <span className="font-mono w-8 text-right">{smoothing.toFixed(2)}</span>
        </label>
        <label className="search">
          <Search size={12} className="flex-none" />
          <input value={query} onChange={(e) => setQuery(e.target.value)} placeholder="Filter metrics" className="!w-24 !flex-none" />
        </label>
      </div>
      {[...groups.filter(([g]) => g !== 'System'), ...(media.length ? [['Media', []] as [string, string[]]] : []), ...groups.filter(([g]) => g === 'System')].map(([group, names]) => group === 'Media' ? (
        <section key="media">
          <div className="px-1 pt-1 pb-2 text-[13px] font-semibold">Media <span className="font-normal text-[var(--v-faint)]">{media.length}</span></div>
          <div className="grid gap-3 grid-cols-1 xl:grid-cols-2">
            {media.map(([key, items]) => <MediaPanel key={key} jobId={run.id} mediaKey={key} items={items} />)}
          </div>
        </section>
      ) : (
        <section key={group}>
          <div className="px-1 pt-1 pb-2 text-[13px] font-semibold">{group} <span className="font-normal text-[var(--v-faint)]">{names.length}</span></div>
          <div className={`grid gap-3 ${compact ? 'grid-cols-1' : 'grid-cols-1 xl:grid-cols-2'}`}>
            {names.map((n) => {
              const s = series[n], sys = isSystem(n);
              const last = s.value.length ? s.value[s.value.length - 1] : NaN;
              const pct = sys && (n === 'system/gpu' || n === 'system/cpu');
              const shown = pct ? { ...s, value: s.value.map((v) => v * 100), min: s.min?.map((v) => v * 100), max: s.max?.map((v) => v * 100) } : s;
              return (
                <div key={n} className="panel px-3 pt-3 pb-2 min-w-0">
                  <div className="flex items-baseline gap-2 px-1.5 pb-1">
                    <span className="text-[12.5px] font-medium truncate" title={n}>{labelOf(n)}</span>
                    <span className="ml-auto font-mono text-[11.5px] text-oracle-muted">{pct ? `${(last * 100).toFixed(0)}%` : fmtValue(last)}</span>
                  </div>
                  <ZoomChart key={`${run.id}|${n}`} lines={[{ key: 'v', label: labelOf(n), color: sys ? (systemColor ?? THEME_COLORS.accent) : THEME_COLORS.accent, series: shown, runId: run.id, metric: n, factor: pct ? 100 : 1 }]}
                             smoothing={sys ? 0 : smoothing} seconds={sys} height={compact ? 150 : 170} />
                </div>
              );
            })}
          </div>
        </section>
      ))}
    </div>
  );
}
