// Models: the artifacts jobs logged (fermion_track's log_artifact: versions, aliases, the run that
// made each one and the runs that used it, files, download) and the model registry built on them
// (each model version is an artifact version, moved candidate → staging → production).

import { useState } from 'react';
import { Box, Download, Loader2, Package, Search, Trash2 } from 'lucide-react';
import type { Pod } from '../../lib/fleet';
import type { Run } from '../../lib/runs';
import { downloadArtifact, type OutputsState } from '../../lib/jobs';
import { fmtBytes, useArtifactFiles, useArtifacts, type Artifact, type ArtifactVersion } from '../../lib/artifacts';
import { NEXT_STAGES, deleteModel, deleteVersion, setVersionStage, useModelVersions, useModels,
         type Model, type ModelStage, type ModelVersion } from '../../lib/models';
import { fmtValue } from '../../lib/tracking';
import { formatAgo } from '../../lib/format';
import { podAccent } from '../../lib/nodeAccent';
import { useAuth } from '../../lib/auth';
import { RegisterModel } from './RegisterModel';

type Pick = { kind: 'artifact'; name: string } | { kind: 'model'; id: string };

const STAGE_STYLE: Record<ModelStage, string> = {
  candidate: 'bg-white/[0.05] text-oracle-muted', staging: 'bg-[var(--v-warn)]/15 text-[var(--v-warn)]',
  production: 'bg-[var(--v-ok)]/15 text-[var(--v-ok)]', archived: 'bg-white/[0.03] text-[var(--v-faint)]',
};
const show = (v: unknown) => (typeof v === 'number' ? fmtValue(v) : typeof v === 'object' && v !== null ? JSON.stringify(v) : String(v));

export function ModelsView({ runs, pods, onOpenRun }: { runs: Run[]; pods: Pod[]; onOpenRun: (id: string) => void }) {
  const { artifacts, loading } = useArtifacts();
  const { models } = useModels();
  const { versions } = useModelVersions();
  const [pick, setPick] = useState<Pick | null>(null);
  const [query, setQuery] = useState('');
  const q = query.trim().toLowerCase();
  const shownArtifacts = artifacts.filter((a) => !q || a.name.toLowerCase().includes(q) || a.type.toLowerCase().includes(q));
  const shownModels = models.filter((m) => !q || m.name.toLowerCase().includes(q));
  const current: Pick | null = pick ?? (models[0] ? { kind: 'model', id: models[0].id } : artifacts[0] ? { kind: 'artifact', name: artifacts[0].name } : null);
  const artifact = current?.kind === 'artifact' ? artifacts.find((a) => a.name === current.name) ?? null : null;
  const model = current?.kind === 'model' ? models.find((m) => m.id === current.id) ?? null : null;

  return (
    <div className="flex-1 min-h-0 grid gap-3.5 lg:grid-cols-[300px_minmax(0,1fr)] overflow-y-auto lg:overflow-hidden no-scrollbar">
      <aside className="panel flex flex-col min-h-0 p-3">
        <div className="flex items-center gap-2 px-1.5 pt-1 pb-2.5"><Package size={14} className="text-oracle-accent" /><h2 className="text-[13px] font-medium">Models</h2></div>
        <label className="flex items-center gap-1.5 h-[30px] px-2.5 mx-1 mb-2 rounded-full bg-white/[0.03] text-[12px]">
          <Search size={12} className="text-[var(--v-dim)]" />
          <input value={query} onChange={(e) => setQuery(e.target.value)} placeholder="Name or type" className="bg-transparent outline-none flex-1 min-w-0" />
        </label>
        <div className="flex-1 min-h-0 overflow-y-auto no-scrollbar grid content-start auto-rows-max gap-0.5">
          <div className="caps px-2.5 pt-2 pb-1">Registry · {shownModels.length}</div>
          {shownModels.map((m) => (
            <ListItem key={m.id} on={current?.kind === 'model' && current.id === m.id} onClick={() => setPick({ kind: 'model', id: m.id })}
                      title={m.name} sub={`${m.version_count} version${m.version_count === 1 ? '' : 's'}${m.production_version_id ? ' · in production' : ''}`} />
          ))}
          {shownModels.length === 0 && <p className="px-3 pb-2 text-[11.5px] text-[var(--v-dim)]">Register an artifact to start a model.</p>}
          <div className="caps px-2.5 pt-3 pb-1">Artifacts · {shownArtifacts.length}</div>
          {shownArtifacts.map((a) => (
            <ListItem key={a.name} on={current?.kind === 'artifact' && current.name === a.name} onClick={() => setPick({ kind: 'artifact', name: a.name })}
                      title={a.name} badge={a.type} sub={`${a.versions.length} version${a.versions.length === 1 ? '' : 's'} · ${formatAgo(a.updated_ms)}`} />
          ))}
          {!loading && shownArtifacts.length === 0 && <p className="px-3 text-[11.5px] text-[var(--v-dim)]">Jobs log artifacts with <span className="font-mono">wandb.log_artifact</span>.</p>}
        </div>
      </aside>

      <main className="grid content-start auto-rows-max gap-3.5 min-h-0 overflow-y-auto no-scrollbar">
        {artifact ? <ArtifactDetail key={artifact.name} artifact={artifact} runs={runs} pods={pods} onOpenRun={onOpenRun} />
          : model ? <ModelDetail key={model.id} model={model} versions={versions} runs={runs} onOpenRun={onOpenRun}
                                 onOpenArtifact={(name) => setPick({ kind: 'artifact', name })} />
          : <div className="panel px-6 py-12 text-center">
              <p className="text-[14px] font-medium">No artifacts or models yet</p>
              <p className="text-[12.5px] text-[var(--v-dim)] mt-1.5 max-w-[460px] mx-auto leading-relaxed">A job logs one with fermion_track; it is versioned on the coordinator and its files stay on the node:</p>
              <pre className="sunk mt-3 rounded-[14px] px-3.5 py-3 text-[11px] font-mono text-oracle-muted text-left inline-block">{`art = wandb.Artifact("lora-adapter", type="model")
art.add_dir("out/adapter")
wandb.log_artifact(art, aliases=["best"])`}</pre>
            </div>}
      </main>
    </div>
  );
}

function ListItem({ on, onClick, title, sub, badge }: { on: boolean; onClick: () => void; title: string; sub: string; badge?: string }) {
  return (
    <button type="button" onClick={onClick} className={`text-left rounded-2xl px-3 py-2 transition-colors ${on ? 'bg-gradient-to-br from-oracle-accent/[0.13] to-oracle-accent/[0.05]' : 'hover:bg-white/[0.025]'}`}>
      <div className="flex items-center gap-2"><span className="text-[12.5px] font-medium truncate flex-1">{title}</span>
        {badge && <span className="px-1.5 rounded-md bg-white/[0.05] text-[10.5px] text-[var(--v-dim)]">{badge}</span>}</div>
      <div className="text-[11px] text-[var(--v-dim)] mt-0.5">{sub}</div>
    </button>
  );
}

function ArtifactDetail({ artifact: a, runs, pods, onOpenRun }: { artifact: Artifact; runs: Run[]; pods: Pod[]; onOpenRun: (id: string) => void }) {
  const { user, isAdmin } = useAuth();
  const [picked, setPicked] = useState<number | null>(null);
  const v: ArtifactVersion | undefined = a.versions.find((x) => x.version === picked) ?? a.versions[0];
  const files = useArtifactFiles(a.name, v?.version ?? null);
  const [dl, setDl] = useState<OutputsState | null>(null);
  const [registering, setRegistering] = useState(false);
  const run = v ? runs.find((r) => r.id === v.job_id) : undefined;
  const busy = dl?.k === 'asking' || dl?.k === 'packing' || dl?.k === 'downloading';
  if (!v) return null;
  return (
    <>
      <div className="panel px-5 py-4 flex items-start gap-4 flex-wrap">
        <Box size={18} className="text-oracle-accent mt-1" />
        <div className="min-w-0 flex-1">
          <h1 className="text-[20px] font-medium tracking-tight truncate">{a.name}</h1>
          <p className="text-[12px] text-[var(--v-dim)] mt-1">{a.type} · {a.versions.length} version{a.versions.length === 1 ? '' : 's'}
            {Object.keys(a.aliases).length > 0 && ` · ${Object.entries(a.aliases).map(([al, n]) => `${al} → v${n}`).join(', ')}`}
            {a.used_by.length > 0 && ` · used by ${a.used_by.length} run${a.used_by.length === 1 ? '' : 's'}`}</p>
        </div>
      </div>

      <div className="panel overflow-x-auto no-scrollbar">
        <table className="w-full text-[12px]">
          <thead><tr className="text-left text-[11px] text-[var(--v-dim)]">
            {['Version', 'Aliases', 'Size', 'Files', 'Made by', 'Node', 'Logged'].map((h) => <th key={h} className="font-medium px-3 py-2.5 first:pl-4">{h}</th>)}</tr></thead>
          <tbody>
            {a.versions.map((x) => (
              <tr key={x.version} onClick={() => setPicked(x.version)}
                  className={`border-t border-white/[0.04] cursor-pointer ${x.version === v.version ? 'bg-oracle-accent/[0.06]' : 'hover:bg-white/[0.02]'}`}>
                <td className="pl-4 pr-3 py-2 font-mono font-medium">v{x.version}</td>
                <td className="px-3 py-2">{x.aliases.map((al) => <span key={al} className="inline-block mr-1 px-1.5 rounded-md bg-white/[0.06] text-[10.5px]">{al}</span>)}</td>
                <td className="px-3 py-2 font-mono">{fmtBytes(x.size)}</td>
                <td className="px-3 py-2 font-mono">{x.file_count}</td>
                <td className="px-3 py-2 max-w-[220px] truncate">{x.run_name ?? x.job_id}</td>
                <td className="px-3 py-2" style={{ color: podAccent(pods.find((p) => p.id === x.node)).ink }}>{x.node ?? '—'}</td>
                <td className="px-3 py-2 text-[var(--v-dim)] whitespace-nowrap">{formatAgo(x.created_ms)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      <div className="panel px-5 py-4 grid gap-3">
        <div className="flex items-center gap-2 flex-wrap">
          <h3 className="text-[14px] font-medium font-mono">{a.name}:v{v.version}</h3>
          <span className="text-[11.5px] text-[var(--v-dim)]">{fmtBytes(v.size)} · sha {v.digest}</span>
          <div className="ml-auto flex gap-2">
            <button type="button" className="btn" onClick={() => onOpenRun(v.job_id)} disabled={!run}>The run</button>
            {isAdmin && <button type="button" className="btn" disabled={busy || !user} onClick={() => user && downloadArtifact(a.name, v.version, user.uid, setDl)}>
              {busy ? <Loader2 size={12} className="animate-spin" /> : <Download size={12} />}
              {dl?.k === 'asking' ? 'Asking…' : dl?.k === 'packing' ? 'Packing…' : dl?.k === 'downloading' ? `${Math.round(dl.frac * 100)}%` : 'Download'}</button>}
            {isAdmin && <button type="button" className="btn btn-primary" disabled={!run} title={run ? undefined : 'The run that made it is not in Fermion any more'}
                                onClick={() => setRegistering(true)}><Package size={12} />Register as model</button>}
          </div>
        </div>
        {dl?.k === 'failed' && <p className="text-[11.5px] text-[var(--v-err)]">{dl.reason}</p>}
        {dl?.k === 'saved' && <p className="text-[11.5px] text-[var(--v-ok)]">Saved {dl.files} files · {fmtBytes(dl.bytes)} packed</p>}
        {dl?.k === 'linked' && <p className="text-[11.5px] text-[var(--v-ok)]">Downloading straight from the coordinator on your network.</p>}
        {v.description && <p className="text-[12.5px] text-oracle-muted">{v.description}</p>}
        {Object.keys(v.metadata).length > 0 && (
          <div className="grid grid-cols-[repeat(auto-fill,minmax(160px,1fr))] gap-2">
            {Object.entries(v.metadata).map(([k, val]) => (
              <div key={k} className="rounded-[14px] bg-white/[0.025] px-3 py-2 min-w-0"><div className="text-[10.5px] text-[var(--v-dim)]">{k}</div>
                <div className="text-[12.5px] font-mono truncate" title={show(val)}>{show(val)}</div></div>))}
          </div>
        )}
        <div className="rounded-[14px] bg-black/20 overflow-x-auto no-scrollbar">
          <table className="w-full text-[11.5px] font-mono">
            <tbody>
              {(files?.files ?? []).map((f) => (
                <tr key={f.path} className="border-t border-white/[0.03] first:border-0">
                  <td className="px-3.5 py-1.5 truncate max-w-[420px]" title={f.path}>{f.path}</td>
                  <td className="px-3 py-1.5 text-right whitespace-nowrap">{fmtBytes(f.size)}</td>
                  <td className="px-3.5 py-1.5 text-[var(--v-faint)] whitespace-nowrap">{f.sha256.slice(0, 12)}</td>
                </tr>
              ))}
              {files === null && <tr><td className="px-3.5 py-2 text-[var(--v-dim)]">Loading files…</td></tr>}
              {files?.truncated && <tr><td className="px-3.5 py-2 text-[var(--v-dim)]" colSpan={3}>The first 1,000 of {v.file_count} files.</td></tr>}
            </tbody>
          </table>
        </div>
      </div>

      {a.used_by.length > 0 && (
        <div className="panel px-5 py-4">
          <h4 className="text-[13px] font-medium">Used by</h4>
          <div className="flex flex-wrap gap-1.5 mt-2">{a.used_by.map((u, i) => {
            const r = runs.find((x) => x.id === u.job_id);
            return <button key={`${u.job_id}-${i}`} type="button" onClick={() => onOpenRun(u.job_id)} disabled={!r}
                           className="h-[26px] px-2.5 rounded-full bg-white/[0.04] text-[11.5px] hover:bg-white/[0.07] disabled:opacity-50">{r?.spec.name ?? u.job_id} · {u.alias}</button>;
          })}</div>
        </div>
      )}
      {registering && run && <RegisterModel run={run} artifact={{ name: a.name, version: v.version, digest: v.digest, type: a.type, node: v.node }}
                                             onClose={() => setRegistering(false)} />}
    </>
  );
}

function ModelDetail({ model, versions, runs, onOpenRun, onOpenArtifact }: {
  model: Model; versions: ModelVersion[]; runs: Run[]; onOpenRun: (id: string) => void; onOpenArtifact: (name: string) => void;
}) {
  const { user } = useAuth();
  const mine = versions.filter((v) => v.model_id === model.id).sort((a, b) => b.version - a.version);
  const owner = !!user && model.owner_uid === user.uid;
  const [busy, setBusy] = useState<string | null>(null);
  const [armed, setArmed] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const act = async (key: string, fn: () => Promise<void>, confirm = false) => {
    if (confirm && armed !== key) { setArmed(key); setTimeout(() => setArmed((k) => (k === key ? null : k)), 3000); return; }
    setArmed(null); setBusy(key); setError(null);
    try { await fn(); } catch (e) { setError(e instanceof Error ? e.message : String(e)); } finally { setBusy(null); }
  };
  return (
    <>
      <div className="panel px-5 py-4 flex items-start gap-4 flex-wrap">
        <Package size={18} className="text-oracle-accent mt-1" />
        <div className="min-w-0 flex-1">
          <h1 className="text-[20px] font-medium tracking-tight truncate">{model.name}</h1>
          <p className="text-[12px] text-[var(--v-dim)] mt-1">{mine.length} version{mine.length === 1 ? '' : 's'} · registered {formatAgo(model.created_at_ms)}
            {model.production_version_id && ` · v${mine.find((v) => v.id === model.production_version_id)?.version ?? '?'} in production`}</p>
        </div>
        {owner && <button type="button" className={`btn ${armed === 'model' ? '!bg-rose-500/30 animate-pulse' : 'btn-ghost'}`} disabled={busy !== null}
                          onClick={() => act('model', () => deleteModel(model, versions), true)}><Trash2 size={12} />{armed === 'model' ? 'Delete the model?' : 'Delete'}</button>}
      </div>
      {error && <p className="text-[11.5px] text-[var(--v-err)] px-1">{error}</p>}
      {mine.map((v) => {
        const run = runs.find((r) => r.id === v.run_id);
        const top = Object.entries(v.summary).sort(([a], [b]) => Number(!/loss/i.test(a)) - Number(!/loss/i.test(b)) || a.localeCompare(b)).slice(0, 4);
        return (
          <div key={v.id} className="panel px-5 py-4 grid gap-3">
            <div className="flex items-center gap-2.5 flex-wrap">
              <span className="font-mono text-[15px] font-medium">v{v.version}</span>
              <span className={`h-[22px] px-2 rounded-full inline-flex items-center text-[11px] font-medium ${STAGE_STYLE[v.stage]}`}>{v.stage}</span>
              {v.artifact && <button type="button" onClick={() => onOpenArtifact(v.artifact!.name)} className="font-mono text-[11.5px] text-oracle-accent hover:underline">{v.artifact.name}:v{v.artifact.version}</button>}
              <span className="text-[11.5px] text-[var(--v-dim)]">{formatAgo(v.created_at_ms)}{v.tags.length ? ` · ${v.tags.join(', ')}` : ''}</span>
              <div className="ml-auto flex gap-1.5">
                {owner && NEXT_STAGES[v.stage].map((next) => (
                  <button key={next} type="button" className="btn !h-7 text-[11.5px]" disabled={busy !== null}
                          onClick={() => act(`${v.id}-${next}`, () => setVersionStage(model, v, next, versions))}>
                    {busy === `${v.id}-${next}` && <Loader2 size={11} className="animate-spin" />}{next === 'archived' ? 'Archive' : next === 'candidate' ? 'Restore' : `To ${next}`}</button>))}
                {owner && <button type="button" aria-label={`Delete v${v.version}`} className={`btn !h-7 !px-2 ${armed === v.id ? '!bg-rose-500/30 animate-pulse' : 'btn-ghost'}`}
                                  disabled={busy !== null} onClick={() => act(v.id, () => deleteVersion(model, v), true)}><Trash2 size={11} /></button>}
              </div>
            </div>
            {top.length > 0 && (
              <div className="grid grid-cols-[repeat(auto-fill,minmax(140px,1fr))] gap-2">
                {top.map(([k, val]) => <div key={k} className="rounded-[14px] bg-white/[0.025] px-3 py-2"><div className="text-[10.5px] text-[var(--v-dim)] truncate">{k}</div>
                  <div className="text-[15px] font-light">{fmtValue(val)}</div></div>)}
              </div>
            )}
            <div className="flex items-center gap-3 text-[11.5px] text-[var(--v-dim)]">
              <button type="button" className="hover:text-oracle-text disabled:opacity-50" disabled={!run} onClick={() => onOpenRun(v.run_id)}>From {run?.spec.name ?? v.run_id}</button>
              {v.weights_path && <span className="font-mono truncate">{v.weights_path}</span>}
              {v.notes && <span className="truncate">“{v.notes}”</span>}
            </div>
          </div>
        );
      })}
    </>
  );
}
