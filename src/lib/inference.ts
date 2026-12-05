// Inference on the home cluster (phase 3 of docs/DUET_MERGE.md). The
// coordinator publishes everything to /inference/state: the GGUF models on
// each node, serving plans for each model at a few context sizes (single
// node or split across two), what is being served and its endpoint, and
// downloads in progress. The owner asks it to serve, stop or download
// through /inference_requests (cluster/nexus_cluster/server/bridge.py).

import { useEffect, useMemo, useState } from 'react';
import { addDoc, collection, deleteDoc, doc, onSnapshot, serverTimestamp, Timestamp } from 'firebase/firestore';
import { db } from '../firebase';
import { useAuth } from './auth';
import { apiFetch, isDirectMode } from './mode';
import { refreshDirectSnapshot, useDirectState } from './directStream';

export interface CatalogModel {
  id: string; file: string; name: string; architecture: string; quantization: string;
  size_gb: number; layers: number; context_length: number; nodes: string[];
}
/** What a model is for, for grouping the Models list. Read from its name, file and architecture: GGUF headers
 *  don't say. Groups are listed in this order; `tag` names a specialist's speciality. */
export type ModelGroupId = 'general' | 'reasoning' | 'code' | 'math' | 'vision' | 'specialist' | 'embedding';
export const MODEL_GROUPS: { id: ModelGroupId; label: string; note?: string }[] = [
  { id: 'general', label: 'General & agents' },
  { id: 'reasoning', label: 'Reasoning' },
  { id: 'code', label: 'Code' },
  { id: 'math', label: 'Math' },
  { id: 'vision', label: 'Vision & documents',
    note: "Image input needs the model's vision projector, which Fermion doesn't download yet, so these take text only for now." },
  { id: 'specialist', label: 'Specialists' },
  { id: 'embedding', label: 'Embeddings', note: 'These make embeddings, not chat replies.' },
];
const GROUP_RULES: [RegExp, ModelGroupId, string?][] = [
  [/embed/, 'embedding'],
  [/shield|guard/, 'specialist', 'safety'],
  [/translat/, 'specialist', 'translation'],
  [/medgemma|medical|meditron/, 'specialist', 'medical'],
  [/function/, 'specialist', 'tool calls'],
  [/code|coder|sql|devstral/, 'code'],
  [/math/, 'math'],
  [/ocr|bonsai|llava|vision|[-_ ]vl([-_ .]|$)/, 'vision'],
  [/(^|[-_ ])r1([-_ ]|$)|reason|think|qwq|decider/, 'reasoning'],
];
export function modelGroup(m: Pick<CatalogModel, 'name' | 'file' | 'architecture'>): { group: ModelGroupId; tag?: string } {
  const text = `${m.name} ${m.file} ${m.architecture}`.toLowerCase();
  const hit = GROUP_RULES.find(([re]) => re.test(text));
  return hit ? { group: hit[1], tag: hit[2] } : { group: 'general' };
}
/** The name to list a model by: an Ollama download's own name (its GGUF header often says something vaguer, like
 *  "defog" for sqlcoder), otherwise the header's. */
export const modelLabel = (m: Pick<CatalogModel, 'name' | 'file'>): string =>
  /-latest\.gguf$/.test(m.file) ? m.file.replace(/-latest\.gguf$/, '') : m.name;

export interface MemoryUse { node_id: string; weights_gb: number; kv_cache_gb: number; capacity_gb: number }
export interface LayerSpan { node_id: string; first: number; last: number }
export interface InferencePlan {
  id: string; kind: 'single' | 'split'; title: string; quantization: string; weights_gb: number; rationale: string;
  fits: boolean; recommended: boolean; tokens_per_second: number; time_to_first_token_s: number;
  layers: LayerSpan[]; memory: MemoryUse[]; missing_tools: string[];
}
export interface ServingState {
  status: 'queued' | 'loading' | 'ready' | 'failed'; model: string; plan_id: string; endpoint: string;
  api_key: string;   // this serve's own key for the endpoint (Authorization: Bearer)
  endpoint_tailscale?: string;   // the same over Tailscale, when the serving node has it
  detail: string; job_ids: string[]; context: number;
}
export interface ModelDownload {
  file: string; url: string; state: 'downloading' | 'done' | 'failed'; done_gb: number; total_gb: number | null;
  error: string; started_at: number; finished_at: number | null;
}
/** One endpoint for every model (cluster/nexus_cluster/server/gateway.py): the model served on the cluster
 *  and the OpenRouter models you added, at one address with one key that stays the same. */
export interface RemoteModel { id: string; name: string; context: number | null; today: number; free: boolean }
export interface GatewayState {
  path: string; endpoint?: string; endpoint_tailscale?: string; key: string; cluster_model: string | null;
  openrouter: { connected: boolean; error: string | null; has_key: boolean; daily_limit: number | null };
  remote: RemoteModel[];
}
/** Diffuse's image server (cluster/nexus_cluster/server/images.py): Proton's node graphs, run with diffusers on a GPU
 *  node and reached at /img/v1 through the same gateway and key as /llm/v1. */
export interface ImageModel { name: string; family?: string | null; bytes: number }
export interface ImageModels { checkpoints: ImageModel[]; loras: ImageModel[]; vaes: ImageModel[]; upscalers: ImageModel[] }
export interface ImagesState {
  serving: { status: 'queued' | 'loading' | 'ready' | 'failed'; node: string; detail: string; job_ids: string[] } | null;
  nodes: string[];                        // nodes with the image server's environment (deploy.sh diffuse)
  port: number;
  models: Record<string, ImageModels>;    // node → its image models
  /** How plain prompts for Ideogram 4 become its JSON captions: Ideogram's magic prompt when its key is on the
   *  coordinator, else the model served on the cluster (server/magic_prompt.py). */
  magic_prompt?: { ideogram_key: boolean; fallback: string | null } | null;
}
export type ImageFolder = 'checkpoints' | 'loras' | 'vaes' | 'upscalers';
export interface InferenceState {
  models: CatalogModel[];
  plans: Record<string, Record<string, InferencePlan[]>>;   // model id → context → plans
  contexts: number[];
  serving: ServingState | null;
  downloads: Record<string, ModelDownload[]>;               // node → downloads
  tools: Record<string, Record<string, string | null>>;     // node → llama-server / rpc-server → path
  gateway: GatewayState | null;
  images: ImagesState | null;
  updatedMs: number;
}

function toInferenceState(d: Record<string, unknown> | null | undefined): InferenceState | null {
  if (!d) return null;
  const rawUpdated = d.updated_at;
  const updatedMs = typeof rawUpdated === 'number'
    ? rawUpdated
    : rawUpdated instanceof Timestamp
      ? rawUpdated.toMillis()
      : 0;
  return {
    models: (d.models ?? []) as CatalogModel[],
    plans: (d.plans ?? {}) as Record<string, Record<string, InferencePlan[]>>,
    contexts: (d.contexts ?? []) as number[],
    serving: (d.serving ?? null) as ServingState | null,
    downloads: (d.downloads ?? {}) as Record<string, ModelDownload[]>,
    tools: (d.tools ?? {}) as Record<string, Record<string, string | null>>,
    gateway: (d.gateway ?? null) as GatewayState | null,
    images: (d.images ?? null) as ImagesState | null,
    updatedMs,
  };
}

/** Live /inference/state. `state` is null until the coordinator has published (or you can't read it). */
export function useInference(): { state: InferenceState | null; loading: boolean; error: string | null } {
  const { user } = useAuth();
  const direct = isDirectMode();
  const directState = useDirectState(direct);
  const [state, setState] = useState<InferenceState | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    if (direct || !user) return;
    return onSnapshot(doc(db, 'inference', 'state'), (snap) => {
      setState(toInferenceState(snap.data()));
      setLoading(false); setError(null);
    }, (e) => { setError(e.message); setLoading(false); });
  }, [direct, user]);
  const directInf = useMemo(() => (direct ? toInferenceState(directState.inference) : null), [direct, directState.inference]);
  if (direct) {
    return { state: directInf, loading: directState.loading, error: directState.error };
  }
  return { state, loading: user ? loading : false, error };
}

export type InferenceRequest =
  | { kind: 'serve'; model: string; plan: string; context: number }
  | { kind: 'stop' }
  | { kind: 'download'; node: string; url: string; into?: ImageFolder }
  | { kind: 'delete'; node: string; file: string; into?: ImageFolder }
  | { kind: 'images_serve'; node: string }
  | { kind: 'images_stop' }
  | { kind: 'remote_add' | 'remote_remove'; model: string };

/** Ask the coordinator and wait for its answer. Resolves with the reason when it says no. */
export async function askCoordinator(req: InferenceRequest, uid: string): Promise<{ ok: boolean; reason: string }> {
  if (isDirectMode()) {
    try {
      const jsonInit = (body: unknown): RequestInit => ({
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
      });
      switch (req.kind) {
        case 'serve':
          await apiFetch('/v1/inference/serve', jsonInit({ model: req.model, plan: req.plan, context: req.context }));
          break;
        case 'stop':
          await apiFetch('/v1/inference/stop', { method: 'POST' });
          break;
        case 'download':
          await apiFetch('/v1/models/download', jsonInit({ node: req.node, url: req.url, into: req.into ?? null }));
          break;
        case 'delete':
          await apiFetch('/v1/inference/delete', jsonInit({ node: req.node, file: req.file, into: req.into ?? null }));
          break;
        case 'images_serve':
          await apiFetch('/v1/inference/images/serve', jsonInit({ node: req.node }));
          break;
        case 'images_stop':
          await apiFetch('/v1/inference/images/stop', { method: 'POST' });
          break;
        case 'remote_add':
          await apiFetch('/v1/inference/remote', jsonInit({ action: 'add', model: req.model }));
          break;
        case 'remote_remove':
          await apiFetch('/v1/inference/remote', jsonInit({ action: 'remove', model: req.model }));
          break;
      }
      await refreshDirectSnapshot().catch(() => {});
      return { ok: true, reason: '' };
    } catch (e) {
      return { ok: false, reason: e instanceof Error ? e.message : String(e) };
    }
  }
  const ref = await addDoc(collection(db, 'inference_requests'), { ...req, requested_by_uid: uid, requested_at: serverTimestamp(), status: 'pending' });
  try {
    return await new Promise((resolve) => {
      const timeout = setTimeout(() => { unsub(); resolve({ ok: false, reason: 'The coordinator didn’t answer in a minute. Is atlas up?' }); }, 60_000);
      const unsub = onSnapshot(ref, (snap) => {
        const d = snap.data();
        if (!d || d.status === 'pending') return;
        clearTimeout(timeout); unsub();
        resolve({ ok: d.status === 'done', reason: d.reason ?? '' });
      }, (e) => { clearTimeout(timeout); resolve({ ok: false, reason: e.message }); });
    });
  } finally {
    deleteDoc(ref).catch(() => {});
  }
}

/** The endpoint is on the home LAN over plain HTTP: reachable from the Mac app, not from the hosted (HTTPS) site. */
export const canReachEndpoint = () => typeof location !== 'undefined' && location.protocol === 'http:';

/** OpenCode's config for the one endpoint: every model it offers, under a "fermion" provider. */
export function openCodeConfig(g: GatewayState, endpoint: string): string {
  const models = Object.fromEntries([...(g.cluster_model ? [g.cluster_model] : []), ...g.remote.map((m) => m.id)]
    .map((id) => [id, { name: g.remote.find((m) => m.id === id)?.name ?? id }]));
  return JSON.stringify({
    $schema: 'https://opencode.ai/config.json',
    provider: { fermion: { npm: '@ai-sdk/openai-compatible', name: 'Fermion', options: { baseURL: endpoint, apiKey: g.key }, models } },
  }, null, 2);
}
