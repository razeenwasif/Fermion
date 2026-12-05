import { useMemo, useState } from 'react';
import { Check, ChevronRight, Copy, GitCompareArrows, ListChecks, Loader2, Plus, Trash2 } from 'lucide-react';
import type { Pod } from '../../lib/fleet';
import { deleteRun, formatRuntime, runProgress } from '../../lib/runs';
import type { Run } from '../../lib/runs';
import type { ConsoleEvent } from '../../lib/console';
import { fmtConsoleTs } from '../../lib/console';
import { formatAgo, formatDuration } from '../../lib/format';
import { RunActions } from './RunActions';
import { LogTail } from './LogTail';
import { RunCard } from './RunCard';
import { RUN_STATUS, isDeletable, isInFlight, isLive, isStale } from './runStatus';
import { MissionViewSwitch } from './MissionViewSwitch';
import type { MissionView } from './MissionViewSwitch';
import { RunWorkspace } from '../tracking/RunWorkspace';
import { fmtValue } from '../../lib/tracking';
import { podAccent } from '../../lib/nodeAccent';
import { artifactsOfRun, fmtBytes, useArtifacts } from '../../lib/artifacts';

// Mission › Runs — the Workbench layout: a run list on the left, the
// selected run in the centre, and its configuration in an inspector on
// the right, each a floating card. The inspector's sections collapse to
// one-line summaries so it never outgrows the canvas beside it. Below lg
// it falls back to the stacked RunCard list.

type Filter = 'all' | 'live' | 'failed' | 'mine';

interface RunWorkbenchProps {
  runs: Run[];
  pods: Pod[];
  events: ConsoleEvent[];
  selectedId: string | null;
  onSelect: (id: string) => void;
  view: MissionView;
  onViewChange: (v: MissionView) => void;
  currentUid: string | null;
  canAct: (run: Run) => boolean;
  onRegister: (run: Run) => void;
  onStartRun: () => void;
  onCompare: () => void;
}

const Section = ({ title, summary, children, defaultOpen = false }: { title: string; summary: string; children: React.ReactNode; defaultOpen?: boolean }) => {
  const [open, setOpen] = useState(defaultOpen);
  return (
    <div className={`mx-2.5 my-1 rounded-2xl ${open ? 'bg-white/[0.02]' : ''}`}>
      <button onClick={() => setOpen((o) => !o)} className="w-full flex items-center gap-2.5 px-3 py-3 text-left rounded-2xl hover:bg-white/[0.02]">
        <ChevronRight size={14} className={`text-[var(--v-dim)] transition-transform duration-300 ${open ? 'rotate-90' : ''}`} />
        <span className="text-[12.5px] font-medium">{title}</span>
        {!open && <span className="ml-auto text-[11px] font-mono text-[var(--v-dim)] truncate max-w-[140px]">{summary}</span>}
      </button>
      {open && <dl className="px-3 pb-3 grid gap-2">{children}</dl>}
    </div>
  );
};

const Row = ({ k, v, title }: { k: string; v: React.ReactNode; title?: string }) => (
  <div className="grid grid-cols-[88px_1fr] gap-2 items-center text-[12px]" title={title}>
    <dt className="text-[var(--v-dim)]">{k}</dt>
    <dd className="font-mono text-[11.5px] truncate">{v ?? '—'}</dd>
  </div>
);

const Kpi = ({ label, value, unit, sub, tone, children }: { label: string; value: string; unit?: string; sub?: string; tone?: 'good'; children?: React.ReactNode }) => (
  <div className="panel px-[18px] py-4">
    <div className="caps">{label}</div>
    <div className="mt-1.5 text-[26px] font-light tracking-[-0.03em] tabular-nums leading-[1.1]">
      {value}{unit && <span className="text-[12px] text-[var(--v-dim)] font-normal ml-1">{unit}</span>}
    </div>
    {sub && <div className={`mt-2 text-[11.5px] truncate ${tone === 'good' ? 'text-[var(--v-ok)]' : 'text-[var(--v-dim)]'}`}>{sub}</div>}
    {children}
  </div>
);

const CardHead = ({ title, right }: { title: React.ReactNode; right?: React.ReactNode }) => (
  <div className="flex items-center gap-2.5 px-[18px] pt-4 pb-1.5">
    <h4 className="text-[13px] font-medium">{title}</h4>
    {right && <span className="ml-auto text-[11.5px] text-[var(--v-dim)]">{right}</span>}
  </div>
);

/** The headline numbers of a run: its summary's loss-like, then score-like metrics. */
const headline = (run: Run): [string, number][] => {
  const nums = Object.entries(run.cluster.summary)
    .filter((e): e is [string, number] => typeof e[1] === 'number' && !e[0].startsWith('system/'));
  const rank = (k: string) => (/loss/i.test(k) ? 0 : /acc|f1|auc|score|reward/i.test(k) ? 1 : 2);
  return nums.sort(([a], [b]) => rank(a) - rank(b) || a.localeCompare(b)).slice(0, 3);
};

const show = (v: unknown) => (v === null || v === undefined ? null : typeof v === 'number' ? fmtValue(v) : typeof v === 'object' ? JSON.stringify(v) : String(v));

/** The inspector for a run: what it was given, what it reported, where it ran. */
const ClusterInspector = ({ run, pod }: { run: Run; pod: Pod | undefined }) => {
  const c = run.cluster;
  const config = { ...(c.trial ?? {}), ...c.config };
  const summary = Object.entries(c.summary).sort(([a], [b]) => a.localeCompare(b));
  const t = c.tracked;
  const { artifacts } = useArtifacts();
  const logged = artifactsOfRun(artifacts, run.id);
  return (
    <>
      <Section title="Config" summary={Object.keys(config).length ? `${Object.keys(config).length} values` : '—'} defaultOpen key={`cfg-${run.id}`}>
        {Object.keys(config).length
          ? Object.entries(config).sort(([a], [b]) => a.localeCompare(b)).map(([k, v]) => <Row key={k} k={k} v={show(v)} title={show(v) ?? undefined} />)
          : <p className="px-1 text-[11.5px] text-[var(--v-dim)]">Nothing passed to wandb.init(config=…)</p>}
      </Section>
      <Section title="Summary" summary={summary.length ? `${summary.length} values` : '—'} defaultOpen key={`sum-${run.id}`}>
        {summary.length ? summary.map(([k, v]) => <Row key={k} k={k} v={show(v)} title={show(v) ?? undefined} />)
          : <p className="px-1 text-[11.5px] text-[var(--v-dim)]">No metrics reported</p>}
      </Section>
      <Section title="Tracking" summary={t?.project ?? (t ? 'fermion_track' : 'not tracked')} key={`trk-${run.id}`}>
        <Row k="Project" v={t?.project ?? null} />
        <Row k="Group" v={t?.group ?? run.sweep_id} />
        <Row k="Tags" v={t?.tags.length ? t.tags.join(', ') : null} />
        <Row k="Notes" v={t?.notes ?? null} title={t?.notes ?? undefined} />
        <Row k="Artifacts" v={t ? t.artifacts : null} />
        <Row k="Alerts" v={t ? t.alerts : null} />
      </Section>
      {logged.length > 0 && (
        <Section title="Artifacts" summary={`${logged.length} logged`} defaultOpen key={`art-${run.id}`}>
          {logged.map(({ artifact: a, version: v }) => <Row key={`${a.name}:${v.version}`} k={`${a.name}:v${v.version}`} v={`${a.type} · ${fmtBytes(v.size)}`} />)}
        </Section>
      )}
      <Section title="Resources" summary={`${run.pod_id} · ${c.accelerator}`} key={`res-${run.id}`}>
        <Row k="Node" v={run.pod_id} />
        <Row k="Hardware" v={pod ? `${pod.accelerator.device_count}× ${pod.accelerator.sku}` : null} />
        <Row k="Asked for" v={`${c.accelerator}${c.gpu_memory_gb ? ` · ${c.gpu_memory_gb} GB` : ''} · ${c.cpus} CPU`} />
        <Row k="Time limit" v={c.time_limit_hours ? `${c.time_limit_hours} h` : null} />
        <Row k="Project folder" v={c.project_name || null} />
      </Section>
    </>
  );
};

export const RunWorkbench = (props: RunWorkbenchProps) => {
  const { runs, pods, events, selectedId, onSelect, view, onViewChange, currentUid, canAct, onRegister, onStartRun, onCompare } = props;
  const [filter, setFilter] = useState<Filter>('all');
  const [copied, setCopied] = useState(false);
  // Select mode: tick runs in the list, delete them together.
  const [picking, setPicking] = useState(false);
  const [picked, setPicked] = useState<Set<string>>(new Set());
  const [bulk, setBulk] = useState<'idle' | 'armed' | 'busy'>('idle');
  const [bulkError, setBulkError] = useState<string | null>(null);
  const canDelete = (r: Run) => canAct(r) && isDeletable(r);
  const togglePick = (id: string) => setPicked((s) => { const n = new Set(s); if (n.has(id)) n.delete(id); else n.add(id); return n; });
  const stopPicking = () => { setPicking(false); setPicked(new Set()); setBulk('idle'); setBulkError(null); };
  const deletePicked = async () => {
    if (bulk === 'idle') { setBulk('armed'); setTimeout(() => setBulk((b) => (b === 'armed' ? 'idle' : b)), 3000); return; }
    if (bulk !== 'armed') return;
    setBulk('busy'); setBulkError(null);
    const ids = [...picked];
    const failed = (await Promise.allSettled(ids.map((id) => deleteRun(id)))).filter((x) => x.status === 'rejected').length;
    if (failed) { setBulkError(`${failed} of ${ids.length} could not be deleted`); setBulk('idle'); return; }
    stopPicking();
  };

  const counts = {
    all: runs.length,
    live: runs.filter((r) => isLive(r, pods)).length,
    failed: runs.filter((r) => r.status === 'failed').length,
    mine: currentUid ? runs.filter((r) => r.created_by_uid === currentUid).length : 0,
  };
  const shown = runs.filter((r) =>
    filter === 'live' ? isLive(r, pods) : filter === 'failed' ? r.status === 'failed' : filter === 'mine' ? r.created_by_uid === currentUid : true);
  const run = runs.find((r) => r.id === selectedId) ?? runs.find((r) => isLive(r, pods)) ?? runs[0] ?? null;
  const groups: [string, Run[]][] = [
    ['In flight', shown.filter((r) => isLive(r, pods))],
    ['Recent', shown.filter((r) => !isInFlight(r))],
    ['Node offline', shown.filter((r) => isInFlight(r) && !isLive(r, pods))],
  ];

  const runEvents = useMemo(
    () => (run ? events.filter((e) => e.message.includes(run.id) || e.message.includes(run.spec.name)).slice(-40).reverse() : []),
    [events, run],
  );

  if (!run) {
    return (
      <div className="flex-1 panel flex flex-col items-center justify-center gap-3 text-center">
        <MissionViewSwitch view={view} onChange={onViewChange} />
        <p className="text-[13px] font-medium mt-4">No runs yet</p>
        <button onClick={onStartRun} className="btn btn-primary"><Plus size={13} />New run</button>
      </div>
    );
  }

  const st = RUN_STATUS[run.status];
  const live = isLive(run, pods);
  const p = runProgress(run);
  if (!live) p.etaMs = null;   // no ETA for finished runs or ones whose node is offline
  const pod = pods.find((x) => x.id === run.pod_id);

  return (
    <>
      {/* Narrow screens: cards */}
      <div className="lg:hidden flex-1 min-h-0 overflow-y-auto custom-scrollbar py-2 flex flex-col gap-3">
        {runs.map((r) => <RunCard key={r.id} run={r} canCancel={canAct(r)} onRegister={r.status === 'completed' ? onRegister : undefined} />)}
      </div>

      <div className="hidden lg:grid flex-1 min-h-0 grid-cols-[284px_minmax(0,1fr)_300px] gap-3.5">
        {/* ── Run list ── */}
        <aside className="panel flex flex-col min-h-0 px-2.5 pt-3.5 pb-2.5">
          <div className="flex items-center gap-2 px-1.5 pb-3">
            <MissionViewSwitch view={view} onChange={onViewChange} />
            <button onClick={() => (picking ? stopPicking() : setPicking(true))} className={`btn !w-[30px] !h-[30px] !px-0 ml-auto ${picking ? 'btn-accent' : ''}`}
              title={picking ? 'Done selecting' : 'Select runs to delete'} aria-label={picking ? 'Done selecting' : 'Select runs'} aria-pressed={picking}><ListChecks size={14} /></button>
            <button onClick={onStartRun} className="btn !w-[30px] !h-[30px] !px-0" title="New run" aria-label="New run"><Plus size={14} /></button>
          </div>
          <div className="flex gap-1.5 px-1.5 pb-2.5">
            {([['all', 'All'], ['live', 'Live'], ['failed', 'Failed'], ['mine', 'Mine']] as [Filter, string][]).map(([f, l]) => (
              (f !== 'mine' || currentUid) && (
                <button key={f} onClick={() => setFilter(f)}
                  className={`h-[26px] px-[11px] rounded-full text-[11.5px] flex items-center gap-1.5 transition-colors ${filter === f ? 'text-oracle-text bg-oracle-accent/[0.12]' : 'text-oracle-muted bg-white/[0.025] hover:text-oracle-text'}`}>
                  {l}<span className="font-mono text-[10.5px] text-[var(--v-dim)]">{counts[f]}</span>
                </button>
              )
            ))}
          </div>
          <div className="flex-1 min-h-0 overflow-y-auto no-scrollbar">
            {groups.map(([g, rs]) => rs.length > 0 && (
              <div key={g}>
                <div className="caps px-2.5 pt-3.5 pb-1.5">{g} · {rs.length}</div>
                {rs.map((r) => {
                  const rp = runProgress(r);
                  const on = r.id === run.id;
                  return (
                    <button key={r.id}
                      onClick={() => (picking ? canDelete(r) && togglePick(r.id) : onSelect(r.id))}
                      aria-pressed={picking ? picked.has(r.id) : undefined}
                      title={picking && !canDelete(r) ? (r.status === 'queued' ? 'Queued: cancel it first' : isInFlight(r) ? 'Still running: cancel it first' : 'Only the run’s owner can delete it') : undefined}
                      className={`block w-full my-0.5 px-3 py-[11px] rounded-2xl text-left transition-colors ${picking && !canDelete(r) ? 'opacity-40 cursor-not-allowed' : ''} ${(picking ? picked.has(r.id) : on) ? 'bg-gradient-to-br from-oracle-accent/[0.13] to-oracle-accent/[0.05] shadow-[inset_0_1px_0_rgba(255,255,255,0.04)]' : 'hover:bg-white/[0.025]'}`}>
                      <div className="flex items-center gap-[11px]">
                        {picking
                          ? <span className={`w-[14px] h-[14px] -ml-[3px] rounded-[5px] flex-none grid place-items-center ${picked.has(r.id) ? 'bg-oracle-accent text-[#0c0c11]' : 'shadow-[inset_0_0_0_1.5px_var(--v-faint)]'}`}>{picked.has(r.id) && <Check size={10} strokeWidth={3} />}</span>
                          : <span className={`w-2 h-2 rounded-full flex-none ${RUN_STATUS[r.status].dot}`} />}
                        <span className="text-[13px] font-medium truncate flex-1">{r.spec.name}</span>
                        <span className="text-[10.5px] font-mono text-[var(--v-dim)]">{r.id.slice(-4)}</span>
                      </div>
                      <div className="flex justify-between gap-2 pl-[19px] mt-0.5 text-[11.5px] text-[var(--v-dim)]">
                        <span className="truncate">{r.pod_id}{r.sweep_id && <span className="text-oracle-accent"> · {r.sweep_id.slice(0, 8)}</span>}</span>
                        <span className="flex-none">
                          {isInFlight(r) && !isLive(r, pods) ? 'node offline'
                            : isInFlight(r) ? (rp.etaMs !== null ? `ETA ${formatDuration(rp.etaMs)}` : RUN_STATUS[r.status].label)
                            : r.status === 'failed' ? (r.exit_code !== null ? `failed · exit ${r.exit_code}` : 'failed')
                            : formatAgo(r.finished_at_ms ?? r.started_at_ms)}
                        </span>
                      </div>
                      {isLive(r, pods) && rp.frac !== null && <div className="slash-bar !h-1 ml-[19px] mt-2"><i style={{ width: `${rp.frac * 100}%` }} /></div>}
                    </button>
                  );
                })}
              </div>
            ))}
            {shown.length === 0 && <p className="px-3 py-6 text-[12px] text-[var(--v-dim)]">No runs match this filter.</p>}
          </div>
          {picking && (
            <div className="flex-none mt-2 pt-2.5 border-t border-white/[0.05] px-1.5 flex flex-col gap-1.5">
              <div className="flex items-center gap-2">
                <span className="text-[11.5px] text-oracle-muted">{picked.size} selected</span>
                <button className="btn btn-ghost !h-7 !px-2 text-[11.5px] ml-auto"
                  onClick={() => setPicked(picked.size ? new Set() : new Set(shown.filter(canDelete).map((r) => r.id)))}>
                  {picked.size ? 'Clear' : `All ${shown.filter(canDelete).length}`}
                </button>
                <button disabled={!picked.size || bulk === 'busy'} onClick={deletePicked}
                  className={`btn !h-7 text-[11.5px] ${bulk === 'armed' ? '!bg-rose-500/30 animate-pulse' : 'btn-danger'}`}>
                  {bulk === 'busy' ? <Loader2 size={12} className="animate-spin" /> : <Trash2 size={12} />}
                  {bulk === 'armed' ? `Delete ${picked.size}?` : 'Delete'}
                </button>
              </div>
              {bulkError && <p className="text-[11px] text-[var(--v-err)]">{bulkError}</p>}
              <p className="text-[10.5px] text-[var(--v-faint)] leading-snug">Deletes the run records. Job history on the coordinator and files on the nodes stay.</p>
            </div>
          )}
        </aside>

        {/* ── Run canvas ── */}
        <main className="flex flex-col gap-3.5 min-w-0 min-h-0 overflow-y-auto no-scrollbar">
          <div className="panel flex items-start gap-4 px-[22px] py-5 flex-none bg-[radial-gradient(600px_200px_at_0%_0%,rgb(var(--nexus-accent)/0.1),transparent_70%),linear-gradient(180deg,var(--v-s2),var(--v-s1))]">
            <div className="min-w-0 flex-1">
              <h1 className="text-[24px] font-medium tracking-[-0.025em] truncate">{run.spec.name}</h1>
              <div className="mt-2 flex items-center gap-2.5 text-[12.5px] text-[var(--v-dim)] whitespace-nowrap overflow-hidden">
                <span className={`h-[26px] px-[11px] rounded-full inline-flex items-center gap-2 text-[12px] font-medium bg-white/[0.04] ${st.text}`}>
                  <span className={`w-2 h-2 rounded-full ${st.dot}`} />{st.label}
                </span>
                <span className="font-mono">{run.id}</span>
                <span>on <b className="text-oracle-text font-medium">{run.pod_id}</b>{pod && ` · ${pod.accelerator.device_count}× ${pod.accelerator.sku}`}</span>
                <span>· {formatRuntime(run)}</span>
              </div>
            </div>
            <RunActions run={run} canCancel={canAct(run)} stale={isStale(run, pods)} onRegister={run.status === 'completed' ? onRegister : undefined} />
          </div>

          <div className="grid grid-cols-4 gap-3.5 flex-none">
            {(() => {
              const top = headline(run);
              return [...top.map(([k, v]) => <Kpi key={k} label={k} value={fmtValue(v)} />),
                ...Array.from({ length: 3 - top.length }, (_, i) => [
                  <Kpi key="node" label="Node" value={run.pod_id === 'queue' ? '—' : run.pod_id} sub={run.cluster.reason || undefined} />,
                  <Kpi key="rt" label="Runtime" value={formatRuntime(run)} />,
                  <Kpi key="gpu" label="GPU memory" value={run.cluster.gpu_memory_gb ? String(run.cluster.gpu_memory_gb) : '—'} unit={run.cluster.gpu_memory_gb ? 'GB' : undefined} />,
                ][i])];
            })()}
            <Kpi label={live ? 'Progress · ETA' : 'Progress'} value={p.frac !== null ? (p.frac * 100).toFixed(1) : '—'} unit={p.frac !== null ? '%' : undefined}
              sub={p.etaMs !== null ? `${formatDuration(p.etaMs)} left` : run.finished_at_ms ? `finished ${formatAgo(run.finished_at_ms)}` : undefined}>
              {p.frac !== null && <div className="slash-bar mt-2.5"><i style={{ width: `${p.frac * 100}%` }} /></div>}
            </Kpi>
          </div>

          <RunWorkspace run={run} live={isInFlight(run)} systemColor={podAccent(pod).ink} />

          <div className="grid grid-cols-[1.1fr_1fr] gap-3.5 flex-none h-[300px]">
            <LogTail run={run} />
            <div className="panel flex flex-col min-h-0">
              <CardHead title="Events" right="this run · live" />
              <div className="flex-1 min-h-0 overflow-y-auto no-scrollbar px-[18px] pt-1 pb-3.5 font-mono text-[11.5px] leading-[1.95]">
                {runEvents.length === 0
                  ? <p className="text-[var(--v-dim)]">No events for this run since the console opened.</p>
                  : runEvents.map((e) => (
                    <div key={e.id} className="grid grid-cols-[62px_1fr] gap-2.5 whitespace-nowrap">
                      <span className="text-[var(--v-faint)]">{fmtConsoleTs(e.ts)}</span>
                      <span className={`truncate ${e.severity === 'error' ? 'text-[var(--v-err)]' : e.severity === 'warn' ? 'text-[var(--v-warn)]' : e.severity === 'success' ? 'text-[var(--v-ok)]' : 'text-oracle-muted'}`} title={e.message}>{e.message}</span>
                    </div>
                  ))}
              </div>
            </div>
          </div>
        </main>

        {/* ── Configuration inspector ── */}
        <aside className="panel flex flex-col min-h-0">
          <div className="flex items-center gap-2 px-[18px] pt-[18px] pb-2 flex-none">
            <h3 className="text-[13px] font-medium">Configuration</h3>
            <span className="ml-auto text-[11px] font-mono text-[var(--v-dim)] truncate max-w-[150px]">{run.cluster.project_name}</span>
          </div>
          <div className="flex-1 min-h-0 overflow-y-auto no-scrollbar">
            <ClusterInspector run={run} pod={pod} />
            {run.command && (
              <div className="pt-3">
                <div className="caps px-[22px] mb-2">Command</div>
                <pre className="sunk mx-3.5 rounded-[14px] px-3.5 py-3 text-[11px] font-mono text-oracle-muted whitespace-pre-wrap break-all leading-relaxed">{run.command}</pre>
              </div>
            )}
          </div>
          <div className="flex gap-2 p-3.5 flex-none">
            <button onClick={onCompare} className="btn flex-1"><GitCompareArrows size={13} />Compare</button>
            <button
              disabled={!run.command}
              onClick={async () => {
                if (!run.command) return;
                try { await navigator.clipboard.writeText(run.command); setCopied(true); setTimeout(() => setCopied(false), 1500); } catch { /* clipboard blocked */ }
              }}
              className="btn btn-primary flex-1"
              title={run.command ? 'Copy the launch command' : 'No command recorded for this run'}
            >
              <Copy size={13} />{copied ? 'Copied' : 'Copy command'}
            </button>
          </div>
        </aside>
      </div>
    </>
  );
};
