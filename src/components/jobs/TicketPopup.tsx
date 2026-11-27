// Ticket popup · a job asking to run. Anything held by the coordinator (nexus --ask, or anything an agent's
// request-only token submits) waits here for Accept or Decline. Later only hides it until the bell asks again;
// the ticket keeps waiting, and expires on the coordinator after 24 hours.

import { useMemo, useState } from 'react';
import { createPortal } from 'react-dom';
import type { Pod } from '../../lib/fleet';
import { placementNodes, placementReservations } from '../../lib/jobs';
import { fmtGb, place, type JobAccelerator } from '../../lib/placement';
import { answerTicket, type Run } from '../../lib/runs';

const HARDWARE: Record<string, string> = { any: 'Any GPU', cuda: 'NVIDIA CUDA', appleGPU: 'Apple GPU', cpu: 'CPU only' };

function Row({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="grid grid-cols-[92px_minmax(0,1fr)] gap-3 text-[12.5px]">
      <span className="text-[var(--v-dim)]">{label}</span>
      <span className="min-w-0 break-words text-oracle-text">{children}</span>
    </div>
  );
}

export function TicketPopup({ runs, pods, canAnswer, focusId }: {
  runs: Run[]; pods: Pod[]; canAnswer: boolean;
  focusId: { id: string } | null;   // the bell asked for this ticket, even after Later
}) {
  // Each Later remembers the bell's request it answered, so a new request from the bell shows the ticket again.
  const [later, setLater] = useState<ReadonlyMap<string, { id: string } | null>>(new Map());
  const [answered, setAnswered] = useState<ReadonlySet<string>>(new Set());
  const [error, setError] = useState<string | null>(null);

  const waiting = useMemo(() => runs.filter((r) => r.status === 'held' && !answered.has(r.id)), [runs, answered]);
  const showing = waiting.filter((r) => !later.has(r.id) || (focusId?.id === r.id && later.get(r.id) !== focusId));
  // `runs` is newest first. Oldest first means accepting in the popup's order runs tickets in the order they were sent.
  const run = showing.find((r) => r.id === focusId?.id) ?? showing.at(-1);
  const nodes = useMemo(() => placementNodes(pods), [pods]);
  const reserved = useMemo(() => placementReservations(runs), [runs]);
  if (!canAnswer || !run) return null;

  const c = run.cluster;
  const accel = c.accelerator as JobAccelerator;
  const target = place({ accelerator: accel, gpu_memory_gb: c.gpu_memory_gb, memory_gb: c.memory_gb, cpus: c.cpus }, nodes, reserved, undefined, c.pin_node);
  const hardware = [HARDWARE[c.accelerator] ?? c.accelerator, accel !== 'cpu' ? `${fmtGb(c.gpu_memory_gb)} GB GPU` : null,
    `${c.cpus} threads`, c.memory_gb ? `${fmtGb(c.memory_gb)} GB RAM` : null].filter(Boolean).join(' · ');
  const answer = async (a: 'accept' | 'decline') => {
    setError(null);
    setAnswered((s) => new Set(s).add(run.id));
    try {
      await answerTicket(run.id, a);
    } catch (e) {
      setAnswered((s) => { const next = new Set(s); next.delete(run.id); return next; });
      setError(e instanceof Error ? e.message : String(e));
    }
  };

  return createPortal(
    <div className="fixed inset-0 z-[300] grid place-items-center bg-black/55 p-4" role="dialog" aria-modal="true" aria-labelledby="ticket-title">
      <div className="panel w-[min(480px,100%)] max-h-[calc(100vh-32px)] overflow-y-auto p-5 grid gap-4 shadow-[0_40px_120px_-30px_rgba(0,0,0,.95)]">
        <div className="flex items-baseline gap-3">
          <h2 id="ticket-title" className="text-[16px] font-semibold text-oracle-text">A job is asking to run</h2>
          {showing.length > 1 && <span className="ml-auto text-[11.5px] text-[var(--v-dim)]">{showing.length} waiting</span>}
        </div>
        <pre className="m-0 max-h-[140px] overflow-auto whitespace-pre-wrap break-words rounded-xl bg-[#0e0e13] p-3 font-mono text-[12px] text-oracle-text shadow-[var(--v-sink)]">{run.command ?? run.spec.name}</pre>
        <div className="grid gap-2">
          <Row label="Asked by">{c.requested_by || 'Not named'}</Row>
          <Row label="Name">{run.spec.name}</Row>
          <Row label="Folder">{c.project_name ? `${c.project_name} · ${c.project_files} ${c.project_files === 1 ? 'file' : 'files'}` : 'No files sent'}</Row>
          <Row label="Hardware">{hardware}</Row>
          <Row label="Would run on">{target.title}{target.start !== 'now' ? ` · ${target.reason}` : ''}</Row>
          {c.time_limit_hours != null && <Row label="Time limit">{c.time_limit_hours} h</Row>}
        </div>
        {error && <p className="text-[12px] text-[var(--v-err)]">Couldn't send that: {error}</p>}
        <div className="flex items-center gap-2">
          <button type="button" className="h-8 px-3 rounded-full text-[12px] text-[var(--v-dim)] hover:text-oracle-muted" onClick={() => setLater((s) => new Map(s).set(run.id, focusId))}>Later</button>
          <button type="button" className="ml-auto h-8 px-4 rounded-full text-[12.5px] font-medium text-[var(--v-err)] bg-white/[0.04] hover:bg-white/[0.08]" onClick={() => void answer('decline')}>Decline</button>
          <button type="button" className="h-8 px-4 rounded-full text-[12.5px] font-semibold bg-oracle-text text-[#0e0e13] hover:brightness-110" onClick={() => void answer('accept')}>Accept</button>
        </div>
      </div>
    </div>,
    document.body,
  );
}
