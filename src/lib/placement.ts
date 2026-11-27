// Where a job runs, and when — a line-for-line port of the coordinator's
// cluster/nexus_cluster/server/placement.py, so the New job sheet can
// preview placement live. The coordinator still decides; this only has to
// agree with it. cluster/tests/test_placement_parity.py runs both on the
// same cases. Keep this file free of imports so Node can run it directly.

export type JobAccelerator = 'any' | 'cuda' | 'appleGPU' | 'cpu';

export interface PlacementNode {
  id: string;
  name: string;
  accelerator: 'cuda' | 'appleGPU' | 'none';
  hardware: string;
  gpu_memory_gb: number;          // what the scheduler may hand out
  cpu_threads: number;
  ram_gb: number;
  cpu_first: boolean;             // CPU jobs try this node first
  portable: boolean;              // a laptop: it only runs what is pinned to it
  online: boolean;
}

export interface PlacementSpec {
  accelerator: JobAccelerator;
  gpu_memory_gb: number;
  memory_gb: number;              // RAM it needs; 0 says nothing, and nothing is reserved
  cpus: number;
}

export interface Placement {
  node_id: string | null;
  title: string;
  start: 'now' | 'queued' | 'never';
  reason: string;
  wait_s: number | null;          // known only when the blocking job has a time limit
}

/** Resources promised to running jobs on one node. */
export interface Reservation {
  gpu_gb: number;
  cpus: number;
  ram_gb: number;
  jobs: [name: string, endsAt: number | null][];
}

export const emptyReservation = (): Reservation => ({ gpu_gb: 0, cpus: 0, ram_gb: 0, jobs: [] });

export const reserve = (r: Record<string, Reservation>, nodeId: string, name: string, gpuGb: number, cpus: number, endsAt: number | null, ramGb = 0) => {
  const x = (r[nodeId] ??= emptyReservation());
  x.gpu_gb += gpuGb;
  x.cpus += cpus;
  x.ram_gb += ramGb;
  x.jobs.push([name, endsAt]);
};

export const fmtGb = (v: number) => (Number.isInteger(v) ? String(v) : v.toFixed(1));

const title = (n: PlacementNode) => {
  const chip = n.hardware.split('·')[0].trim();
  return chip ? `${n.name} · ${chip}` : n.name;
};

const EPS = 1e-9;
const SYSTEM_RAM_GB = 4;   // what a node keeps for its OS, its agent and (on atlas) the coordinator

/** RAM jobs may hold on a node. Apple GPU memory is the same RAM, so what macOS lets the GPU wire always counts. */
const ramLimit = (n: PlacementNode) => Math.max(n.ram_gb - SYSTEM_RAM_GB, n.accelerator === 'appleGPU' ? n.gpu_memory_gb : 0, 0);
const ramNeed = (spec: PlacementSpec, n: PlacementNode) => spec.memory_gb + (spec.accelerator !== 'cpu' && n.accelerator === 'appleGPU' ? spec.gpu_memory_gb : 0);
const ramUsed = (r: Reservation, n: PlacementNode) => r.ram_gb + (n.accelerator === 'appleGPU' ? r.gpu_gb : 0);

/** `now` is epoch seconds, like the coordinator's time.time(). */
export function place(spec: PlacementSpec, nodes: PlacementNode[], reserved: Record<string, Reservation>,
                      now: number = Date.now() / 1000, only: string | null = null): Placement {
  if (only) nodes = nodes.filter((n) => n.id === only);
  else if (nodes.some((n) => !n.portable)) nodes = nodes.filter((n) => !n.portable);
  const accel = spec.accelerator;
  let kind: string, candidates: PlacementNode[];
  if (accel === 'cpu') [kind, candidates] = ['', nodes.filter((n) => n.cpu_threads > 0)];
  else if (accel === 'cuda') [kind, candidates] = ['CUDA', nodes.filter((n) => n.accelerator === 'cuda')];
  else if (accel === 'appleGPU') [kind, candidates] = ['Apple GPU', nodes.filter((n) => n.accelerator === 'appleGPU')];
  else [kind, candidates] = ['GPU', nodes.filter((n) => n.accelerator !== 'none')];
  if (!candidates.length) {
    return { node_id: null, title: 'No node', start: 'never', wait_s: null,
             reason: `No ${kind ? kind + ' ' : ''}node is set up in this cluster.` };
  }

  const gpu = accel !== 'cpu' ? spec.gpu_memory_gb : 0;
  const capable = candidates.filter((n) => gpu <= n.gpu_memory_gb + EPS && spec.cpus <= n.cpu_threads && ramNeed(spec, n) <= ramLimit(n) + EPS);
  if (!capable.length) {
    const closest = candidates.reduce((a, n) => (n.gpu_memory_gb > a.gpu_memory_gb ? n : a));
    let reason: string;
    if (spec.cpus > closest.cpu_threads) {
      reason = `${closest.name} has ${closest.cpu_threads} CPU threads, fewer than the ${spec.cpus} requested.`;
    } else if (gpu <= closest.gpu_memory_gb + EPS) {
      reason = `${closest.name} can give jobs ${fmtGb(ramLimit(closest))} GB of RAM, less than the `
        + `${fmtGb(ramNeed(spec, closest))} GB this one needs.`;
    } else if (closest.accelerator === 'appleGPU') {
      reason = `By default macOS lets the GPU use about ${fmtGb(closest.gpu_memory_gb)} GB of `
        + `${closest.name}’s memory. Lower GPU memory to ${Math.trunc(closest.gpu_memory_gb)} GB or less, `
        + 'or choose NVIDIA CUDA.';
    } else {
      reason = `${closest.name} has ${fmtGb(closest.gpu_memory_gb)} GB of GPU memory, less than the `
        + `${fmtGb(gpu)} GB requested.`;
    }
    return { node_id: closest.id, title: title(closest), start: 'never', reason, wait_s: null };
  }

  const online = capable.filter((n) => n.online);
  if (!online.length) {
    const n = capable[0];
    return { node_id: n.id, title: title(n), start: 'queued', wait_s: null,
             reason: `${n.name} is offline. The job waits until it is back.` };
  }

  const res = (n: PlacementNode) => reserved[n.id] ?? emptyReservation();
  const fitsNow = (n: PlacementNode) => gpu <= n.gpu_memory_gb - res(n).gpu_gb + EPS && spec.cpus <= n.cpu_threads - res(n).cpus
    && ramNeed(spec, n) <= ramLimit(n) - ramUsed(res(n), n) + EPS;
  /** Seconds until the node's running jobs end, if every one of them has a time limit. */
  const wait = (n: PlacementNode): number | null => {
    const ends = res(n).jobs.map(([, e]) => e);
    if (!ends.length || ends.some((e) => e === null)) return null;
    return Math.max(0, Math.min(...(ends as number[])) - now);
  };
  const idle = (n: PlacementNode) => n.cpu_threads - res(n).cpus;
  // Python compares these tuples element by element: not-fitting last, then (CPU jobs) the cpu_first node, then
  // shortest wait, then (CPU jobs) most idle CPU, then CUDA first. min() keeps the first of equal keys, so ties keep node order.
  const rank = (n: PlacementNode): number[] => {
    const w = wait(n);
    return [Number(!fitsNow(n)), Number(accel === 'cpu' && !n.cpu_first), w === null ? Infinity : w, accel === 'cpu' ? -idle(n) : 0, Number(n.accelerator !== 'cuda')];
  };
  const less = (a: number[], b: number[]) => { for (let i = 0; i < a.length; i++) if (a[i] !== b[i]) return a[i] < b[i]; return false; };
  const best = online.reduce((a, n) => (less(rank(n), rank(a)) ? n : a));

  const first = candidates.find((n) => n.cpu_first);
  let reason: string;
  if (accel === 'cpu' && best.cpu_first) reason = `${best.name} is the first choice for CPU jobs.`;
  else if (accel === 'cpu' && first) reason = `${first.name}, the first choice for CPU jobs, can't take this now, so it goes to ${best.name}.`;
  else if (accel === 'cpu') reason = `${best.name} has the most idle CPU. CPU-only training will be far slower than on a GPU.`;
  else if (candidates.length === 1) reason = `${best.name} is the only ${kind} node.`;
  else if (candidates.some((n) => n.id !== best.id && gpu > n.gpu_memory_gb)) reason = `${best.name} is the only node that can hold a ${fmtGb(gpu)} GB GPU request.`;
  else reason = `${best.name} can start this soonest.`;

  if (fitsNow(best)) return { node_id: best.id, title: title(best), start: 'now', reason, wait_s: null };
  const blockers = res(best).jobs.map(([name]) => name);
  if (blockers.length) reason += ` It starts when ${blockers[0]} finishes` + (blockers.length > 1 ? ` (or ${blockers.length - 1} more)` : '') + '.';
  return { node_id: best.id, title: title(best), start: 'queued', reason, wait_s: wait(best) };
}

/** Why a single node can't take the job right now, or null if it can. For per-card stamps. */
export function fitOn(spec: PlacementSpec, n: PlacementNode, reserved: Record<string, Reservation>): string | null {
  if (spec.accelerator === 'cuda' && n.accelerator !== 'cuda') return 'needs CUDA';
  if (spec.accelerator === 'appleGPU' && n.accelerator !== 'appleGPU') return 'needs an Apple GPU';
  if (spec.accelerator === 'any' && n.accelerator === 'none') return 'no GPU';
  if (!n.online) return 'offline';
  const gpu = spec.accelerator !== 'cpu' ? spec.gpu_memory_gb : 0, r = reserved[n.id] ?? emptyReservation();
  if (gpu > n.gpu_memory_gb + EPS) return `only ${fmtGb(n.gpu_memory_gb)} GB GPU memory`;
  if (spec.cpus > n.cpu_threads) return `only ${n.cpu_threads} CPU threads`;
  if (ramNeed(spec, n) > ramLimit(n) + EPS) return `only ${fmtGb(ramLimit(n))} GB RAM for jobs`;
  if (gpu > n.gpu_memory_gb - r.gpu_gb + EPS) return `${fmtGb(Math.max(0, n.gpu_memory_gb - r.gpu_gb))} GB free now`;
  if (spec.cpus > n.cpu_threads - r.cpus) return `${Math.max(0, n.cpu_threads - r.cpus)} CPU threads free now`;
  if (ramNeed(spec, n) > ramLimit(n) - ramUsed(r, n) + EPS) return `${fmtGb(Math.max(0, ramLimit(n) - ramUsed(r, n)))} GB RAM free now`;
  return null;
}
