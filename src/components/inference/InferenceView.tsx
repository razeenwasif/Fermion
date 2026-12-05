// Inference · serve a GGUF model on the cluster. Library on the left (what
// each node holds, downloads), plans in the middle (single node or split,
// memory per node in its accent, layers as a strip, speed estimates), and
// what is being served on the right, with its endpoint and a quick chat.

import { useMemo, useState } from 'react';
import type { CSSProperties } from 'react';
import { Check, Copy, Download, Loader2, Play, Plus, Send, Square, Trash2, X } from 'lucide-react';
import type { Pod } from '../../lib/fleet';
import { useAuth } from '../../lib/auth';
import { podAccent, NODE_ACCENTS } from '../../lib/nodeAccent';
import { MODEL_GROUPS, askCoordinator, canReachEndpoint, modelGroup, modelLabel, openCodeConfig, useInference, type CatalogModel, type ImageFolder, type InferencePlan, type InferenceRequest, type InferenceState } from '../../lib/inference';

const gb = (v: number) => (v >= 10 ? v.toFixed(0) : v.toFixed(1));
// Powers of two read as 4k … 128k; OpenRouter's round numbers (1,000,000) as 1M.
const FAMILY_NAMES: Record<string, string> = { sd15: 'SD 1.5', sdxl: 'SDXL', sd3: 'SD3', flux: 'FLUX.1', flux2: 'FLUX.2', ideogram4: 'Ideogram 4' };
const ctxLabel = (c: number) => (c >= 1_000_000 ? `${+(c / 1_000_000).toFixed(1)}M` : c % 1024 === 0 ? `${c / 1024}k` : c >= 1000 ? `${Math.round(c / 1000)}k` : String(c));
const STATUS: Record<string, [string, string]> = {
  queued: ['Queued', 'var(--v-warn)'], loading: ['Loading', 'var(--v-warn)'], ready: ['Ready', 'var(--v-ok)'], failed: ['Failed', 'var(--v-err)'],
};

function useCopy() {
  const [copied, setCopied] = useState<string | null>(null);
  return [copied, (key: string, text: string) => { navigator.clipboard?.writeText(text).then(() => { setCopied(key); setTimeout(() => setCopied(null), 1500); }).catch(() => {}); }] as const;
}

function PlanCard({ plan, layers, pods, busy, disabled, why, onServe, serving }: {
  plan: InferencePlan; layers: number; pods: Pod[]; busy: boolean; disabled: boolean; why: string | null; serving: boolean; onServe: () => void;
}) {
  const acc = (id: string) => podAccent(pods.find((p) => p.id === id)) ?? NODE_ACCENTS.neutral;
  return (
    <div className={`panel p-4 flex flex-col gap-3 ${plan.fits ? '' : 'opacity-70'}`}
         style={serving ? { boxShadow: `var(--v-raise), 0 0 0 1.5px ${acc(plan.layers[0]?.node_id).ink}` } : undefined}>
      <div className="flex items-center gap-2 flex-wrap">
        <span className="text-[14px] font-medium">{plan.title}</span>
        <span className="pill">{plan.kind === 'split' ? 'Split across two' : 'One node'}</span>
        {plan.recommended && <span className="pill" style={{ color: 'var(--v-ok)', background: 'rgba(143,216,181,.09)' }}>Recommended</span>}
        {!plan.fits && <span className="pill" style={{ color: 'var(--v-err)', background: 'rgba(238,154,154,.08)' }}>Doesn’t fit</span>}
        {serving && <span className="pill" style={{ color: 'var(--v-ok)' }}>Serving</span>}
      </div>
      <p className="text-[12px] text-oracle-muted leading-relaxed -mt-1">{plan.rationale}</p>

      {/* the model's layers, coloured by the node that holds them */}
      <div>
        <div className="flex h-3 rounded-full overflow-hidden bg-white/[0.04] shadow-[var(--v-sink)]">
          {plan.layers.map((l) => (
            <div key={l.node_id} title={`${l.node_id}: layers ${l.first}–${l.last}`}
                 style={{ width: `${((l.last - l.first + 1) / Math.max(1, layers)) * 100}%`, background: `linear-gradient(90deg, ${acc(l.node_id).hex}aa, ${acc(l.node_id).ink})` }} />
          ))}
        </div>
        <div className="flex justify-between mt-1 text-[10.5px] font-mono text-[var(--v-dim)]">
          {plan.layers.map((l) => <span key={l.node_id} style={{ color: acc(l.node_id).ink }}>{l.node_id} · layers {l.first}–{l.last}</span>)}
        </div>
      </div>

      <div className="grid gap-2">
        {plan.memory.map((m) => {
          const a = acc(m.node_id), cap = Math.max(0.1, m.capacity_gb), over = m.weights_gb + m.kv_cache_gb > cap;
          return (
            <div key={m.node_id}>
              <div className="flex text-[11.5px] mb-1"><span style={{ color: a.ink }}>{m.node_id}</span>
                <span className={`ml-auto font-mono ${over ? 'text-[var(--v-err)]' : 'text-oracle-muted'}`}>{gb(m.weights_gb)} weights + {gb(m.kv_cache_gb)} cache / {gb(cap)} GB</span></div>
              <div className="flex h-1.5 rounded-full overflow-hidden bg-white/[0.05]">
                <i style={{ width: `${Math.min(100, (m.weights_gb / cap) * 100)}%`, background: a.hex }} />
                <i style={{ width: `${Math.max(0, Math.min(100 - (m.weights_gb / cap) * 100, (m.kv_cache_gb / cap) * 100))}%`, background: `${a.hex}66` }} />
              </div>
            </div>
          );
        })}
      </div>

      <div className="flex items-end gap-5">
        <div><div className="caps">Speed (estimate)</div><div className="text-[20px] font-light tracking-tight">{plan.tokens_per_second.toFixed(0)}<small className="text-[11px] text-[var(--v-dim)] ml-1">tok/s</small></div></div>
        <div><div className="caps">First token</div><div className="text-[20px] font-light tracking-tight">{plan.time_to_first_token_s.toFixed(1)}<small className="text-[11px] text-[var(--v-dim)] ml-1">s</small></div></div>
        <div className="ml-auto flex flex-col items-end gap-1">
          <button type="button" className="btn btn-primary" disabled={disabled} onClick={onServe} title={why ?? undefined}>
            {busy ? <Loader2 size={13} className="animate-spin" /> : <Play size={13} />}Serve
          </button>
          {why && <span className="text-[10.5px] text-[var(--v-dim)] max-w-[220px] text-right">{why}</span>}
        </div>
      </div>
    </div>
  );
}

function TryIt({ endpoint, model, apiKey }: { endpoint: string; model: string; apiKey: string }) {
  const [prompt, setPrompt] = useState('');
  const [reply, setReply] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const send = async () => {
    if (!prompt.trim() || busy) return;
    setBusy(true); setReply(null);
    try {
      const r = await fetch(`${endpoint}/chat/completions`, { method: 'POST', headers: { 'Content-Type': 'application/json', ...(apiKey ? { Authorization: `Bearer ${apiKey}` } : {}) },
        body: JSON.stringify({ model, messages: [{ role: 'user', content: prompt.trim() }], max_tokens: 256 }) });
      const d = await r.json();
      setReply(d.choices?.[0]?.message?.content ?? JSON.stringify(d).slice(0, 400));
    } catch (e) { setReply(`Couldn’t reach ${endpoint}: ${e instanceof Error ? e.message : String(e)}`); }
    finally { setBusy(false); }
  };
  return (
    <div className="grid gap-2">
      <span className="caps">Try it</span>
      <div className="flex gap-2">
        <input className="field" value={prompt} onChange={(e) => setPrompt(e.target.value)} placeholder="Say hello" onKeyDown={(e) => { if (e.key === 'Enter') send(); }} />
        <button type="button" className="btn w-9 px-0 flex-none" onClick={send} disabled={busy || !prompt.trim()} aria-label="Send">{busy ? <Loader2 size={13} className="animate-spin" /> : <Send size={13} />}</button>
      </div>
      {reply !== null && <div className="rounded-xl bg-black/25 shadow-[var(--v-sink)] px-3 py-2.5 text-[12.5px] leading-relaxed whitespace-pre-wrap max-h-[220px] overflow-y-auto no-scrollbar">{reply}</div>}
    </div>
  );
}

/** `sample` replaces the live state (design/preview only). */
export function InferenceView({ pods, sample }: { pods: Pod[]; sample?: InferenceState }) {
  const { user, isAdmin } = useAuth();
  const live = useInference();
  const { state, loading, error } = sample ? { state: sample, loading: false, error: null } : live;
  const [modelId, setModelId] = useState<string | null>(null);
  const [ctx, setCtx] = useState(8192);
  const [busy, setBusy] = useState<string | null>(null);   // which action is in flight
  const [message, setMessage] = useState<{ ok: boolean; text: string } | null>(null);
  const [url, setUrl] = useState('');
  const [dlNode, setDlNode] = useState<string | null>(null);
  const [copied, copy] = useCopy();
  const [remoteId, setRemoteId] = useState('');
  const [source, setSource] = useState<'hf' | 'ollama'>('hf');   // where Download a model gets it from
  const [into, setInto] = useState<ImageFolder>('checkpoints');  // which image folder a .safetensors goes to
  const [imgNode, setImgNode] = useState<string | null>(null);
  // Delete asks twice: the first click arms it for 3 s ("Click again"), the second sends it.
  const [armed, setArmed] = useState<string | null>(null);
  const arm = (key: string, go: () => void) => {
    if (armed === key) { setArmed(null); go(); return; }
    setArmed(key);
    setTimeout(() => setArmed((a) => (a === key ? null : a)), 3000);
  };

  const serving = state?.serving ?? null;
  const model: CatalogModel | null = useMemo(() => {
    const ms = state?.models ?? [];
    return ms.find((m) => m.id === modelId) ?? ms.find((m) => m.id === serving?.model) ?? ms[0] ?? null;
  }, [state, modelId, serving]);
  const contexts = model ? Object.keys(state?.plans[model.id] ?? {}).map(Number).sort((a, b) => a - b) : [];
  const shownCtx = contexts.includes(ctx) ? ctx : contexts.filter((c) => c <= ctx).pop() ?? contexts[0];
  const plans = model && shownCtx ? state?.plans[model.id]?.[String(shownCtx)] ?? [] : [];
  const nodes = pods;
  const target = dlNode ?? nodes.find((p) => p.status !== 'offline')?.id ?? null;
  const acc = (id: string) => podAccent(pods.find((p) => p.id === id)) ?? NODE_ACCENTS.neutral;

  const ask = async (key: string, req: InferenceRequest, done: string) => {
    if (!user) return;
    setBusy(key); setMessage(null);
    const r = await askCoordinator(req, user.uid);
    setBusy(null);
    setMessage(r.ok ? { ok: true, text: done } : { ok: false, text: r.reason || 'The coordinator said no.' });
  };
  const blocked = !user ? 'Sign in first.' : !isAdmin ? 'Only the cluster owner can serve models.' : null;

  if (loading) return <div className="panel flex-1 grid place-items-center text-sm text-[var(--v-dim)]">Loading…</div>;
  if (!state) {
    return (
      <div className="panel flex-1 grid place-items-center text-center px-6">
        <div><p className="text-[14px] font-medium">No inference data yet</p>
          <p className="text-[12.5px] text-[var(--v-dim)] mt-1.5 max-w-[420px]">{error ? `Couldn’t read it: ${error}` : 'The coordinator on atlas publishes the model library and plans here. If this stays empty, check that it is running with the Firestore bridge.'}</p></div>
      </div>
    );
  }
  const gw = state.gateway;
  const imgs = state.images;
  const imgServing = imgs?.serving ?? null;
  const imgTarget = imgNode ?? imgs?.nodes.find((n) => pods.find((p) => p.id === n)?.status !== 'offline') ?? null;
  const limit = gw?.openrouter.daily_limit ?? null;
  // Hugging Face: a .gguf URL. Ollama: a library name like qwen3:8b, fetched as ollama:<name> (agent/ollama.py).
  const want = url.trim();
  // A .safetensors (or .pth, .ckpt…) is an image model for Diffuse: it goes into the folder picked below.
  const imageFile = source === 'hf' && /^https:\/\/\S+\.(safetensors|ckpt|pth|pt|bin)(\?\S*)?$/i.test(want);
  // A whole repo (https://huggingface.co/<owner>/<repo>) is a diffusers pipeline, such as FLUX.2 klein: a checkpoint.
  const imageRepo = source === 'hf' && /^https:\/\/huggingface\.co\/[\w.-]+\/[\w.-]+\/?(tree\/[\w.-]+\/?)?$/.test(want);
  const validDl = source === 'hf' ? /^https:\/\/\S+\.gguf(\?\S*)?$/i.test(want) || imageFile || imageRepo
    : /^(?:(?:https?:\/\/)?(?:www\.)?ollama\.com\/)?(?:[a-z0-9][a-z0-9._-]*\/)?[a-z0-9][a-z0-9._-]*(?::[A-Za-z0-9][A-Za-z0-9._-]*)?$/.test(want);
  const dlUrl = source === 'ollama' ? `ollama:${want}` : want;
  const downloads = Object.entries(state.downloads).flatMap(([node, ds]) => ds.map((d) => ({ node, ...d })));
  const servingPlan = serving ? (state.plans[serving.model]?.[String(serving.context)] ?? Object.values(state.plans[serving.model] ?? {}).flat()).find((p) => p.id === serving.plan_id) : undefined;
  const curl = serving?.endpoint ? `curl ${serving.endpoint}/chat/completions \\\n  -H 'Authorization: Bearer ${serving.api_key || '<key>'}' \\\n  -H 'Content-Type: application/json' \\\n  -d '{"model":"${serving.model}","messages":[{"role":"user","content":"Hello"}]}'` : '';

  return (
    <div className="flex-1 min-h-0 grid gap-3.5 lg:grid-cols-[290px_minmax(0,1fr)_330px] overflow-y-auto lg:overflow-hidden no-scrollbar">
      {/* ── library ── */}
      <aside className="panel flex flex-col min-h-0 p-3">
        <div className="flex items-center px-1.5 pt-1 pb-2.5"><h2 className="text-[13px] font-medium">Models</h2><span className="ml-auto text-[11px] text-[var(--v-dim)]">{state.models.length} on the cluster</span></div>
        <div className="flex-1 min-h-0 overflow-y-auto no-scrollbar grid content-start gap-1">
          {state.models.length === 0 && <p className="px-2 py-4 text-[12px] text-[var(--v-dim)]">No GGUF models on any node yet. Download one below.</p>}
          {MODEL_GROUPS.map((g) => {
            const ms = state.models.map((m) => ({ m, ...modelGroup(m) })).filter((x) => x.group === g.id)
              .sort((x, y) => modelLabel(x.m).localeCompare(modelLabel(y.m)));
            if (!ms.length) return null;
            return (
              <div key={g.id} className="grid gap-1 [&:not(:first-of-type)]:mt-2">
                <div className="flex items-center px-1.5 pt-1"><span className="caps">{g.label}</span><span className="ml-auto text-[11px] text-[var(--v-faint)] font-mono">{ms.length}</span></div>
                {g.note && <p className="px-1.5 text-[11px] text-[var(--v-dim)] leading-snug">{g.note}</p>}
                {ms.map(({ m, tag }) => (
                  <button key={m.id} type="button" onClick={() => setModelId(m.id)} title={m.name}
                          className={`text-left rounded-2xl px-3 py-2.5 transition-colors ${model?.id === m.id ? 'bg-gradient-to-br from-oracle-accent/[0.13] to-oracle-accent/[0.05]' : 'hover:bg-white/[0.025]'}`}>
                    <div className="flex items-center gap-2"><span className="text-[13px] font-medium truncate flex-1">{modelLabel(m)}</span>
                      {tag && <span className="text-[10.5px] px-2 h-[18px] inline-flex items-center rounded-full bg-white/[0.04] text-oracle-muted flex-none">{tag}</span>}
                      {serving?.model === m.id && <span className="w-1.5 h-1.5 rounded-full bg-[var(--v-ok)] animate-pulse" title="Being served" />}</div>
                    <div className="flex items-center gap-2 mt-0.5 text-[11px] text-[var(--v-dim)]">
                      <span className="font-mono">{m.quantization} · {gb(m.size_gb)} GB · {m.layers} layers</span>
                      <span className="ml-auto flex gap-1">{m.nodes.map((n) => <span key={n} className="w-2 h-2 rounded-full" style={{ background: acc(n).hex }} title={`on ${n}`} />)}</span>
                    </div>
                  </button>
                ))}
              </div>
            );
          })}
          {gw && (
            <div className="mt-3 pt-3 border-t border-white/[0.05] grid gap-1 min-w-0">
              <div className="flex items-center px-1.5 pb-1"><span className="caps">Through OpenRouter</span>
                <span className={`ml-auto text-[11px] ${gw.openrouter.connected ? 'text-[var(--v-ok)]' : 'text-[var(--v-warn)]'}`}>
                  {gw.openrouter.connected ? 'connected' : gw.openrouter.has_key ? 'key not accepted' : 'not set up'}</span></div>
              {!gw.openrouter.connected && (
                <p className="px-2 pb-1 text-[11.5px] text-[var(--v-dim)] leading-relaxed">
                  {gw.openrouter.error ?? <>Too big for the cluster? Use it through OpenRouter. Store your key on atlas first: run <span className="font-mono text-oracle-muted">scripts/deploy.sh openrouter-key</span> in <span className="font-mono">cluster/</span>.</>}</p>
              )}
              {gw.remote.map((m) => (
                <div key={m.id} className="group rounded-2xl px-3 py-2 hover:bg-white/[0.025] min-w-0">
                  <div className="flex items-center gap-2"><span className="text-[13px] font-medium truncate flex-1" title={m.id}>{m.name}</span>
                    <button type="button" className="opacity-0 group-hover:opacity-100 focus-visible:opacity-100 text-[var(--v-dim)] hover:text-oracle-text disabled:hidden"
                            aria-label={`Remove ${m.name}`} disabled={!!blocked || !!busy} onClick={() => ask(`rm:${m.id}`, { kind: 'remote_remove', model: m.id }, `Removed ${m.name}.`)}><X size={12} /></button></div>
                  <div className="flex items-center gap-2 mt-0.5 text-[11px] text-[var(--v-dim)] min-w-0">
                    <span className="font-mono truncate min-w-0">{m.context ? `${ctxLabel(m.context)} context` : m.id}</span>
                    <span className="ml-auto font-mono flex-none" title="Requests through Fermion today (UTC). OpenRouter's free models allow 50 a day, or about 1,000 once you've bought some credit.">
                      {m.free && limit ? `${m.today} / ${limit} today` : `${m.today} today`}</span></div>
                </div>
              ))}
              <div className="flex gap-1.5 px-1 mt-1 min-w-0">
                <input className="field font-mono text-[11.5px] flex-1 min-w-0" value={remoteId} onChange={(e) => setRemoteId(e.target.value)}
                       placeholder="vendor/model:free" spellCheck={false} aria-label="An OpenRouter model id" />
                <button type="button" className="btn !h-8 flex-none" disabled={!!blocked || !remoteId.trim().includes('/') || busy === 'radd'}
                        onClick={() => ask('radd', { kind: 'remote_add', model: remoteId.trim() }, `Added ${remoteId.trim()}.`).then(() => setRemoteId(''))}>
                  {busy === 'radd' ? <Loader2 size={12} className="animate-spin" /> : <Plus size={12} />}Add</button>
              </div>
            </div>
          )}
          {imgs && Object.keys(imgs.models).length > 0 && (
            <div className="mt-3 pt-3 border-t border-white/[0.05] grid gap-1 min-w-0">
              <div className="flex items-center px-1.5 pb-1"><span className="caps">Image models</span>
                <span className="ml-auto text-[11px] text-[var(--v-dim)]">for Diffuse</span></div>
              {Object.entries(imgs.models).flatMap(([n, m]) => (
                [['checkpoints', 'Checkpoint'], ['loras', 'LoRA'], ['vaes', 'VAE'], ['upscalers', 'Upscaler']] as const).flatMap(([k, label]) =>
                (m[k] ?? []).map((f) => (
                  <div key={`${n}/${k}/${f.name}`} className="group rounded-2xl px-3 py-2 min-w-0 hover:bg-white/[0.025]">
                    <div className="flex items-center gap-2"><span className="text-[13px] font-medium truncate flex-1" title={f.name}>{f.name}</span>
                      {(() => {
                        const key = `del:${n}:${k}:${f.name}`;
                        const inUse = !!imgServing && imgServing.node === n && imgServing.status !== 'failed';
                        return (
                          <button type="button" disabled={!!blocked || !!busy || inUse} title={inUse ? 'Stop serving images first' : `Delete ${f.name} from ${n}`}
                                  aria-label={armed === key ? `Click again to delete ${f.name}` : `Delete ${f.name} from ${n}`}
                                  onClick={() => arm(key, () => ask(key, { kind: 'delete', node: n, file: f.name, into: k }, `Deleted ${f.name} from ${n}.`))}
                                  className={`text-[11px] inline-flex items-center gap-1 disabled:hidden ${armed === key ? 'text-[var(--v-err)]' : 'opacity-0 group-hover:opacity-100 focus-visible:opacity-100 text-[var(--v-dim)] hover:text-oracle-text'}`}>
                            {busy === key ? <Loader2 size={11} className="animate-spin" /> : <Trash2 size={11} />}{armed === key ? 'Again' : ''}</button>
                        );
                      })()}
                      <span className="w-2 h-2 rounded-full flex-none" style={{ background: acc(n).hex }} title={`on ${n}`} /></div>
                    <div className="text-[11px] text-[var(--v-dim)] font-mono mt-0.5">{label}{f.family ? ` · ${FAMILY_NAMES[f.family] ?? f.family}` : ''} · {gb(f.bytes / 2 ** 30)} GB</div>
                  </div>
                ))))}
            </div>
          )}
        </div>
        <div className="border-t border-white/[0.05] mt-2 pt-3 px-1 grid grid-cols-1 gap-2 min-w-0">
          <span className="caps">Download a model</span>
          <div className="flex p-0.5 rounded-full bg-[#0e0e13] shadow-[var(--v-sink)]" role="group" aria-label="Download from">
            {([['hf', 'Hugging Face'], ['ollama', 'Ollama']] as const).map(([k, label]) => (
              <button key={k} type="button" aria-pressed={source === k} onClick={() => setSource(k)}
                      className={`flex-1 h-6 px-2.5 rounded-full text-[11px] font-medium whitespace-nowrap ${source === k ? 'bg-[var(--v-s3)] text-oracle-text' : 'text-[var(--v-dim)]'}`}>{label}</button>
            ))}
          </div>
          <input className="field font-mono text-[11.5px] w-full min-w-0" value={url} onChange={(e) => setUrl(e.target.value)} spellCheck={false}
                 aria-label={source === 'hf' ? 'A Hugging Face .gguf URL' : 'An Ollama model name'}
                 placeholder={source === 'hf' ? 'https://huggingface.co/…/resolve/main/model-Q4_K_M.gguf' : 'qwen3:8b'} />
          {source === 'ollama' && (
            <span className="text-[11px] text-[var(--v-faint)] leading-snug">A name and tag from ollama.com/library. Fermion fetches the model's GGUF and checks it against Ollama's checksum.</span>
          )}
          {imageRepo && (
            <span className="text-[11px] text-[var(--v-dim)] leading-snug">A whole diffusers pipeline (such as FLUX.2 klein), for Diffuse's checkpoints. Fermion fetches the folders its model_index.json names. A gated repo needs your token on the node: <span className="font-mono">scripts/deploy.sh hf-token</span>.</span>
          )}
          {imageFile && (
            <div className="grid gap-1">
              <span className="text-[11px] text-[var(--v-dim)]">An image model, for Diffuse. Save it as a:</span>
              <div className="flex flex-wrap gap-1" role="group" aria-label="Image model folder">
                {([['checkpoints', 'Checkpoint'], ['loras', 'LoRA'], ['vaes', 'VAE'], ['upscalers', 'Upscaler']] as const).map(([k, label]) => (
                  <button key={k} type="button" aria-pressed={into === k} onClick={() => setInto(k)}
                          className={`h-6 px-2.5 rounded-full text-[11px] font-medium ${into === k ? 'bg-[var(--v-s3)] text-oracle-text' : 'text-[var(--v-dim)] bg-white/[0.025]'}`}>{label}</button>
                ))}
              </div>
            </div>
          )}
          <div className="flex flex-wrap gap-1.5 items-center">
            {nodes.map((p) => (
              <button key={p.id} type="button" disabled={p.status === 'offline'} onClick={() => setDlNode(p.id)}
                      className="h-7 px-2.5 rounded-full text-[11.5px] inline-flex items-center gap-1.5 disabled:opacity-35"
                      style={target === p.id ? { color: acc(p.id).ink, background: `rgba(${acc(p.id).rgb},.16)` } : { color: acc(p.id).ink, background: 'rgba(255,255,255,.025)' }}>
                <span className="w-1.5 h-1.5 rounded-full" style={{ background: acc(p.id).hex }} />{p.display_name}
              </button>
            ))}
            <button type="button" className="btn ml-auto !h-7" disabled={!!blocked || !validDl || !target || busy === 'download'}
                    onClick={() => target && ask('download', { kind: 'download', node: target, url: dlUrl, ...(imageFile ? { into } : imageRepo ? { into: 'checkpoints' } : {}) },
                                                 `Downloading ${source === 'ollama' ? want : 'it'} to ${target}${imageFile ? ` (${into})` : imageRepo ? ' (checkpoints)' : ''}.`).then(() => setUrl(''))}>
              {busy === 'download' ? <Loader2 size={12} className="animate-spin" /> : <Download size={12} />}Get
            </button>
          </div>
          {downloads.length > 0 && <div className="grid grid-cols-1 gap-2 min-w-0 max-h-[200px] overflow-y-auto no-scrollbar">
          {downloads.map((d) => (
            <div key={d.node + d.file} className="text-[11px] min-w-0">
              <div className="flex gap-2 min-w-0"><span className="flex-none" style={{ color: acc(d.node).ink }}>{d.node}</span>
                <span className="truncate min-w-0 text-oracle-muted" title={d.file}>{d.file}</span>
                <span className={`ml-auto font-mono flex-none ${d.state === 'failed' ? 'text-[var(--v-err)]' : 'text-[var(--v-dim)]'}`}>{d.state === 'failed' ? 'failed' : d.state === 'done' ? 'done' : `${gb(d.done_gb)}${d.total_gb ? ` / ${gb(d.total_gb)}` : ''} GB`}</span></div>
              {d.state === 'downloading' && <div className="slash-bar h-1 mt-1"><i style={{ width: `${d.total_gb ? (d.done_gb / d.total_gb) * 100 : 30}%` }} /></div>}
              {d.error && <div className="text-[var(--v-err)] truncate" title={d.error}>{d.error}</div>}
            </div>
          ))}
          </div>}
        </div>
      </aside>

      {/* ── plans ── */}
      <main className="grid content-start auto-rows-max gap-3.5 min-h-0 overflow-y-auto no-scrollbar">
        {model ? (
          <>
            <div className="panel px-5 py-4 flex items-center gap-4 flex-wrap flex-none">
              <div className="min-w-0">
                <h1 className="text-[20px] font-medium tracking-tight truncate" title={model.name}>{modelLabel(model)}</h1>
                <p className="text-[12px] text-[var(--v-dim)] font-mono mt-0.5">{model.architecture} · {model.quantization} · {gb(model.size_gb)} GB · {model.layers} layers · up to {ctxLabel(model.context_length)} context</p>
                <div className="flex flex-wrap items-center gap-1.5 mt-2">
                  {model.nodes.map((n) => {
                    const key = `del:${n}:${model.file}`;
                    const inUse = serving?.model === model.id && serving.status !== 'failed';
                    return (
                      <button key={n} type="button" disabled={!!blocked || !!busy || inUse}
                              title={inUse ? 'Stop serving it first' : `Delete ${model.file} from ${n}`}
                              onClick={() => arm(key, () => ask(key, { kind: 'delete', node: n, file: model.file }, `Deleted ${modelLabel(model)} from ${n}.`))}
                              className={`h-6 px-2 rounded-full text-[11px] inline-flex items-center gap-1 disabled:opacity-35 ${armed === key ? 'bg-[var(--v-err)]/15 text-[var(--v-err)]' : 'text-[var(--v-dim)] hover:text-oracle-text bg-white/[0.025]'}`}>
                        {busy === key ? <Loader2 size={11} className="animate-spin" /> : <Trash2 size={11} />}
                        {armed === key ? `Click again to delete from ${n}` : `Delete from ${n}`}</button>
                    );
                  })}
                </div>
              </div>
              <div className="ml-auto flex items-center gap-2">
                <span className="caps">Context</span>
                <div className="flex p-1 rounded-full bg-[#0e0e13] shadow-[var(--v-sink)]">
                  {contexts.map((c) => (
                    <button key={c} type="button" onClick={() => setCtx(c)}
                            className={`h-7 px-3 rounded-full text-[11.5px] font-medium ${shownCtx === c ? 'bg-[var(--v-s3)] text-oracle-text' : 'text-[var(--v-dim)]'}`}>{ctxLabel(c)}</button>
                  ))}
                </div>
              </div>
            </div>
            {plans.length === 0 && <div className="panel p-5 text-[12.5px] text-[var(--v-dim)]">No plan for this model: no node with a GPU is online.</div>}
            {plans.map((p) => {
              const why = blocked ?? (serving && serving.status !== 'failed' ? 'Stop the current model first.' : !p.fits ? null : p.missing_tools.length ? `Needs ${p.missing_tools.join(', ')} (deploy.sh llama)` : null);
              return <PlanCard key={p.id} plan={p} layers={model.layers} pods={pods} busy={busy === `serve:${p.id}`} why={why}
                               serving={!!serving && serving.model === model.id && serving.plan_id === p.id}
                               disabled={!!why || !p.fits || !!busy}
                               onServe={() => ask(`serve:${p.id}`, { kind: 'serve', model: model.id, plan: p.id, context: shownCtx }, `Starting ${modelLabel(model)} (${p.title}).`)} />;
            })}
          </>
        ) : (
          <div className="panel flex-1 grid place-items-center text-[12.5px] text-[var(--v-dim)]">Pick a model, or download one.</div>
        )}
      </main>

      {/* ── serving ── */}
      <aside className="panel flex flex-col min-h-0 p-4 gap-3.5 overflow-y-auto no-scrollbar">
        <div className="flex items-center"><h2 className="text-[13px] font-medium">Serving</h2>
          {serving && <span className="pill ml-auto" style={{ color: STATUS[serving.status][1] }}>
            <span className={`w-1.5 h-1.5 rounded-full ${serving.status === 'ready' ? '' : serving.status === 'failed' ? '' : 'animate-pulse'}`} style={{ background: STATUS[serving.status][1] }} />{STATUS[serving.status][0]}</span>}</div>
        {!serving ? (
          <p className="text-[12.5px] text-[var(--v-dim)] leading-relaxed">Nothing is being served. Pick a plan and press Serve. The model gets an OpenAI-compatible endpoint on your network.</p>
        ) : (
          <>
            <div>
              <div className="text-[15px] font-medium">{(() => { const sm = state.models.find((m) => m.id === serving.model); return sm ? modelLabel(sm) : serving.model; })()}</div>
              <div className="text-[12px] text-[var(--v-dim)] mt-0.5">{servingPlan?.title ?? serving.plan_id} · {ctxLabel(serving.context)} context</div>
              <p className="text-[12px] text-oracle-muted mt-2 leading-relaxed">{serving.detail}</p>
              {servingPlan && <div className="flex gap-1 mt-2">{servingPlan.layers.map((l) => <span key={l.node_id} className="pill" style={{ color: acc(l.node_id).ink }}><span className="w-1.5 h-1.5 rounded-full" style={{ background: acc(l.node_id).hex }} />{l.node_id}</span>)}</div>}
            </div>
            {serving.endpoint && (
              <div className="grid grid-cols-1 gap-1.5 min-w-0">
                <span className="caps">Endpoint (on your network)</span>
                <div className="flex items-center gap-2 min-w-0 rounded-xl bg-black/25 shadow-[var(--v-sink)] pl-3 pr-1.5 py-1.5">
                  <span className="font-mono text-[12px] truncate flex-1 min-w-0" title={serving.endpoint}>{serving.endpoint}</span>
                  <button type="button" className="btn btn-ghost !h-7 !px-2 flex-none text-[11.5px]" onClick={() => copy('ep', serving.endpoint)} aria-label="Copy endpoint">
                    {copied === 'ep' ? <><Check size={12} />Copied</> : <><Copy size={12} />Copy</>}</button>
                </div>
                {serving.endpoint_tailscale && (
                  <div className="flex items-center gap-2 min-w-0 rounded-xl bg-black/25 shadow-[var(--v-sink)] pl-3 pr-1.5 py-1.5" title="The same endpoint over Tailscale, for when you're away from home">
                    <span className="caps flex-none">Tailscale</span>
                    <span className="font-mono text-[12px] truncate flex-1 min-w-0">{serving.endpoint_tailscale}</span>
                    <button type="button" className="btn btn-ghost !h-7 !px-2 flex-none text-[11.5px]" onClick={() => copy('ts', serving.endpoint_tailscale ?? '')} aria-label="Copy Tailscale endpoint">
                      {copied === 'ts' ? <><Check size={12} />Copied</> : <><Copy size={12} />Copy</>}</button>
                  </div>
                )}
                {serving.api_key && (
                  <div className="flex items-center gap-2 min-w-0 rounded-xl bg-black/25 shadow-[var(--v-sink)] pl-3 pr-1.5 py-1.5">
                    <span className="caps flex-none">Key</span>
                    <span className="font-mono text-[12px] truncate flex-1 min-w-0 text-oracle-muted">{serving.api_key.slice(0, 4)}{'•'.repeat(12)}</span>
                    <button type="button" className="btn btn-ghost !h-7 !px-2 flex-none text-[11.5px]" onClick={() => copy('key', serving.api_key)} aria-label="Copy API key">
                      {copied === 'key' ? <><Check size={12} />Copied</> : <><Copy size={12} />Copy</>}</button>
                  </div>
                )}
                <div className="relative min-w-0">
                  <pre className="font-mono text-[10.5px] leading-relaxed rounded-xl bg-black/25 shadow-[var(--v-sink)] pl-3 pr-10 py-2.5 text-oracle-muted whitespace-pre-wrap break-all">{curl}</pre>
                  <button type="button" className="btn btn-ghost !h-6 !px-2 absolute right-1.5 top-1.5" onClick={() => copy('curl', curl)} aria-label="Copy curl">{copied === 'curl' ? <Check size={11} /> : <Copy size={11} />}</button>
                </div>
                <span className="text-[11px] text-[var(--v-faint)]">Any OpenAI client works with this base URL, model “{serving.model}” and the key above. The key is new each time you serve.</span>
              </div>
            )}
            {serving.status === 'ready' && serving.endpoint && (canReachEndpoint()
              ? <TryIt endpoint={serving.endpoint} model={serving.model} apiKey={serving.api_key} />
              : <p className="text-[11.5px] text-[var(--v-dim)]">To chat with it here, use the Mac app: this site is HTTPS and the endpoint is plain HTTP on your network.</p>)}
            <button type="button" className="btn btn-danger w-max" disabled={!!blocked || busy === 'stop'} onClick={() => ask('stop', { kind: 'stop' }, 'Stopped.')}>
              {busy === 'stop' ? <Loader2 size={12} className="animate-spin" /> : <Square size={12} />}Stop serving
            </button>
          </>
        )}
        {message && <p className={`text-[12px] ${message.ok ? 'text-[var(--v-ok)]' : 'text-[var(--v-err)]'}`}>{message.text}</p>}
        {imgs && (imgs.nodes.length > 0 || imgServing) && (
          <div className="grid grid-cols-1 gap-1.5 min-w-0 pt-3 border-t border-white/[0.05]">
            <div className="flex items-center"><h2 className="text-[13px] font-medium">Images</h2>
              {imgServing && <span className="pill ml-auto" style={{ color: STATUS[imgServing.status][1] }}>
                <span className={`w-1.5 h-1.5 rounded-full ${imgServing.status === 'queued' || imgServing.status === 'loading' ? 'animate-pulse' : ''}`}
                      style={{ background: STATUS[imgServing.status][1] }} />{STATUS[imgServing.status][0]}</span>}</div>
            <p className="text-[11.5px] text-[var(--v-dim)] leading-relaxed">
              {imgServing && imgServing.status !== 'failed' ? imgServing.detail
                : <>Diffuse's image server runs Proton's node graphs with diffusers{imgServing?.status === 'failed' ? `. It stopped: ${imgServing.detail}` : '.'}</>}</p>
            {imgServing && imgServing.status !== 'failed' ? (
              <>
                {gw?.endpoint && <span className="text-[11px] text-[var(--v-faint)]">Proton reaches it at <span className="font-mono text-oracle-muted break-all">{gw.endpoint.replace(/\/llm\/v1$/, '/img/v1')}</span>, with the key below.</span>}
                {imgs.magic_prompt && (
                  <span className="text-[11px] text-[var(--v-faint)] leading-snug">
                    Ideogram 4 prompts become JSON captions through {imgs.magic_prompt.ideogram_key ? <>Ideogram's magic prompt{imgs.magic_prompt.fallback ? <>, else <span className="text-oracle-muted">{imgs.magic_prompt.fallback}</span></> : ''}</>
                      : imgs.magic_prompt.fallback ? <><span className="text-oracle-muted">{imgs.magic_prompt.fallback}</span> on the cluster. For Ideogram's own, run <span className="font-mono">scripts/deploy.sh ideogram-key</span></>
                      : <span className="text-[var(--v-warn)]">nothing yet: run <span className="font-mono">scripts/deploy.sh ideogram-key</span>, or serve a model, or write prompts as JSON</span>}.
                  </span>
                )}
                <button type="button" className="btn btn-danger w-max" disabled={!!blocked || busy === 'istop'} onClick={() => ask('istop', { kind: 'images_stop' }, 'Stopped serving images.')}>
                  {busy === 'istop' ? <Loader2 size={12} className="animate-spin" /> : <Square size={12} />}Stop images</button>
              </>
            ) : (
              <div className="flex flex-wrap items-center gap-1.5">
                {imgs.nodes.map((n) => (
                  <button key={n} type="button" onClick={() => setImgNode(n)} className="h-7 px-2.5 rounded-full text-[11.5px] inline-flex items-center gap-1.5"
                          style={imgTarget === n ? { color: acc(n).ink, background: `rgba(${acc(n).rgb},.16)` } : { color: acc(n).ink, background: 'rgba(255,255,255,.025)' }}>
                    <span className="w-1.5 h-1.5 rounded-full" style={{ background: acc(n).hex }} />{n}</button>
                ))}
                <button type="button" className="btn ml-auto !h-7" disabled={!!blocked || !imgTarget || busy === 'iserve'}
                        onClick={() => imgTarget && ask('iserve', { kind: 'images_serve', node: imgTarget }, `Starting the image server on ${imgTarget}.`)}>
                  {busy === 'iserve' ? <Loader2 size={12} className="animate-spin" /> : <Play size={12} />}Serve images</button>
              </div>
            )}
          </div>
        )}
        {gw?.endpoint && (
          <div className="grid grid-cols-1 gap-1.5 min-w-0 pt-3 border-t border-white/[0.05]">
            <div className="flex items-center"><h2 className="text-[13px] font-medium">One endpoint</h2>
              <span className="ml-auto text-[11px] text-[var(--v-dim)]">{(gw.cluster_model ? 1 : 0) + gw.remote.length} models</span></div>
            <p className="text-[11.5px] text-[var(--v-dim)] leading-relaxed">The model served on the cluster and your OpenRouter models, at one address with a key that doesn't change between serves. Set a tool up once.</p>
            {[['gw', gw.endpoint, null], ['gwts', gw.endpoint_tailscale ?? '', 'Tailscale']].filter(([, v]) => v).map(([k, v, label]) => (
              <div key={k} className="flex items-center gap-2 min-w-0 rounded-xl bg-black/25 shadow-[var(--v-sink)] pl-3 pr-1.5 py-1.5">
                {label && <span className="caps flex-none">{label}</span>}
                <span className="font-mono text-[12px] truncate flex-1 min-w-0" title={v ?? ''}>{v}</span>
                <button type="button" className="btn btn-ghost !h-7 !px-2 flex-none text-[11.5px]" onClick={() => copy(k ?? '', v ?? '')} aria-label={`Copy ${label ?? ''} endpoint`}>
                  {copied === k ? <><Check size={12} />Copied</> : <><Copy size={12} />Copy</>}</button>
              </div>
            ))}
            <div className="flex items-center gap-2 min-w-0 rounded-xl bg-black/25 shadow-[var(--v-sink)] pl-3 pr-1.5 py-1.5">
              <span className="caps flex-none">Key</span>
              <span className="font-mono text-[12px] truncate flex-1 min-w-0 text-oracle-muted">{gw.key.slice(0, 5)}{'•'.repeat(12)}</span>
              <button type="button" className="btn btn-ghost !h-7 !px-2 flex-none text-[11.5px]" onClick={() => copy('gwkey', gw.key)} aria-label="Copy the endpoint's key">
                {copied === 'gwkey' ? <><Check size={12} />Copied</> : <><Copy size={12} />Copy</>}</button>
            </div>
            <button type="button" className="btn w-max" onClick={() => copy('oc', openCodeConfig(gw, gw.endpoint ?? ''))}>
              {copied === 'oc' ? <><Check size={12} />Copied</> : <><Copy size={12} />Copy OpenCode config</>}</button>
            <span className="text-[11px] text-[var(--v-faint)]">For ~/.config/opencode/opencode.json: a “fermion” provider with every model here. Any OpenAI client works with the address and key.</span>
          </div>
        )}
        <div className="mt-auto pt-2 border-t border-white/[0.05] grid gap-1">
          <span className="caps">llama.cpp on each node</span>
          {nodes.map((p) => {
            const t = state.tools[p.id] ?? {};
            return <div key={p.id} className="flex text-[11.5px]" style={{ '--c': acc(p.id).rgb } as CSSProperties}>
              <span style={{ color: acc(p.id).ink }}>{p.display_name}</span>
              <span className="ml-auto font-mono text-[var(--v-dim)]">{['llama-server', 'rpc-server'].map((k) => `${k.split('-')[0]} ${t[k] ? '✓' : '—'}`).join(' · ')}</span>
            </div>;
          })}
        </div>
      </aside>
    </div>
  );
}
