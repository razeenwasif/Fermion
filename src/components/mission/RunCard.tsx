import { LineChart, Line, XAxis, YAxis, ResponsiveContainer } from 'recharts';
import { formatRuntime, runProgress } from '../../lib/runs';
import type { Run } from '../../lib/runs';
import { formatDuration } from '../../lib/format';
import { THEME_COLORS } from '../../lib/site';
import { RunActions } from './RunActions';
import { RUN_STATUS } from './runStatus';
import { fmtValue } from '../../lib/tracking';

// Stacked run card — the Mission view on narrow screens, where the
// timeline has no room. Same data and actions as the timeline drawer.

const Chip = ({ children, tone = 'muted', title }: { children: React.ReactNode; tone?: 'muted' | 'warn' | 'err'; title?: string }) => (
  <span
    title={title}
    className={`h-[22px] px-2.5 inline-flex items-center rounded-full text-[10.5px] font-medium ${
      tone === 'err' ? 'text-[var(--v-err)] bg-[var(--v-err)]/[0.08]'
        : tone === 'warn' ? 'text-[var(--v-warn)] bg-[var(--v-warn)]/[0.08]'
        : 'text-oracle-muted bg-white/[0.04]'
    }`}
  >
    {children}
  </span>
);

export const RunCard = ({ run, canCancel, onRegister }: { run: Run; canCancel: boolean; onRegister?: (run: Run) => void }) => {
  const st = RUN_STATUS[run.status];
  const prog = runProgress(run);
  const c = run.cluster;
  // The metric the job reports with DUET_METRIC (or fermion_track's first), as a sparkline.
  const series = (c.metric?.values ?? []).map((v, i) => ({ step: i + 1, v }));
  const last = series.length ? series[series.length - 1].v : null;

  return (
    <article className="panel flex-none p-[18px] flex flex-col gap-3.5">
      <div className="flex items-start gap-3">
        <span className={`mt-1.5 w-2 h-2 rounded-full flex-none ${st.dot}`} />
        <div className="flex-1 min-w-0">
          <div className="flex items-center gap-1.5 flex-wrap">
            <h3 className="text-[14px] font-medium truncate mr-1">{run.spec.name}</h3>
            <Chip>{st.label}</Chip>
            {run.cancel_requested && (run.status === 'running' || run.status === 'starting') && <Chip tone="warn">cancelling</Chip>}
          </div>
          <p className="text-[11.5px] text-[var(--v-dim)] mt-1 truncate font-mono">
            {run.pod_id} · {c.kind} · {formatRuntime(run)}
          </p>
        </div>
      </div>

      <div className="grid grid-cols-3 gap-3">
        {[
          ['Node', run.pod_id === 'queue' ? '—' : run.pod_id],
          [c.metric?.name ?? 'Metric', last !== null ? fmtValue(last) : '—'],
          ['GPU', c.gpu_memory_gb ? `${c.gpu_memory_gb} GB` : '—'],
        ].map(([k, v]) => (
          <div key={k} className="min-w-0">
            <p className="caps truncate">{k}</p>
            <p className="text-[15px] font-mono tabular-nums mt-0.5">{v}</p>
          </div>
        ))}
      </div>

      {prog.frac !== null && (
        <div className="flex items-center gap-3">
          <div className="slash-bar flex-1"><i style={{ width: `${prog.frac * 100}%` }} /></div>
          <span className="text-[11px] font-mono text-[var(--v-dim)] tabular-nums">
            {Math.round(prog.frac * 100)}%{prog.etaMs !== null && ` · ${formatDuration(prog.etaMs)} left`}
          </span>
        </div>
      )}

      {series.length > 1 && (
        <div className="h-14">
          <ResponsiveContainer width="100%" height="100%">
            <LineChart data={series} margin={{ top: 4, right: 0, bottom: 0, left: 0 }}>
              <Line type="monotone" dataKey="v" stroke={THEME_COLORS.accent} strokeWidth={1.5} dot={false} isAnimationActive={false} />
              <XAxis dataKey="step" hide />
              <YAxis hide domain={['dataMin', 'dataMax']} />
            </LineChart>
          </ResponsiveContainer>
        </div>
      )}

      <div className="flex justify-end">
        <RunActions run={run} canCancel={canCancel} onRegister={onRegister} />
      </div>
    </article>
  );
};
