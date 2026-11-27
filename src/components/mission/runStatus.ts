import { isWaiting, type Run } from '../../lib/runs';

// One palette for run status across the timeline, drawer and run cards.
// Muted on purpose: the ice-blue accent marks "live", everything else is
// quiet so a failure is the only warm colour on screen.
export const RUN_STATUS: Record<Run['status'], { label: string; dot: string; text: string }> = {
  held:      { label: 'Waiting for you', dot: 'bg-transparent shadow-[inset_0_0_0_1.5px_var(--v-warn)]', text: 'text-[var(--v-warn)]' },
  queued:    { label: 'Queued',    dot: 'bg-transparent shadow-[inset_0_0_0_1.5px_rgb(var(--nexus-muted))]', text: 'text-oracle-muted' },
  starting:  { label: 'Starting',  dot: 'bg-[var(--v-warn)]',      text: 'text-[var(--v-warn)]' },
  running:   { label: 'Running',   dot: 'bg-oracle-accent shadow-[0_0_0_4px_rgb(var(--nexus-accent)/0.14),0_0_10px_rgb(var(--nexus-accent)/0.6)]', text: 'text-oracle-accent' },
  completed: { label: 'Completed', dot: 'bg-[var(--v-ok)]',        text: 'text-[var(--v-ok)]' },
  failed:    { label: 'Failed',    dot: 'bg-[var(--v-err)]',       text: 'text-[var(--v-err)]' },
  cancelled: { label: 'Cancelled', dot: 'bg-[var(--v-faint)]',     text: 'text-oracle-muted' },
};

export const isInFlight = (r: Run) => r.status === 'starting' || r.status === 'running';
/** Not finished yet: waiting in the coordinator's queue, or in flight. */
export const isActive = (r: Run) => isWaiting(r) || isInFlight(r);

/** In flight *and* its node is still reporting. The coordinator keeps a job running while its node is
 *  unreachable (it closes it out when the node comes back), so don't count it as live or let it drive ETAs
 *  and zoom meanwhile. */
export const isLive = (r: Run, pods: { id: string; status: string }[]) => {
  if (!isInFlight(r)) return false;
  const pod = pods.find((p) => p.id === r.pod_id);
  return !!pod && pod.status !== 'offline';
};
/** In flight on a node that isn't reporting. */
export const isStale = (r: Run, pods: { id: string; status: string }[]) => isInFlight(r) && !isLive(r, pods);

/** Finished runs can be deleted. One still queued or in flight can't: the coordinator would write it back. */
export const isDeletable = (r: Run) => !isWaiting(r) && !isInFlight(r);
