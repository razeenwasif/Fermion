import { useState } from 'react';
import { PanelRight } from 'lucide-react';
import { formatRuntime, runProgress } from '../../lib/runs';
import type { Run } from '../../lib/runs';
import { formatDuration } from '../../lib/format';
import { RunActions } from './RunActions';
import { LogTail } from './LogTail';
import { RUN_STATUS, isInFlight } from './runStatus';
import { ZoomChart } from '../tracking/MetricChart';
import { fmtValue, isSystem, useRunSeries } from '../../lib/tracking';
import { THEME_COLORS } from '../../lib/site';

// The selected run, docked under the Mission timeline: a metric chart, the
// log and what the job asked for, as three cards sharing one 250px band,
// so no card outgrows the others.

const Tile = ({ k, v, title, wide }: { k: string; v: React.ReactNode; title?: string; wide?: boolean }) => (
  <div className={`rounded-lg bg-[var(--v-s2)] px-2.5 py-2 min-w-0 ${wide ? 'col-span-2' : ''}`} title={title}>
    <dt className="text-[11px] text-[var(--v-faint)]">{k}</dt>
    <dd className="text-[12.5px] font-mono truncate">{v ?? '—'}</dd>
  </div>
);

/** A run's metrics in the drawer: one chart, any metric (the full set is in the Runs workbench). */
const DrawerChart = ({ run }: { run: Run }) => {
  const { series } = useRunSeries(run, isInFlight(run));
  const names = Object.keys(series).filter((n) => !isSystem(n)).sort((a, b) => Number(!/loss/i.test(a)) - Number(!/loss/i.test(b)) || a.localeCompare(b));
  const [picked, setPicked] = useState<string | null>(null);
  const name = picked && series[picked] ? picked : names[0];
  if (!name) {
    return <div className="h-full flex items-center justify-center text-[12px] text-[var(--v-dim)]">
      {isInFlight(run) ? 'Waiting for the first logged step…' : 'This run logged no metrics.'}</div>;
  }
  const s = series[name];
  return (
    <div className="h-full flex flex-col">
      <div className="flex items-center gap-2 px-2 text-[11px] font-mono text-[var(--v-dim)]">
        <select value={name} onChange={(e) => setPicked(e.target.value)} className="bg-transparent text-oracle-text outline-none max-w-[60%] truncate rounded">
          {names.map((n) => <option key={n} value={n}>{n}</option>)}
        </select>
        <span className="ml-auto text-oracle-text">{fmtValue(s.value[s.value.length - 1])}</span>
      </div>
      <div className="flex-1 min-h-0"><ZoomChart key={`${run.id}|${name}`} lines={[{ key: 'v', label: name, color: THEME_COLORS.accent, series: s, runId: run.id, metric: name }]} height={150} /></div>
    </div>
  );
};

export const RunDrawer = ({ run, canCancel, onRegister, onOpen, stale = false }: { run: Run; canCancel: boolean; onRegister: (run: Run) => void; onOpen: () => void; stale?: boolean }) => {
  const st = RUN_STATUS[run.status];
  const p = runProgress(run);
  const c = run.cluster;

  return (
    <div className="h-[250px] grid grid-cols-[1.45fr_0.9fr_1fr] gap-3">
      {/* Run + metrics */}
      <section className="panel flex flex-col min-w-0 min-h-0 px-4 pt-3.5 pb-2">
        <div className="flex items-start gap-3">
          <span className={`mt-[7px] w-2 h-2 rounded-full flex-none ${st.dot}`} />
          <div className="min-w-0 flex-1">
            <h2 className="text-[14px] font-semibold tracking-[-0.01em] truncate">{run.spec.name}</h2>
            <p className="text-[11px] font-mono text-[var(--v-dim)] truncate">
              {run.id} · {run.pod_id} · <span className={st.text}>{st.label.toLowerCase()}</span> · {formatRuntime(run)}
            </p>
          </div>
          <div className="flex items-start gap-1.5 flex-none">
            <button onClick={onOpen} className="btn" title="Open this run in the Runs workbench"><PanelRight size={13} />Open</button>
            <RunActions run={run} canCancel={canCancel} stale={stale} onRegister={run.status === 'completed' ? onRegister : undefined} />
          </div>
        </div>
        {(p.frac !== null || c.progress_label) && (
          <div className="flex items-center gap-5 mt-2.5 text-[11px] font-mono text-[var(--v-dim)]">
            {c.progress_label && <span className="truncate">{c.progress_label}</span>}
            {p.etaMs !== null && <span>ETA <b className="text-oracle-accent font-medium">{formatDuration(p.etaMs)}</b></span>}
            {p.frac !== null && <div className="slash-bar flex-1 max-w-[160px]"><i style={{ width: `${p.frac * 100}%` }} /></div>}
          </div>
        )}
        <div className="flex-1 min-h-0 mt-1 -mx-2"><DrawerChart run={run} /></div>
      </section>

      <LogTail run={run} />

      {/* What it asked for */}
      <section className="panel flex flex-col min-w-0 min-h-0 px-4 pt-3.5 pb-3.5">
        <h5 className="flex items-center text-[13px] font-semibold mb-3">
          Configuration
          <span className="ml-auto text-[11px] font-normal text-[var(--v-dim)] font-mono truncate max-w-[55%]">{c.project_name}</span>
        </h5>
        <dl className="grid grid-cols-2 gap-2 overflow-y-auto no-scrollbar content-start">
          <Tile k="Kind" v={c.kind} />
          <Tile k="Accelerator" v={c.accelerator} />
          <Tile k="GPU memory" v={c.gpu_memory_gb ? `${c.gpu_memory_gb} GB` : null} />
          <Tile k="CPUs" v={c.cpus} />
          <Tile k="Time limit" v={c.time_limit_hours ? `${c.time_limit_hours} h` : null} />
          {run.sweep_id && <Tile k="Sweep" v={run.sweep_id} />}
          {Object.entries(c.trial ?? {}).map(([k, v]) => <Tile key={k} k={k} v={v} />)}
          {run.command && <Tile k="Command" v={run.command} title={run.command} wide />}
        </dl>
      </section>
    </div>
  );
};
