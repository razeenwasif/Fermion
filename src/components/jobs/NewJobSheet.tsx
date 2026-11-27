// New job · a sheet over the Fleet. Everything the coordinator needs (a
// command, optionally a project folder, what hardware, how much GPU memory,
// a time limit, a sweep) with a live placement preview: the TS port of the
// coordinator's placement says where and when it would start, and the cards
// behind the sheet show which nodes fit. Submitting uploads the project
// snapshot (if any), writes a kind:'job' run request, and waits for the
// coordinator to claim or reject it.

import { useEffect, useMemo, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { motion, AnimatePresence } from 'framer-motion';
import { FolderOpen, Plus, X } from 'lucide-react';
import type { Pod } from '../../lib/fleet';
import type { Run } from '../../lib/runs';
import { useAuth } from '../../lib/auth';
import { podAccent } from '../../lib/nodeAccent';
import { fitOn, fmtGb, place, type JobAccelerator } from '../../lib/placement';
import { buildSnapshot, type Snapshot } from '../../lib/snapshot';
import { placementNodes, placementReservations, submitJob, trialCount, uploadSnapshot, watchRequest, type JobSpec } from '../../lib/jobs';
import type { FitPreview, JobPreset } from '../fleet/CardTable';

const ACCELS: [JobAccelerator, string][] = [['any', 'Any GPU'], ['cuda', 'NVIDIA CUDA'], ['appleGPU', 'Apple GPU'], ['cpu', 'CPU only']];
const START: Record<string, [string, string]> = {
  now: ['Starts now', 'var(--v-ok)'], queued: ['Queued', 'var(--v-warn)'], never: ['Can’t run', 'var(--v-err)'],
};
type Phase =
  | { k: 'idle' } | { k: 'upload'; frac: number } | { k: 'submit' } | { k: 'waiting'; id: string }
  | { k: 'claimed'; n: number } | { k: 'rejected'; reason: string } | { k: 'error'; message: string };

interface Row { name: string; values: string }

export function NewJobSheet({ open, preset, pods, runs, onClose, onPreview, onOpenMission }: {
  open: boolean; preset: JobPreset | null; pods: Pod[]; runs: Run[];
  onClose: () => void; onPreview: (p: FitPreview | null) => void; onOpenMission: () => void;
}) {
  const { user, isAdmin } = useAuth();
  const [name, setName] = useState('');
  const [command, setCommand] = useState('python train.py');
  const [accel, setAccel] = useState<JobAccelerator>('any');
  const [gpu, setGpu] = useState(4);
  const [cpus, setCpus] = useState(4);
  const [ram, setRam] = useState('');
  const [limit, setLimit] = useState('');
  const [notify, setNotify] = useState(false);
  const [pin, setPin] = useState<string | null>(null);   // Run on: null = let placement choose
  const [rows, setRows] = useState<Row[]>([]);
  const [snap, setSnap] = useState<Snapshot | null>(null);
  const [snapBusy, setSnapBusy] = useState(false);
  const [snapErr, setSnapErr] = useState<string | null>(null);
  const [phase, setPhase] = useState<Phase>({ k: 'idle' });
  const folderRef = useRef<HTMLInputElement>(null);

  // A preset (a chip, a card's "New job" or "New sweep") seeds the sheet each time it opens.
  useEffect(() => {
    if (!open) return;
    const t = setTimeout(() => {
      setPhase({ k: 'idle' });
      setPin(preset?.node ?? null);
      if (preset?.accelerator) setAccel(preset.accelerator);
      if (preset?.gpu_memory_gb !== undefined) setGpu(preset.gpu_memory_gb);
      if (preset?.name) setName(preset.name);
      // "New sweep" opens with a parameter row ready to fill in.
      if (preset?.sweep) setRows((rs) => (rs.length ? rs : [{ name: '', values: '' }]));
    }, 0);
    return () => clearTimeout(t);
  }, [open, preset]);

  const nodes = useMemo(() => placementNodes(pods), [pods]);
  const reserved = useMemo(() => placementReservations(runs), [runs]);
  const maxGpu = Math.max(1, ...nodes.map((n) => n.gpu_memory_gb));
  const maxCpus = Math.max(1, ...nodes.map((n) => n.cpu_threads));
  const ramGb = ram.trim() ? Number(ram) : 0;
  const ramBad = !(ramGb >= 0);
  const memory = ramBad ? 0 : ramGb;
  const spec = { accelerator: accel, gpu_memory_gb: accel === 'cpu' ? 0 : gpu, memory_gb: memory, cpus };
  const placement = useMemo(() => place({ accelerator: accel, gpu_memory_gb: accel === 'cpu' ? 0 : gpu, memory_gb: memory, cpus }, nodes, reserved, undefined, pin), [accel, gpu, memory, cpus, nodes, reserved, pin]);
  const params = rows.map((r) => ({ name: r.name.trim(), values: r.values.split(',').map((v) => v.trim()).filter(Boolean) })).filter((r) => r.name || r.values.length);
  const badParam = params.find((p) => !/^[A-Za-z_][A-Za-z0-9_-]*$/.test(p.name) || !p.values.length);
  const trials = params.length ? trialCount(params) : 1;
  const limitH = limit.trim() ? Number(limit) : null;
  const limitBad = limitH !== null && !(limitH > 0);

  // Tell the Fleet which cards fit, live.
  useEffect(() => {
    if (!open) { onPreview(null); return; }
    const best = placement.start !== 'never' ? placement.node_id : null;
    const why: Record<string, string | null> = {};
    for (const n of nodes) why[n.id] = n.id === best ? null : pin && n.id !== pin ? 'not chosen' : !pin && n.portable ? 'laptop: pin to use' : fitOn(spec, n, reserved);
    onPreview({ best, why });
  }, [open, placement, nodes, reserved, accel, gpu, memory, cpus, pin]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => () => onPreview(null), []); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape') onClose(); };
    addEventListener('keydown', onKey);
    return () => removeEventListener('keydown', onKey);
  }, [open, onClose]);

  const pickFolder = async (files: FileList | null) => {
    if (!files?.length) return;
    setSnapBusy(true); setSnapErr(null);
    try {
      const s = await buildSnapshot(files);
      setSnap(s);
      if (!name.trim()) setName(s.name);
    } catch (e) { setSnap(null); setSnapErr(e instanceof Error ? e.message : String(e)); }
    finally { setSnapBusy(false); if (folderRef.current) folderRef.current.value = ''; }
  };

  const busy = phase.k === 'upload' || phase.k === 'submit' || phase.k === 'waiting';
  const canSubmit = !!user && isAdmin && !busy && !snapBusy && !!command.trim() && placement.start !== 'never' && !badParam && !limitBad && !ramBad;
  const submit = async () => {
    if (!user || !canSubmit) return;
    const job: JobSpec = {
      name: name.trim() || (snap?.name ?? 'job'), command: command.trim(), project: snap?.sha256 ?? null, project_name: snap?.name ?? '',
      accelerator: accel, gpu_memory_gb: accel === 'cpu' ? 0 : gpu, memory_gb: memory, cpus, time_limit_hours: limitH,
      sweep: params.length ? { parameters: params, max_concurrent: 1 } : null,
      node: pin, notify,
    };
    try {
      if (snap) { setPhase({ k: 'upload', frac: 0 }); await uploadSnapshot(snap, user.uid, (frac) => setPhase({ k: 'upload', frac })); }
      setPhase({ k: 'submit' });
      const id = await submitJob(job, user.uid);
      setPhase({ k: 'waiting', id });
    } catch (e) {
      setPhase({ k: 'error', message: e instanceof Error ? e.message : String(e) });
    }
  };
  const waitingId = phase.k === 'waiting' ? phase.id : null;
  useEffect(() => {
    if (!waitingId) return;
    const stop = watchRequest(waitingId, (o) => {
      if (o.status === 'claimed') setPhase({ k: 'claimed', n: o.jobIds.length });
      else if (o.status === 'rejected') setPhase({ k: 'rejected', reason: o.reason });
    });
    return stop;
  }, [waitingId]);

  const target = pods.find((p) => p.id === placement.node_id), acc = target ? podAccent(target) : null;
  const [startLabel, startColor] = START[placement.start];

  return createPortal(
    <AnimatePresence>
      {open && (
        <motion.aside
          key="new-job"
          initial={{ x: 40, opacity: 0 }} animate={{ x: 0, opacity: 1 }} exit={{ x: 40, opacity: 0 }} transition={{ type: 'spring', stiffness: 380, damping: 34 }}
          className="fixed z-[260] right-3 top-[60px] bottom-3 w-[min(430px,calc(100vw-24px))] panel flex flex-col overflow-hidden shadow-[0_40px_120px_-30px_rgba(0,0,0,.95)]"
          role="dialog" aria-label="New job"
        >
          <div className="flex items-center gap-2 px-5 pt-4 pb-2">
            <h2 className="text-[15px] font-medium">New job</h2>
            <span className="text-[11px] text-[var(--v-dim)]">runs on your cluster</span>
            <button type="button" className="btn btn-ghost ml-auto w-8 px-0" onClick={onClose} aria-label="Close"><X size={15} /></button>
          </div>

          <div className="flex-1 min-h-0 overflow-y-auto no-scrollbar px-5 pb-4 grid content-start gap-4">
            {user && !isAdmin && <div className="rounded-xl px-3 py-2.5 text-[12px] bg-[rgba(234,197,138,.07)] text-[var(--v-warn)]">Only the cluster owner can submit jobs. You can still explore the preview.</div>}

            {/* placement preview */}
            <div className="rounded-2xl p-3.5 relative overflow-hidden" style={{ background: acc ? `linear-gradient(160deg, rgba(${acc.rgb},.14), rgba(${acc.rgb},.04))` : 'rgba(255,255,255,.025)', boxShadow: acc ? `inset 0 0 0 1px rgba(${acc.rgb},.25)` : undefined }}>
              <div className="flex items-center gap-2">
                <span className="caps">Placement</span>
                <span className="pill ml-auto" style={{ color: startColor }}>{startLabel}{placement.wait_s ? ` · ~${Math.ceil(placement.wait_s / 60)} min` : ''}</span>
              </div>
              <div className="mt-1.5 text-[16px] font-medium" style={acc ? { color: acc.ink } : undefined}>{placement.title}</div>
              <p className="text-[12px] text-oracle-muted mt-1 leading-relaxed">{placement.reason}</p>
              {trials > 1 && <p className="text-[11.5px] text-[var(--v-dim)] mt-1.5">{trials} trials, one at a time. The first goes here; each waits for the one before.</p>}
            </div>

            <label className="grid gap-1.5"><span className="caps">Name</span>
              <input className="field" value={name} onChange={(e) => setName(e.target.value)} placeholder={snap?.name ?? 'lora-qwen3-8b'} maxLength={120} /></label>

            <label className="grid gap-1.5"><span className="caps">Command</span>
              <textarea className="field font-mono text-[12.5px]" rows={2} value={command} onChange={(e) => setCommand(e.target.value)} spellCheck={false} placeholder="python train.py --epochs 3" />
              <span className="text-[11px] text-[var(--v-faint)] leading-snug">Runs in the project folder with <span className="font-mono">uv</span> if it has a pyproject.toml or requirements.txt. Print <span className="font-mono">DUET_PROGRESS 0.42</span> and <span className="font-mono">DUET_METRIC loss=0.73</span> to report; write outputs to <span className="font-mono">$DUET_OUTPUT_DIR</span>.</span>
            </label>

            <div className="grid gap-1.5">
              <span className="caps">Project folder</span>
              <input ref={folderRef} type="file" className="hidden" onChange={(e) => pickFolder(e.target.files)} {...({ webkitdirectory: '', directory: '' } as Record<string, string>)} />
              <div className="flex items-center gap-2.5 rounded-xl px-3 py-2.5 bg-white/[0.025]">
                <FolderOpen size={15} className="text-[var(--v-dim)] flex-none" />
                <div className="min-w-0 flex-1 text-[12.5px]">
                  {snapBusy ? <span className="text-oracle-muted">Packing…</span>
                    : snap ? <><div className="truncate">{snap.name}</div><div className="font-mono text-[10.5px] text-[var(--v-dim)]">{snap.files} files · {(snap.body.length / 1024).toFixed(0)} KB packed · {snap.sha256.slice(0, 10)}{snap.skipped ? ` · ${snap.skipped} skipped` : ''}</div></>
                    : <span className="text-[var(--v-dim)]">None. The command runs in an empty folder.</span>}
                </div>
                {snap && <button type="button" className="btn btn-ghost h-7 px-2.5 text-[11.5px]" onClick={() => setSnap(null)}>Remove</button>}
                <button type="button" className="btn h-7 px-3 text-[11.5px]" onClick={() => folderRef.current?.click()} disabled={snapBusy}>{snap ? 'Change' : 'Choose'}</button>
              </div>
              {snapErr && <span className="text-[11.5px] text-[var(--v-err)]">{snapErr}</span>}
            </div>

            <div className="grid gap-1.5">
              <span className="caps">Run on</span>
              <div className="flex flex-wrap gap-1.5">
                <button type="button" onClick={() => setPin(null)}
                        className={`h-7 px-3 rounded-full text-[11.5px] font-medium transition-colors ${pin === null ? 'bg-[var(--v-s3)] text-oracle-text shadow-[inset_0_1px_0_rgba(255,255,255,.06)]' : 'text-[var(--v-dim)] bg-white/[0.025] hover:text-oracle-muted'}`}>Automatic</button>
                {nodes.map((n) => {
                  const p = pods.find((q) => q.id === n.id), a = p ? podAccent(p) : null, on = pin === n.id;
                  return (
                    <button key={n.id} type="button" onClick={() => setPin(n.id)} disabled={!n.online} title={n.online ? `Run only on ${n.name}` : `${n.name} is offline`}
                            className="h-7 px-3 rounded-full text-[11.5px] font-medium inline-flex items-center gap-1.5 transition-colors disabled:opacity-35"
                            style={on && a ? { color: a.ink, background: `rgba(${a.rgb},.16)`, boxShadow: `inset 0 0 0 1px rgba(${a.rgb},.4)` } : { color: a?.ink, background: 'rgba(255,255,255,.025)', opacity: on ? 1 : 0.75 }}>
                      <span className="w-1.5 h-1.5 rounded-full" style={{ background: a?.hex }} />{n.name}
                    </button>
                  );
                })}
              </div>
              <span className="text-[11px] text-[var(--v-faint)]">{pin ? `Only ${nodes.find((n) => n.id === pin)?.name ?? pin}. It waits there even if another node is free.` : 'The coordinator picks the node that can start it soonest.'}</span>
            </div>

            <div className="grid gap-1.5">
              <span className="caps">Hardware</span>
              <div className="grid grid-cols-4 gap-1 p-1 rounded-full bg-[#0e0e13] shadow-[var(--v-sink)]">
                {ACCELS.map(([k, label]) => (
                  <button key={k} type="button" onClick={() => setAccel(k)}
                          className={`h-7 rounded-full text-[11.5px] font-medium transition-colors ${accel === k ? 'bg-[var(--v-s3)] text-oracle-text shadow-[inset_0_1px_0_rgba(255,255,255,.06)]' : 'text-[var(--v-dim)] hover:text-oracle-muted'}`}>{label}</button>
                ))}
              </div>
            </div>

            {accel !== 'cpu' && (
              <label className="grid gap-1.5">
                <span className="flex items-baseline"><span className="caps">GPU memory</span><span className="ml-auto font-mono text-[12px]">{fmtGb(gpu)} GB</span></span>
                <input type="range" min={0.5} max={Math.ceil(maxGpu + 4)} step={0.5} value={gpu} onChange={(e) => setGpu(Number(e.target.value))} className="w-full accent-[rgb(var(--nexus-accent))]" />
                <span className="flex gap-1.5 flex-wrap">{nodes.filter((n) => n.accelerator !== 'none').map((n) => {
                  const p = pods.find((q) => q.id === n.id), a = p ? podAccent(p) : null;
                  return <button key={n.id} type="button" className="pill hover:brightness-125" style={a ? { color: a.ink } : undefined} onClick={() => setGpu(Math.floor(n.gpu_memory_gb * 2) / 2)}>{n.name} max {fmtGb(n.gpu_memory_gb)}</button>;
                })}</span>
              </label>
            )}

            <div className="grid grid-cols-3 gap-3 items-start">
              <label className="grid gap-1.5"><span className="caps">CPU threads</span>
                <input className="field" type="number" min={1} max={maxCpus * 2} value={cpus} onChange={(e) => setCpus(Math.max(1, Math.round(Number(e.target.value) || 1)))} /></label>
              <label className="grid gap-1.5"><span className="caps">RAM (GB)</span>
                <input className="field" type="number" min={0} step={1} value={ram} onChange={(e) => setRam(e.target.value)} placeholder="not set" />
                {ramBad && <span className="text-[11px] text-[var(--v-err)]">Use a positive number, or leave it empty.</span>}</label>
              <label className="grid gap-1.5"><span className="caps">Time limit (hours)</span>
                <input className="field" type="number" min={0} step={0.5} value={limit} onChange={(e) => setLimit(e.target.value)} placeholder="none" />
                {limitBad && <span className="text-[11px] text-[var(--v-err)]">Use a positive number, or leave it empty.</span>}</label>
            </div>

            <label className="flex items-center gap-2 text-[12px] text-oracle-muted">
              <input type="checkbox" checked={notify} onChange={(e) => setNotify(e.target.checked)} />
              Notify me when it finishes
              <span className="text-[11px] text-[var(--v-faint)]">{params.length ? 'a sweep notifies once, when every trial has ended' : 'a failure always notifies'}</span>
            </label>

            <div className="grid gap-2">
              <span className="flex items-center"><span className="caps">Sweep</span>
                <span className="ml-auto text-[11px] text-[var(--v-dim)]">{params.length ? `${trials} trial${trials === 1 ? '' : 's'}` : 'optional'}</span></span>
              {rows.map((r, i) => (
                <div key={i} className="grid grid-cols-[110px_1fr_auto] gap-2">
                  <input className="field font-mono text-[12px]" value={r.name} placeholder="lr" onChange={(e) => setRows(rows.map((x, j) => (j === i ? { ...x, name: e.target.value } : x)))} />
                  <input className="field font-mono text-[12px]" value={r.values} placeholder="1e-4, 3e-4, 1e-3" onChange={(e) => setRows(rows.map((x, j) => (j === i ? { ...x, values: e.target.value } : x)))} />
                  <button type="button" className="btn btn-ghost w-9 px-0" aria-label="Remove parameter" onClick={() => setRows(rows.filter((_, j) => j !== i))}><X size={14} /></button>
                </div>
              ))}
              {badParam && <span className="text-[11px] text-[var(--v-err)]">Each parameter needs a name (letters, digits, _ or -) and at least one value.</span>}
              {params.length > 0 && !badParam && <span className="text-[11px] text-[var(--v-faint)] font-mono truncate">{command.trim()} {params.map((p) => `--${p.name.replace(/_/g, '-')} ${p.values[0]}`).join(' ')}</span>}
              <button type="button" className="btn btn-ghost justify-start w-max h-7 px-2.5 text-[11.5px]" onClick={() => setRows([...rows, { name: '', values: '' }])}><Plus size={13} /> Add a parameter</button>
            </div>
          </div>

          <div className="px-5 py-3.5 border-t border-white/[0.05] flex items-center gap-2.5">
            <div className="flex-1 min-w-0 text-[12px]">
              {phase.k === 'upload' && <><span className="text-oracle-muted">Uploading project… {Math.round(phase.frac * 100)}%</span><div className="slash-bar h-1 mt-1.5"><i style={{ width: `${phase.frac * 100}%` }} /></div></>}
              {phase.k === 'submit' && <span className="text-oracle-muted">Sending to the coordinator…</span>}
              {phase.k === 'waiting' && <span className="text-oracle-muted animate-pulse">Waiting for the coordinator to pick it up…</span>}
              {phase.k === 'claimed' && <span className="text-[var(--v-ok)]">Accepted · {phase.n} job{phase.n === 1 ? '' : 's'} queued.</span>}
              {phase.k === 'rejected' && <span className="text-[var(--v-err)]">Rejected: {phase.reason}</span>}
              {phase.k === 'error' && <span className="text-[var(--v-err)]">{phase.message}</span>}
              {phase.k === 'idle' && !user && <span className="text-[var(--v-dim)]">Sign in to submit.</span>}
            </div>
            {phase.k === 'claimed'
              ? <button type="button" className="btn btn-primary" onClick={() => { onClose(); onOpenMission(); }}>Open Mission</button>
              : <button type="button" className="btn btn-primary" disabled={!canSubmit} onClick={submit}>{trials > 1 ? `Submit ${trials} trials` : 'Submit'}</button>}
          </div>
        </motion.aside>
      )}
    </AnimatePresence>,
    document.body,
  );
}
