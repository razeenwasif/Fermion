// Models: the artifacts jobs logged (fermion_track's log_artifact: versions, aliases, the run that
// made each one and the runs that used it, files, download) and the model registry built on them
// (each model version is an artifact version, moved candidate → staging → production).

import { useState } from 'react';
import { Download, Loader2, Package, Search, Trash2 } from 'lucide-react';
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
import { EmptyState } from '../shell/EmptyState';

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
    <div className="flex-1 min-h-0 grid gap-3 lg:grid-cols-[300px_minmax(0,1fr)] overflow-y-auto lg:overflow-hidden no-scrollbar">
      <aside className="panel flex flex-col min-h-0 p-2">
        <div className="flex items-center gap-2 px-2 pt-1.5 pb-2.5"><h2 className="text-[13px] font-semibold">Models</h2></div>
        <label className="search mx-1 mb-2">
          <Search size={12} className="flex-none" />
          <input value={query} onChange={(e) => setQuery(e.target.value)} placeholder="Name or type" />
        </label>
        <div className="flex-1 min-h-0 overflow-y-auto no-scrollbar grid content-start auto-rows-max gap-0.5">
          <div className="section-label px-2.5 pt-2 pb-1.5">Registry</div>
          {shownModels.map((m) => (
            <ListItem key={m.id} on={current?.kind === 'model' && current.id === m.id} onClick={() => setPick({ kind: 'model', id: m.id })}
                      title={m.name} sub={`${m.version_count} version${m.version_count === 1 ? '' : 's'}${m.production_version_id ? ' · in production' : ''}`} />
          ))}
          {shownModels.length === 0 && <p className="px-3 pb-2 text-[11.5px] text-[var(--v-dim)]">Register an artifact to start a model.</p>}
          <div className="section-label px-2.5 pt-4 pb-1.5">Artifacts</div>
          {shownArtifacts.map((a) => (
            <ListItem key={a.name} on={current?.kind === 'artifact' && current.name === a.name} onClick={() => setPick({ kind: 'artifact', name: a.name })}
                      title={a.name} badge={a.type} sub={`${a.versions.length} version${a.versions.length === 1 ? '' : 's'} · ${formatAgo(a.updated_ms)}`} />
          ))}
          {!loading && shownArtifacts.length === 0 && <p className="px-3 text-[11.5px] text-[var(--v-dim)]">Jobs log artifacts with <span className="font-mono">wandb.log_artifact</span>.</p>}
        </div>
      </aside>

      <main className="grid content-start auto-rows-max gap-3 min-h-0 overflow-y-auto no-scrollbar">
        {artifact ? <ArtifactDetail key={artifact.name} artifact={artifact} runs={runs} pods={pods} onOpenRun={onOpenRun} />
          : model ? <ModelDetail key={model.id} model={model} versions={versions} runs={runs} onOpenRun={onOpenRun}
                                 onOpenArtifact={(name) => setPick({ kind: 'artifact', name })} />
          : loading ? <EmptyState icon={Loader2} spin title="Loading models" />
          : <EmptyState icon={Package} title="No artifacts or models yet" message="A job logs one with fermion_track. It is versioned on the coordinator, and its files stay on the node.">
              <pre className="rounded-lg bg-[var(--v-s1)] px-3.5 py-3 text-[11px] leading-[1.65] font-mono text-oracle-muted text-left">{`art = wandb.Artifact("lora-adapter", type="model")
art.add_dir("out/adapter")
wandb.log_artifact(art, aliases=["best"])`}</pre>
            </EmptyState>}
      </main>
    </div>
  );
}

function ListItem({ on, onClick, title, sub, badge }: { on: boolean; onClick: () => void; title: string; sub: string; badge?: string }) {
  return (
    <button type="button" onClick={onClick} className={`row ${on ? 'on' : ''}`}>
      <div className="flex items-center gap-2"><span className="text-[12.5px] font-medium truncate flex-1">{title}</span>
        {badge && <span className="px-1.5 h-[18px] !leading-[18px] rounded-[5px] bg-white/[0.06] text-[11px] text-[var(--v-dim)]">{badge}</span>}</div>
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
      <div className="panel p-4 flex items-start gap-4 flex-wrap">
        <div className="min-w-0 flex-1">
          <h1 className="text-[20px] font-semibold tracking-[-0.02em] truncate">{a.name}</h1>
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
                  className={`cursor-pointer ${x.version === v.version ? 'bg-[var(--v-active)]' : 'hover:bg-[var(--v-s2)]'}`}>
                <td className="pl-4 pr-3 py-2 font-mono font-medium">v{x.version}</td>
                <td className="px-3 py-2">{x.aliases.map((al) => <span key={al} className="inline-block mr-1 px-1.5 h-[18px] !leading-[18px] rounded-[5px] bg-white/[0.06] text-[11px]">{al}</span>)}</td>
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

      <div className="panel p-4 grid gap-3">
        <div className="flex items-center gap-2 flex-wrap">
          <h3 className="text-[13px] font-semibold font-mono">{a.name}:v{v.version}</h3>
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
              <div key={k} className="rounded-lg bg-[var(--v-s2)] px-2.5 py-2 min-w-0"><div className="caps truncate">{k}</div>
                <div className="text-[12.5px] font-mono truncate" title={show(val)}>{show(val)}</div></div>))}
          </div>
        )}
        <div className="rounded-lg bg-[var(--v-sunk)] overflow-x-auto no-scrollbar">
          <table className="w-full text-[11.5px] font-mono">
            <tbody>
              {(files?.files ?? []).map((f) => (
                <tr key={f.path} className="">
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
        <div className="panel p-4">
          <h4 className="text-[13px] font-semibold">Used by</h4>
          <div className="flex flex-wrap gap-1.5 mt-2">{a.used_by.map((u, i) => {
            const r = runs.find((x) => x.id === u.job_id);
            return <button key={`${u.job_id}-${i}`} type="button" onClick={() => onOpenRun(u.job_id)} disabled={!r}
                           className="btn">{r?.spec.name ?? u.job_id} · {u.alias}</button>;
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
      <div className="panel p-4 flex items-start gap-4 flex-wrap">
        <div className="min-w-0 flex-1">
          <h1 className="text-[20px] font-semibold tracking-[-0.02em] truncate">{model.name}</h1>
          <p className="text-[12px] text-[var(--v-dim)] mt-1">{mine.length} version{mine.length === 1 ? '' : 's'} · registered {formatAgo(model.created_at_ms)}
            {model.production_version_id && ` · v${mine.find((v) => v.id === model.production_version_id)?.version ?? '?'} in production`}</p>
        </div>
        {owner && <button type="button" className={`btn ${armed === 'model' ? 'btn-armed' : 'btn-ghost'}`} disabled={busy !== null}
                          onClick={() => act('model', () => deleteModel(model, versions), true)}><Trash2 size={12} />{armed === 'model' ? 'Delete the model?' : 'Delete'}</button>}
      </div>
      {error && <p className="text-[11.5px] text-[var(--v-err)] px-1">{error}</p>}
      {mine.map((v) => {
        const run = runs.find((r) => r.id === v.run_id);
        const top = Object.entries(v.summary).sort(([a], [b]) => Number(!/loss/i.test(a)) - Number(!/loss/i.test(b)) || a.localeCompare(b)).slice(0, 4);
        return (
          <div key={v.id} className="panel p-4 grid gap-3">
            <div className="flex items-center gap-2.5 flex-wrap">
              <span className="font-mono text-[15px] font-medium">v{v.version}</span>
              <span className={`h-5 px-[7px] rounded-[5px] inline-flex items-center text-[11px] font-medium ${STAGE_STYLE[v.stage]}`}>{v.stage}</span>
              {v.artifact && <button type="button" onClick={() => onOpenArtifact(v.artifact!.name)} className="font-mono text-[11.5px] text-oracle-accent hover:underline">{v.artifact.name}:v{v.artifact.version}</button>}
              <span className="text-[11.5px] text-[var(--v-dim)]">{formatAgo(v.created_at_ms)}{v.tags.length ? ` · ${v.tags.join(', ')}` : ''}</span>
              <div className="ml-auto flex gap-1.5">
                {owner && NEXT_STAGES[v.stage].map((next) => (
                  <button key={next} type="button" className="btn" disabled={busy !== null}
                          onClick={() => act(`${v.id}-${next}`, () => setVersionStage(model, v, next, versions))}>
                    {busy === `${v.id}-${next}` && <Loader2 size={11} className="animate-spin" />}{next === 'archived' ? 'Archive' : next === 'candidate' ? 'Restore' : `To ${next}`}</button>))}
                {owner && <button type="button" aria-label={`Delete v${v.version}`} className={`btn btn-icon ${armed === v.id ? 'btn-armed' : 'btn-ghost'}`}
                                  disabled={busy !== null} onClick={() => act(v.id, () => deleteVersion(model, v), true)}><Trash2 size={11} /></button>}
              </div>
            </div>
            {top.length > 0 && (
              <div className="grid grid-cols-[repeat(auto-fill,minmax(140px,1fr))] gap-2">
                {top.map(([k, val]) => <div key={k} className="rounded-lg bg-[var(--v-s2)] px-2.5 py-2"><div className="caps truncate">{k}</div>
                  <div className="text-[15px] font-semibold">{fmtValue(val)}</div></div>)}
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
