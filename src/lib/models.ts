// Model registry — checkpoints as first-class artefacts with a stage
// lifecycle (candidate → staging → production → archived). Backed by two
// flat top-level collections: /models/{model_id} (one doc per model
// lineage) and /model_versions/{version_id} (one doc per registered
// checkpoint, back-referencing its model via model_id). ROADMAP sketched
// versions as a subcollection; flat + back-reference matches the existing
// /runs.sweep_id pattern and avoids the collection-group index deploy
// footgun. The schema is in firebase/firestore.rules (/models, /model_versions).
//
// A version points at a logged artifact (fermion_track, docs/PHASE5.md 5c):
// its files stay on the node that made them, under that artifact version, and
// download from the Artifacts view. weights_path reads "node:name:vN" for
// display; weights_url stays null (no Storage bucket).

import { useEffect, useMemo, useState } from 'react';
import {
  collection, deleteDoc, doc, onSnapshot, runTransaction, serverTimestamp,
  Timestamp, updateDoc,
} from 'firebase/firestore';
import type { DocumentData } from 'firebase/firestore';
import { db, auth } from '../firebase';
import type { Run } from './runs';
import { apiFetch, isDirectMode } from './mode';
import { refreshDirectSnapshot, useDirectState } from './directStream';

export type ModelStage = 'candidate' | 'staging' | 'production' | 'archived';

export interface ArtifactRef { name: string; version: number; digest: string; type: string; node: string | null }

export interface ModelVersion {
  id:              string;              // Firestore doc id
  model_id:        string;
  version:         number;              // monotonic per model, never reused
  owner_uid:       string;
  created_at_ms:   number;

  run_id:          string;              // producing run (doc may be deleted later)
  pod_id:          string;
  weights_path:    string | null;       // "node:name:vN" of the artifact
  weights_url:     string | null;       // Firebase Storage URL (null: no bucket)
  artifact:        ArtifactRef | null;  // the logged artifact version this model is
  summary:         Record<string, number>;   // the run's numeric summary when it was registered, so the registry
                                             // stays meaningful after the run doc is deleted

  stage:           ModelStage;
  promoted_at_ms:  number | null;       // last stage change
  promoted_by_uid: string | null;

  notes:           string;
  tags:            string[];
}

export interface Model {
  id:                    string;        // Firestore doc id
  name:                  string;
  description:           string;
  owner_uid:             string;
  created_at_ms:         number;

  version_count:         number;        // live count (decrements on delete)
  latest_version:        number;        // high-water mark (monotonic)
  production_version_id: string | null; // denormalised for card display
  tags:                  string[];
}

// ─── Projection helpers ───────────────────────────────────────────────────
const tsToMs = (v: unknown): number | null => {
  if (!v) return null;
  if (v instanceof Timestamp) return v.toMillis();
  if (typeof v === 'object' && v && 'toMillis' in v) {
    try { return (v as Timestamp).toMillis(); } catch { return null; }
  }
  return typeof v === 'number' ? v : null;
};

const STAGES: ReadonlySet<string> = new Set(['candidate', 'staging', 'production', 'archived']);

const toModel = (id: string, raw: DocumentData): Model => ({
  id,
  name:                  raw.name ?? id,
  description:           raw.description ?? '',
  owner_uid:             raw.owner_uid ?? '',
  created_at_ms:         tsToMs(raw.created_at) ?? 0,
  version_count:         Number(raw.version_count ?? 0),
  latest_version:        Number(raw.latest_version ?? 0),
  production_version_id: raw.production_version_id ?? null,
  tags:                  Array.isArray(raw.tags) ? raw.tags : [],
});

const toVersion = (id: string, raw: DocumentData): ModelVersion => ({
  id,
  model_id:        raw.model_id ?? '',
  version:         Number(raw.version ?? 0),
  owner_uid:       raw.owner_uid ?? '',
  created_at_ms:   tsToMs(raw.created_at) ?? 0,
  run_id:          raw.run_id ?? '',
  pod_id:          raw.pod_id ?? '',
  weights_path:    raw.weights_path ?? null,
  weights_url:     raw.weights_url ?? null,
  artifact:        raw.artifact && typeof raw.artifact.name === 'string'
    ? { name: raw.artifact.name, version: Number(raw.artifact.version), digest: String(raw.artifact.digest ?? ''),
        type: String(raw.artifact.type ?? 'model'), node: raw.artifact.node ?? null } : null,
  summary:         raw.perf_metrics?.summary && typeof raw.perf_metrics.summary === 'object' ? raw.perf_metrics.summary : {},
  stage:           STAGES.has(raw.stage) ? raw.stage : 'candidate',
  promoted_at_ms:  tsToMs(raw.promoted_at),
  promoted_by_uid: raw.promoted_by_uid ?? null,
  notes:           raw.notes ?? '',
  tags:            Array.isArray(raw.tags) ? raw.tags : [],
});

// ─── Subscriptions ────────────────────────────────────────────────────────
export interface ModelsSubscription {
  models:  Model[];
  loading: boolean;
  error:   string | null;
}

/** Subscribe to all /models, newest first. */
export const useModels = (): ModelsSubscription => {
  const direct = isDirectMode();
  const directState = useDirectState(direct);
  const [state, setState] = useState<ModelsSubscription>({ models: [], loading: true, error: null });
  useEffect(() => {
    if (direct) return;
    const unsub = onSnapshot(
      collection(db, 'models'),
      (snap) => {
        const models = snap.docs.map((d) => toModel(d.id, d.data()));
        models.sort((a, b) => b.created_at_ms - a.created_at_ms);
        setState({ models, loading: false, error: null });
      },
      (err) => setState({ models: [], loading: false, error: err.message }),
    );
    return unsub;
  }, [direct]);
  const directModels = useMemo(() => {
    if (!direct) return [];
    const list = directState.models.map((d) => toModel(String(d.id ?? ''), d as DocumentData));
    list.sort((a, b) => b.created_at_ms - a.created_at_ms);
    return list;
  }, [direct, directState.models]);
  if (direct) return { models: directModels, loading: directState.loading, error: directState.error };
  return state;
};

export interface ModelVersionsSubscription {
  versions: ModelVersion[];
  loading:  boolean;
  error:    string | null;
}

/** Subscribe to ALL /model_versions in one listener; consumers group by
 *  model_id client-side. At personal scale a whole-collection listener is
 *  cheaper than one listener per expanded model card. */
export const useModelVersions = (): ModelVersionsSubscription => {
  const direct = isDirectMode();
  const directState = useDirectState(direct);
  const [state, setState] = useState<ModelVersionsSubscription>({ versions: [], loading: true, error: null });
  useEffect(() => {
    if (direct) return;
    const unsub = onSnapshot(
      collection(db, 'model_versions'),
      (snap) => {
        const versions = snap.docs.map((d) => toVersion(d.id, d.data()));
        versions.sort((a, b) => b.version - a.version);
        setState({ versions, loading: false, error: null });
      },
      (err) => setState({ versions: [], loading: false, error: err.message }),
    );
    return unsub;
  }, [direct]);
  const directVersions = useMemo(() => {
    if (!direct) return [];
    const list = directState.model_versions.map((d) => toVersion(String(d.id ?? ''), d as DocumentData));
    list.sort((a, b) => b.version - a.version);
    return list;
  }, [direct, directState.model_versions]);
  if (direct) return { versions: directVersions, loading: directState.loading, error: directState.error };
  return state;
};

// ─── Registration ─────────────────────────────────────────────────────────
export interface RegisterVersionInput {
  /** Existing model to append to, or null to create a new lineage. */
  model:        Model | null;
  /** Name for the new model when model === null. */
  newModelName: string;
  run:          Run;
  /** The artifact version being registered (fermion_track); null registers the run's metrics only. */
  artifact:     ArtifactRef | null;
  notes:        string;
  tags:         string[];
}

/** Register an artifact a run logged as a model version (stage 'candidate').
 *  Creates the /models doc when needed; otherwise bumps latest_version /
 *  version_count inside a transaction so concurrent registrations can't
 *  mint the same version number. Returns the new version's doc id. */
export const registerModelVersion = async (input: RegisterVersionInput): Promise<string> => {
  const { run } = input;
  const summary = Object.fromEntries(
    Object.entries(run.cluster.summary)
      .filter((e): e is [string, number] => typeof e[1] === 'number' && Number.isFinite(e[1]) && !e[0].startsWith('system/'))
      .slice(0, 40),
  );
  if (isDirectMode()) {
    const res = await apiFetch('/v1/registry/versions', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        model_id: input.model ? input.model.id : null,
        new_model_name: input.model ? '' : input.newModelName.trim(),
        run_id: run.run_id,
        pod_id: run.pod_id,
        artifact: input.artifact,
        summary,
        notes: input.notes,
        tags: input.tags,
      }),
    });
    const d = (await res.json()) as { id: string };
    await refreshDirectSnapshot().catch(() => {});
    return String(d.id);
  }
  const user = auth.currentUser;
  if (!user) throw new Error('Sign in to register a model.');

  const versionRef = doc(collection(db, 'model_versions'));
  const versionBody = {
    owner_uid:      user.uid,
    created_at:     serverTimestamp(),
    run_id:         run.run_id,
    pod_id:         run.pod_id,
    weights_path:   input.artifact ? `${input.artifact.node ?? run.pod_id}:${input.artifact.name}:v${input.artifact.version}` : null,
    artifact:       input.artifact,
    weights_url:    null,
    stage:          'candidate' as ModelStage,
    promoted_at:    null,
    promoted_by_uid: null,
    perf_metrics: {
      summary,
    },
    notes: input.notes,
    tags:  input.tags,
  };

  if (input.model === null) {
    const name = input.newModelName.trim();
    if (!name) throw new Error('Model name is required.');
    const modelRef = doc(collection(db, 'models'));
    await runTransaction(db, async (tx) => {
      tx.set(modelRef, {
        name,
        description:           '',
        owner_uid:             user.uid,
        created_at:            serverTimestamp(),
        version_count:         1,
        latest_version:        1,
        production_version_id: null,
        tags:                  [],
      });
      tx.set(versionRef, { ...versionBody, model_id: modelRef.id, version: 1 });
    });
  } else {
    const modelRef = doc(db, 'models', input.model.id);
    await runTransaction(db, async (tx) => {
      const snap = await tx.get(modelRef);
      if (!snap.exists()) throw new Error('Model was deleted.');
      const next = Number(snap.data().latest_version ?? 0) + 1;
      tx.update(modelRef, {
        latest_version: next,
        version_count:  Number(snap.data().version_count ?? 0) + 1,
      });
      tx.set(versionRef, { ...versionBody, model_id: modelRef.id, version: next });
    });
  }
  return versionRef.id;
};

// ─── Stage lifecycle ──────────────────────────────────────────────────────
/** Legal next stages, keyed by current stage. archived → candidate is the
 *  "restore" path; production is exited only via archive. */
export const NEXT_STAGES: Record<ModelStage, ModelStage[]> = {
  candidate:  ['staging', 'archived'],
  staging:    ['production', 'archived'],
  production: ['archived'],
  archived:   ['candidate'],
};

/** Move a version to `next`. Promoting to production auto-archives the
 *  model's current production version (one production per model) and
 *  repoints model.production_version_id; archiving the production version
 *  clears the pointer. Stage stamps (promoted_at / promoted_by_uid) are
 *  written on every transition. */
export const setVersionStage = async (
  model: Model,
  version: ModelVersion,
  next: ModelStage,
  allVersions: ModelVersion[],
): Promise<void> => {
  if (!NEXT_STAGES[version.stage].includes(next)) {
    throw new Error(`Illegal transition ${version.stage} → ${next}.`);
  }
  if (isDirectMode()) {
    await apiFetch(`/v1/registry/versions/${encodeURIComponent(version.id)}/stage`, {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ stage: next }),
    });
    await refreshDirectSnapshot().catch(() => {});
    return;
  }
  const user = auth.currentUser;
  if (!user) throw new Error('Sign in to change stages.');

  const stamp = { promoted_at: serverTimestamp(), promoted_by_uid: user.uid };

  if (next === 'production') {
    const current = allVersions.find(
      (v) => v.model_id === model.id && v.stage === 'production' && v.id !== version.id,
    );
    if (current) {
      await updateDoc(doc(db, 'model_versions', current.id), { stage: 'archived', ...stamp });
    }
    await updateDoc(doc(db, 'model_versions', version.id), { stage: 'production', ...stamp });
    await updateDoc(doc(db, 'models', model.id), { production_version_id: version.id });
    return;
  }

  await updateDoc(doc(db, 'model_versions', version.id), { stage: next, ...stamp });
  if (version.stage === 'production') {
    await updateDoc(doc(db, 'models', model.id), { production_version_id: null });
  }
};

// ─── Deletion ─────────────────────────────────────────────────────────────
/** Delete one version. Decrements version_count (latest_version stays —
 *  version numbers are never reused) and clears the production pointer if
 *  this version held it. */
export const deleteVersion = async (model: Model, version: ModelVersion): Promise<void> => {
  if (isDirectMode()) {
    await apiFetch(`/v1/registry/versions/${encodeURIComponent(version.id)}`, { method: 'DELETE' });
    await refreshDirectSnapshot().catch(() => {});
    return;
  }
  await deleteDoc(doc(db, 'model_versions', version.id));
  const patch: Record<string, unknown> = {
    version_count: Math.max(0, model.version_count - 1),
  };
  if (model.production_version_id === version.id) patch.production_version_id = null;
  await updateDoc(doc(db, 'models', model.id), patch);
};

/** Delete a model + cascade to its versions (children first, mirroring
 *  deleteSweep — failures on individual children are swallowed so one
 *  orphan doesn't block the parent delete). */
export const deleteModel = async (model: Model, versions: ModelVersion[]): Promise<void> => {
  if (isDirectMode()) {
    await apiFetch(`/v1/registry/models/${encodeURIComponent(model.id)}`, { method: 'DELETE' });
    await refreshDirectSnapshot().catch(() => {});
    return;
  }
  await Promise.allSettled(
    versions
      .filter((v) => v.model_id === model.id)
      .map((v) => deleteDoc(doc(db, 'model_versions', v.id))),
  );
  await deleteDoc(doc(db, 'models', model.id));
};
