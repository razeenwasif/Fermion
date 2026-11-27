// Register a model version: an artifact version (and the run that made it) joins a model in the
// registry as a candidate. Opened from a finished run (pick one of its artifacts) or from an
// artifact version in the Models tab.

import { useMemo, useState } from 'react';
import { createPortal } from 'react-dom';
import { Loader2, Package, X } from 'lucide-react';
import type { Run } from '../../lib/runs';
import { registerModelVersion, useModels, type ArtifactRef } from '../../lib/models';
import { artifactsOfRun, fmtBytes, useArtifacts } from '../../lib/artifacts';
import { useAuth } from '../../lib/auth';

const NEW = '__new__';

export function RegisterModel({ run, artifact, onClose, onDone }: {
  run: Run; artifact?: ArtifactRef | null; onClose: () => void; onDone?: () => void;
}) {
  const { user } = useAuth();
  const { models } = useModels();
  const { artifacts } = useArtifacts();
  const own = useMemo(() => models.filter((m) => user && m.owner_uid === user.uid), [models, user]);
  const logged = useMemo(() => artifactsOfRun(artifacts, run.id), [artifacts, run.id]);
  const options: ArtifactRef[] = artifact ? [artifact] : logged.map(({ artifact: a, version: v }) =>
    ({ name: a.name, version: v.version, digest: v.digest, type: a.type, node: v.node }));
  const [picked, setPicked] = useState<string | null>(null);
  const chosen = options.find((o) => `${o.name}:v${o.version}` === picked) ?? options.find((o) => o.type === 'model') ?? options[0] ?? null;
  const chosenSize = chosen ? logged.find((l) => l.artifact.name === chosen.name && l.version.version === chosen.version)?.version.size ?? null : null;
  const [modelId, setModelId] = useState<string>(own[0]?.id ?? NEW);
  const [name, setName] = useState(artifact?.name ?? run.cluster.tracked?.project ?? run.spec.name.split(' · ')[0]);
  const [notes, setNotes] = useState('');
  const [tags, setTags] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const creating = modelId === NEW || !own.some((m) => m.id === modelId);

  const submit = async () => {
    setBusy(true); setError(null);
    try {
      await registerModelVersion({
        model: creating ? null : own.find((m) => m.id === modelId) ?? null, newModelName: name, run,
        artifact: chosen, notes: notes.trim(), tags: tags.split(',').map((t) => t.trim()).filter(Boolean),
      });
      onDone?.();
      onClose();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
      setBusy(false);
    }
  };

  return createPortal(
    <div className="fixed inset-0 z-[200] grid place-items-center bg-black/50 backdrop-blur-md px-4" onClick={onClose}>
      <div role="dialog" aria-modal="true" aria-label="Register model" className="panel w-full max-w-[460px] p-5 grid gap-4" onClick={(e) => e.stopPropagation()}>
        <div className="flex items-center gap-2.5">
          <Package size={16} className="text-oracle-accent" />
          <h2 className="text-[14px] font-medium">Register a model version</h2>
          <button type="button" className="ml-auto text-[var(--v-dim)] hover:text-oracle-text" aria-label="Close" onClick={onClose}><X size={15} /></button>
        </div>

        <label className="grid gap-1.5"><span className="caps">Artifact</span>
          {options.length ? (
            <select className="field" value={chosen ? `${chosen.name}:v${chosen.version}` : ''} onChange={(e) => setPicked(e.target.value)} disabled={!!artifact}>
              {options.map((o) => <option key={`${o.name}:v${o.version}`} value={`${o.name}:v${o.version}`}>{o.name}:v{o.version} · {o.type}</option>)}
            </select>
          ) : <span className="text-[12px] text-[var(--v-dim)]">This run logged no artifacts, so only its results are registered. Log the weights with <span className="font-mono">wandb.log_artifact</span> to register them.</span>}
          {chosen && <span className="text-[11px] text-[var(--v-dim)]">
            {chosenSize !== null ? `${fmtBytes(chosenSize)}, on` : 'On'} {chosen.node ?? run.pod_id}; the files stay there and download from Models › Artifacts.</span>}
        </label>

        <label className="grid gap-1.5"><span className="caps">Model</span>
          <select className="field" value={creating ? NEW : modelId} onChange={(e) => setModelId(e.target.value)}>
            {own.map((m) => <option key={m.id} value={m.id}>{m.name} · next v{m.latest_version + 1}</option>)}
            <option value={NEW}>New model…</option>
          </select>
          {creating && <input className="field" value={name} onChange={(e) => setName(e.target.value)} placeholder="Model name" />}
        </label>
        <label className="grid gap-1.5"><span className="caps">Notes · tags</span>
          <input className="field" value={notes} onChange={(e) => setNotes(e.target.value)} placeholder="What's different about this one" />
          <input className="field" value={tags} onChange={(e) => setTags(e.target.value)} placeholder="tags, comma separated" />
        </label>
        {error && <p className="text-[11.5px] text-[var(--v-err)]">{error}</p>}
        <div className="flex gap-2 justify-end">
          <button type="button" className="btn btn-ghost" onClick={onClose}>Cancel</button>
          <button type="button" className="btn btn-primary" disabled={busy || (creating && !name.trim())} onClick={submit}>
            {busy && <Loader2 size={12} className="animate-spin" />}Register as candidate
          </button>
        </div>
      </div>
    </div>,
    document.body,
  );
}
