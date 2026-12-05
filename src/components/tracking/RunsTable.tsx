// Experiments: every coordinator run in one table, wandb's runs table. Config and summary
// values are columns; sort by any of them, filter with expressions (lr<1e-3 tag:qwen3
// status:failed node:forge, or plain words), group by sweep, project, node, tag, status or a
// config key, and send the ticked runs to Compare.

import { useMemo, useState } from 'react';
import { ArrowDown, ArrowUp, Check, Columns3, GitCompareArrows, Search } from 'lucide-react';
import type { Pod } from '../../lib/fleet';
import type { Run } from '../../lib/runs';
import { formatRuntime } from '../../lib/runs';
import { formatAgo } from '../../lib/format';
import { podAccent } from '../../lib/nodeAccent';
import { RUN_STATUS } from '../mission/runStatus';
import { fmtValue } from '../../lib/tracking';

type Col = { id: string; label: string; kind: 'config' | 'summary' };
const DEFAULT_COLS = 8;
const STORE = 'nexus.experiments.cols';

const configOf = (r: Run): Record<string, unknown> => ({ ...(r.cluster.trial ?? {}), ...r.cluster.config });
const valueOf = (r: Run, c: Col): unknown => (c.kind === 'config' ? configOf(r)[c.id] : r.cluster.summary[c.id]);
const asNumber = (v: unknown): number | null => {
  if (typeof v === 'number') return v;
  if (typeof v === 'string' && v.trim() !== '' && Number.isFinite(Number(v))) return Number(v);
  return null;
};
const show = (v: unknown) => (v === null || v === undefined ? '' : typeof v === 'number' ? fmtValue(v) : typeof v === 'object' ? JSON.stringify(v) : String(v));

/** `lr<1e-3`, `epochs>=3`, `model=qwen`, `tag:x`, `status:failed`, `node:forge`, `project:p`, or words. All must hold. */
function matches(r: Run, filter: string): boolean {
  for (const tok of filter.trim().split(/\s+/).filter(Boolean)) {
    const field = tok.match(/^(tag|status|node|project|sweep):(.+)$/i);
    if (field) {
      const want = field[2].toLowerCase();
      const t = r.cluster.tracked;
      const have = field[1].toLowerCase() === 'tag' ? (t?.tags ?? []) : field[1].toLowerCase() === 'status' ? [RUN_STATUS[r.status].label, r.status]
        : field[1].toLowerCase() === 'node' ? [r.pod_id] : field[1].toLowerCase() === 'project' ? [t?.project ?? ''] : [r.sweep_id ?? ''];
      if (!have.some((h) => h.toLowerCase().includes(want))) return false;
      continue;
    }
    const cmp = tok.match(/^([\w./-]+)(<=|>=|!=|=|<|>)(.+)$/);
    if (cmp) {
      const [, key, op, raw] = cmp;
      const v = configOf(r)[key] ?? r.cluster.summary[key];
      const a = asNumber(v), b = asNumber(raw);
      if (a !== null && b !== null) {
        const ok = op === '<' ? a < b : op === '<=' ? a <= b : op === '>' ? a > b : op === '>=' ? a >= b : op === '!=' ? a !== b : a === b;
        if (!ok) return false;
      } else {
        const s = show(v).toLowerCase(), t = raw.toLowerCase();
        if (op === '!=' ? s === t : op === '=' ? !s.includes(t) : true) return false;
      }
      continue;
    }
    const hay = [r.spec.name, r.id, r.pod_id, r.sweep_id ?? '', r.cluster.tracked?.project ?? '', ...(r.cluster.tracked?.tags ?? [])].join(' ').toLowerCase();
    if (!hay.includes(tok.toLowerCase())) return false;
  }
  return true;
}

const GROUPS = ['none', 'sweep', 'project', 'node', 'tag', 'status'] as const;
const groupKey = (r: Run, by: string): string[] => {
  const t = r.cluster.tracked;
  switch (by) {
    case 'none': return [''];
    case 'sweep': return [r.sweep_id ?? 'no sweep'];
    case 'project': return [t?.project ?? 'no project'];
    case 'node': return [r.pod_id];
    case 'tag': return t?.tags.length ? t.tags : ['no tags'];
    case 'status': return [RUN_STATUS[r.status].label];
    default: return [show(configOf(r)[by]) || '—'];
  }
};

export function RunsTable({ runs, pods, onCompare, onOpenRun }: {
  runs: Run[]; pods: Pod[]; onCompare: (ids: string[]) => void; onOpenRun: (id: string) => void;
}) {
  const jobs = useMemo(() => runs.filter((r) => r.cluster.kind === 'job'), [runs]);
  const [filter, setFilter] = useState('');
  const [groupBy, setGroupBy] = useState<string>('none');
  const [sort, setSort] = useState<{ col: string; dir: 1 | -1 }>({ col: 'created', dir: -1 });
  const [ticked, setTicked] = useState<Set<string>>(new Set());
  const [picking, setPicking] = useState(false);

  // Every config and summary key, most common first.
  const allCols = useMemo(() => {
    const count = new Map<string, { col: Col; n: number }>();
    for (const r of jobs) {
      for (const k of Object.keys(configOf(r))) { const id = `config:${k}`; count.set(id, { col: { id: k, label: k, kind: 'config' }, n: (count.get(id)?.n ?? 0) + 1 }); }
      for (const k of Object.keys(r.cluster.summary)) {
        if (k.startsWith('system/')) continue;
        const id = `summary:${k}`; count.set(id, { col: { id: k, label: k, kind: 'summary' }, n: (count.get(id)?.n ?? 0) + 1 });
      }
    }
    return [...count.entries()].sort((a, b) => b[1].n - a[1].n || a[0].localeCompare(b[0])).map(([id, v]) => ({ key: id, ...v.col }));
  }, [jobs]);
  const [chosen, setChosen] = useState<string[] | null>(() => { try { const v = localStorage.getItem(STORE); return v ? JSON.parse(v) : null; } catch { return null; } });
  const visible = chosen ? allCols.filter((c) => chosen.includes(c.key))
    : [...allCols.filter((c) => c.kind === 'config').slice(0, DEFAULT_COLS / 2), ...allCols.filter((c) => c.kind === 'summary').slice(0, DEFAULT_COLS / 2)];
  const setVisible = (keys: string[]) => { setChosen(keys); try { localStorage.setItem(STORE, JSON.stringify(keys)); } catch { /* blocked */ } };

  const rows = useMemo(() => {
    const shown = jobs.filter((r) => matches(r, filter));
    const key = (r: Run): number | string => {
      if (sort.col === 'created') return r.cluster.queued_at_ms || r.started_at_ms;
      if (sort.col === 'name') return r.spec.name.toLowerCase();
      if (sort.col === 'runtime') return (r.finished_at_ms ?? Number.MAX_SAFE_INTEGER) - r.started_at_ms;   // running: longest so far
      const c = allCols.find((x) => x.key === sort.col);
      const v = c ? valueOf(r, c) : undefined;
      return asNumber(v) ?? (v === undefined || v === null ? '' : show(v));
    };
    return shown.sort((a, b) => {
      const x = key(a), y = key(b);
      if (x === '' && y !== '') return 1;               // blanks last, whichever way
      if (y === '' && x !== '') return -1;
      return (x < y ? -1 : x > y ? 1 : 0) * sort.dir;
    });
  }, [jobs, filter, sort, allCols]);

  const grouped = useMemo(() => {
    const by = new Map<string, Run[]>();
    for (const r of rows) for (const g of groupKey(r, groupBy)) by.set(g, [...(by.get(g) ?? []), r]);
    return [...by.entries()];
  }, [rows, groupBy]);

  const toggle = (id: string) => setTicked((s) => { const n = new Set(s); if (n.has(id)) n.delete(id); else if (n.size < 10) n.add(id); return n; });
  const head = (id: string, label: string, right = false) => (
    <th key={id} className={`font-medium px-3 py-2.5 whitespace-nowrap cursor-pointer select-none hover:text-oracle-text ${right ? 'text-right' : ''}`}
        onClick={() => setSort((s) => ({ col: id, dir: s.col === id ? (-s.dir as 1 | -1) : id === 'name' ? 1 : -1 }))} title={label}>
      <span className="inline-flex items-center gap-1 max-w-[160px]"><span className="truncate">{label}</span>
        {sort.col === id && (sort.dir === 1 ? <ArrowUp size={11} /> : <ArrowDown size={11} />)}</span>
    </th>
  );
  const configKeys = allCols.filter((c) => c.kind === 'config').map((c) => c.id);

  return (
    <div className="flex-1 min-h-0 flex flex-col gap-3.5">
      <div className="panel flex items-center gap-2.5 px-4 py-3 flex-wrap">
        <h2 className="text-[13px] font-medium">Experiments</h2>
        <span className="text-[11.5px] text-[var(--v-dim)]">{rows.length} of {jobs.length} runs</span>
        <label className="flex items-center gap-1.5 h-[30px] px-3 rounded-full bg-white/[0.03] text-[12px] flex-1 min-w-[220px] max-w-[460px]">
          <Search size={12} className="text-[var(--v-dim)]" />
          <input value={filter} onChange={(e) => setFilter(e.target.value)} placeholder="lr<1e-3  tag:qwen3  status:failed  or any words"
                 className="bg-transparent outline-none flex-1 min-w-0 font-mono text-[11.5px]" />
        </label>
        <label className="flex items-center gap-1.5 text-[11.5px] text-[var(--v-dim)]">Group
          <select value={groupBy} onChange={(e) => setGroupBy(e.target.value)} className="bg-white/[0.03] rounded-full h-[30px] px-2.5 text-oracle-text outline-none">
            {GROUPS.map((g) => <option key={g} value={g}>{g === 'none' ? 'none' : g}</option>)}
            {configKeys.length > 0 && <optgroup label="config">{configKeys.map((k) => <option key={k} value={k}>{k}</option>)}</optgroup>}
          </select>
        </label>
        <div className="relative">
          <button type="button" className={`btn ${picking ? 'btn-accent' : ''}`} onClick={() => setPicking((p) => !p)}><Columns3 size={13} />Columns</button>
          {picking && (
            <div className="absolute right-0 top-[36px] z-20 w-[260px] max-h-[360px] overflow-y-auto no-scrollbar rounded-2xl p-2 bg-[var(--v-s2,#1c1c24)] shadow-[0_18px_40px_-18px_rgba(0,0,0,0.9)]">
              {(['config', 'summary'] as const).map((kind) => (
                <div key={kind}>
                  <div className="caps px-2 pt-2 pb-1">{kind}</div>
                  {allCols.filter((c) => c.kind === kind).map((c) => {
                    const on = visible.some((v) => v.key === c.key);
                    return (
                      <button key={c.key} type="button" className="w-full flex items-center gap-2 px-2 py-1.5 rounded-xl text-left text-[12px] hover:bg-white/[0.04]"
                              onClick={() => setVisible(on ? visible.filter((v) => v.key !== c.key).map((v) => v.key) : [...visible.map((v) => v.key), c.key])}>
                        <span className={`w-3.5 h-3.5 rounded-[5px] grid place-items-center ${on ? 'bg-oracle-accent text-[#0c0c11]' : 'shadow-[inset_0_0_0_1.5px_var(--v-faint)]'}`}>{on && <Check size={10} strokeWidth={3} />}</span>
                        <span className="font-mono truncate">{c.label}</span>
                      </button>
                    );
                  })}
                  {!allCols.some((c) => c.kind === kind) && <p className="px-2 py-1 text-[11.5px] text-[var(--v-dim)]">none logged</p>}
                </div>
              ))}
            </div>
          )}
        </div>
        <button type="button" className="btn btn-primary" disabled={ticked.size < 2} onClick={() => onCompare([...ticked])}>
          <GitCompareArrows size={13} />Compare{ticked.size ? ` ${ticked.size}` : ''}
        </button>
      </div>

      <div className="panel flex-1 min-h-0 overflow-auto no-scrollbar">
        {jobs.length === 0 ? (
          <div className="px-6 py-12 text-center">
            <p className="text-[14px] font-medium">No cluster runs yet</p>
            <p className="text-[12.5px] text-[var(--v-dim)] mt-1.5">Runs appear here with their config and results once a job logs with fermion_track (or prints DUET_METRIC).</p>
          </div>
        ) : (
          <table className="w-full text-[12px]">
            <thead className="sticky top-0 z-10 bg-[var(--v-s1,#15151b)]">
              <tr className="text-left text-[11px] text-[var(--v-dim)]">
                <th className="w-9 px-3" />
                {head('name', 'Run')}
                <th className="font-medium px-3 py-2.5">Node</th>
                {head('created', 'Created')}
                {head('runtime', 'Runtime')}
                <th className="font-medium px-3 py-2.5">Tags</th>
                {visible.map((c) => head(c.key, c.label, true))}
              </tr>
            </thead>
            <tbody>
              {grouped.map(([g, rs]) => (
                <GroupRows key={g || 'all'} label={groupBy === 'none' ? null : g} runs={rs} cols={visible} pods={pods} ticked={ticked} onTick={toggle} onOpen={onOpenRun} />
              ))}
            </tbody>
          </table>
        )}
      </div>
    </div>
  );
}

function GroupRows({ label, runs, cols, pods, ticked, onTick, onOpen }: {
  label: string | null; runs: Run[]; cols: (Col & { key: string })[]; pods: Pod[]; ticked: Set<string>;
  onTick: (id: string) => void; onOpen: (id: string) => void;
}) {
  return (
    <>
      {label !== null && (
        <tr className="bg-white/[0.02]"><td colSpan={6 + cols.length} className="px-4 py-2 text-[11.5px]">
          <span className="font-medium">{label}</span><span className="text-[var(--v-dim)]"> · {runs.length}</span></td></tr>
      )}
      {runs.map((r) => {
        const st = RUN_STATUS[r.status], a = podAccent(pods.find((p) => p.id === r.pod_id)), on = ticked.has(r.id);
        return (
          <tr key={r.id} className={`border-t border-white/[0.04] hover:bg-white/[0.02] ${on ? 'bg-oracle-accent/[0.05]' : ''}`}>
            <td className="px-3"><button type="button" aria-label={`Select ${r.spec.name}`} aria-pressed={on} onClick={() => onTick(r.id)}
                className={`w-3.5 h-3.5 rounded-[5px] grid place-items-center ${on ? 'bg-oracle-accent text-[#0c0c11]' : 'shadow-[inset_0_0_0_1.5px_var(--v-faint)]'}`}>{on && <Check size={10} strokeWidth={3} />}</button></td>
            <td className="px-3 py-2 max-w-[280px]">
              <button type="button" onClick={() => onOpen(r.id)} className="flex items-center gap-2 min-w-0 hover:underline text-left">
                <span className={`w-2 h-2 rounded-full flex-none ${st.dot}`} /><span className="truncate font-medium">{r.spec.name}</span>
              </button>
            </td>
            <td className="px-3 py-2 whitespace-nowrap" style={{ color: r.pod_id === 'queue' ? undefined : a.ink }}>{r.pod_id === 'queue' ? 'waiting' : r.pod_id}</td>
            <td className="px-3 py-2 whitespace-nowrap text-[var(--v-dim)]">{formatAgo(r.cluster.queued_at_ms || r.started_at_ms)}</td>
            <td className="px-3 py-2 whitespace-nowrap text-[var(--v-dim)]">{r.status === 'queued' ? '—' : formatRuntime(r)}</td>
            <td className="px-3 py-2 whitespace-nowrap">{(r.cluster.tracked?.tags ?? []).slice(0, 3).map((t) => (
              <span key={t} className="inline-block mr-1 px-1.5 rounded-md bg-white/[0.05] text-[10.5px]">{t}</span>))}</td>
            {cols.map((c) => <td key={c.key} className="px-3 py-2 text-right font-mono whitespace-nowrap max-w-[180px] truncate" title={show(valueOf(r, c))}>{show(valueOf(r, c))}</td>)}
          </tr>
        );
      })}
    </>
  );
}
