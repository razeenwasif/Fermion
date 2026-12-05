// Artifacts (docs/PHASE5.md, 5c): versioned files a job logs with fermion_track
// (`wandb.log_artifact`). The coordinator gives each name versions v0, v1, … by
// content, moves the `latest` alias and your own (e.g. "best"), and publishes:
//   /artifacts/{name}                 versions, aliases, the runs that made and used it
//   /artifact_files/{name}~v{n}       one version's files (path, size, sha256)
// The files stay on the node that made them; download one with downloadArtifact
// (lib/jobs.ts).

import { useEffect, useMemo, useState } from 'react';
import { Timestamp, collection, doc, onSnapshot } from 'firebase/firestore';
import { db } from '../firebase';
import { useAuth } from './auth';
import { apiFetch, isDirectMode } from './mode';
import { useDirectState } from './directStream';

export interface ArtifactVersion {
  version: number; digest: string; job_id: string; run_name: string | null; node: string | null;
  size: number; file_count: number; description: string | null; metadata: Record<string, unknown>;
  aliases: string[]; created_ms: number;
}
export interface Artifact {
  name: string; type: string;
  aliases: Record<string, number>;          // alias → version
  latest: number | null;
  versions: ArtifactVersion[];               // newest first
  used_by: { job_id: string; alias: string }[];
  updated_ms: number;
}
export interface ArtifactFile { path: string; size: number; sha256: string }

const ms = (v: unknown) => (typeof v === 'number' ? v : v instanceof Timestamp ? v.toMillis() : 0);

const toArtifact = (d: Record<string, unknown>): Artifact => ({
  name: String(d.name ?? ''), type: String(d.type ?? 'dataset'),
  aliases: (d.aliases ?? {}) as Record<string, number>, latest: typeof d.latest === 'number' ? d.latest : null,
  versions: (Array.isArray(d.versions) ? d.versions : []).map((raw) => {
    const v = raw as Record<string, unknown>;
    return {
      version: Number(v.version), digest: String(v.digest ?? ''), job_id: String(v.job_id ?? ''),
      run_name: (v.run_name as string) ?? null, node: (v.node as string) ?? null, size: Number(v.size) || 0,
      file_count: Number(v.file_count) || 0, description: (v.description as string) ?? null,
      metadata: (v.metadata ?? {}) as Record<string, unknown>, aliases: Array.isArray(v.aliases) ? v.aliases.map(String) : [],
      created_ms: ms(v.created_at),
    };
  }),
  used_by: Array.isArray(d.used_by) ? (d.used_by as { job_id: string; alias: string }[]) : [],
  updated_ms: ms(d.updated_at),
});

/** Sample data for the design preview (design/preview), which has no Firestore. */
export const sampleArtifacts: Artifact[] = [];
export const sampleArtifactFiles = new Map<string, ArtifactFile[]>();

/** Every artifact, most recently updated first. */
export function useArtifacts(): { artifacts: Artifact[]; loading: boolean; error: string | null } {
  const { user } = useAuth();
  const direct = isDirectMode();
  const directState = useDirectState(direct);
  const [state, setState] = useState<{ artifacts: Artifact[]; loading: boolean; error: string | null }>({ artifacts: [], loading: true, error: null });
  useEffect(() => {
    if (direct || !user) return;
    return onSnapshot(collection(db, 'artifacts'), (snap) => {
      const artifacts = snap.docs.map((d) => toArtifact(d.data())).sort((a, b) => b.updated_ms - a.updated_ms);
      setState({ artifacts, loading: false, error: null });
    }, (e) => setState({ artifacts: [], loading: false, error: e.message }));
  }, [direct, user]);
  const directArtifacts = useMemo(
    () => (direct ? directState.artifacts.map((d) => toArtifact(d)).sort((a, b) => b.updated_ms - a.updated_ms) : []),
    [direct, directState.artifacts],
  );
  if (sampleArtifacts.length) return { artifacts: sampleArtifacts, loading: false, error: null };
  if (direct) return { artifacts: directArtifacts, loading: directState.loading, error: directState.error };
  return user ? state : { artifacts: [], loading: false, error: null };
}

/** One version's files. */
export function useArtifactFiles(name: string | null, version: number | null): { files: ArtifactFile[]; truncated: boolean } | null {
  const direct = isDirectMode();
  const [state, setState] = useState<{ key: string; files: ArtifactFile[]; truncated: boolean } | null>(null);
  const key = name !== null && version !== null ? `${name}~v${version}` : '';
  useEffect(() => {
    if (!key) return;
    if (direct) {
      let alive = true;
      apiFetch(`/v1/ui/artifacts/${encodeURIComponent(name as string)}/v${version}/files`)
        .then((r) => r.json())
        .then((d: { files?: ArtifactFile[]; truncated?: boolean }) => {
          if (alive) setState({ key, files: Array.isArray(d.files) ? d.files : [], truncated: !!d.truncated });
        })
        .catch(() => {
          if (alive) setState({ key, files: [], truncated: false });
        });
      return () => { alive = false; };
    }
    return onSnapshot(doc(db, 'artifact_files', key), (snap) => {
      const d = snap.data();
      setState({ key, files: Array.isArray(d?.files) ? d.files : [], truncated: !!d?.truncated });
    }, () => setState({ key, files: [], truncated: false }));
  }, [direct, key, name, version]);
  const sample = key ? sampleArtifactFiles.get(key) : undefined;
  if (sample) return { files: sample, truncated: false };
  return state && state.key === key ? state : null;
}

/** The artifact versions a run logged. */
export const artifactsOfRun = (artifacts: Artifact[], runId: string): { artifact: Artifact; version: ArtifactVersion }[] =>
  artifacts.flatMap((a) => a.versions.filter((v) => v.job_id === runId).map((version) => ({ artifact: a, version })));

export const fmtBytes = (n: number) => (n < 1024 ? `${n} B` : n < 1048576 ? `${(n / 1024).toFixed(1)} KB` : n < 1073741824 ? `${(n / 1048576).toFixed(1)} MB` : `${(n / 1073741824).toFixed(2)} GB`);
