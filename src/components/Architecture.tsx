import { motion } from 'framer-motion';
import {
  Server, Network, GitBranch, Activity, Workflow,
  Radio, Box, ShieldCheck, Cpu,
} from 'lucide-react';
import type { LucideIcon } from 'lucide-react';
import type { ReactNode } from 'react';

// ─── Shared scaffolding ─────────────────────────────────────────────────────
const Section = ({ id, title, eyebrow, icon: Icon, children }: { id: string; title: string; eyebrow?: string; icon: LucideIcon; children: ReactNode }) => (
  <motion.section
    id={id}
    initial={{ opacity: 0, y: 16 }}
    whileInView={{ opacity: 1, y: 0 }}
    viewport={{ once: true }}
    transition={{ duration: 0.4 }}
    className="mb-20 scroll-mt-24"
  >
    <div className="flex items-center gap-4 mb-6">
      <div className="p-3 rounded-xl bg-oracle-accent/10 border border-oracle-accent/20">
        <Icon size={20} className="text-oracle-accent" />
      </div>
      <div>
        {eyebrow && (
          <p className="text-[10px] font-semibold uppercase tracking-[0.25em] text-oracle-accent mb-1.5">{eyebrow}</p>
        )}
        <h2 className="text-2xl font-light text-white tracking-tight italic">{title}</h2>
      </div>
    </div>
    <div className="text-oracle-muted leading-relaxed space-y-5 text-[15px]">
      {children}
    </div>
  </motion.section>
);

const Card = ({ title, accent = '#a4c4dc', children }: { title: ReactNode; accent?: string; children: ReactNode }) => (
  <div className="bg-white/[0.02] border border-white/5 rounded-2xl p-5 hover:border-white/15 transition-colors">
    <h3 className="text-sm font-semibold text-white tracking-tight flex items-center gap-2.5 mb-3">
      <span className="w-1.5 h-1.5 rounded-full" style={{ background: accent, boxShadow: `0 0 8px ${accent}` }} />
      {title}
    </h3>
    <div className="text-[13px] text-oracle-muted leading-relaxed space-y-2">{children}</div>
  </div>
);

const Code = ({ children }: { children: ReactNode }) => (
  <pre className="bg-black/50 border border-white/5 rounded-xl p-4 overflow-x-auto text-[12px] font-mono leading-relaxed text-white/90 custom-scrollbar my-3">
    <code>{children}</code>
  </pre>
);

const Stat = ({ label, value, sub, accent = '#a4c4dc' }: { label: string; value: ReactNode; sub?: string; accent?: string }) => (
  <div className="bg-white/[0.02] border border-white/5 rounded-2xl p-4">
    <p className="text-[10px] font-semibold uppercase tracking-[0.18em] text-oracle-muted opacity-70 mb-2">{label}</p>
    <p className="text-2xl font-light tracking-tight tabular-nums" style={{ color: accent }}>{value}</p>
    {sub && <p className="text-[10px] text-oracle-muted mt-1 opacity-70">{sub}</p>}
  </div>
);

const Tag = ({ children, color = 'rgba(255,255,255,0.04)', text = '#cbd5e1' }: { children: ReactNode; color?: string; text?: string }) => (
  <span className="inline-flex items-center px-2.5 py-1 rounded-md text-[10px] font-mono"
        style={{ background: color, color: text, border: `1px solid ${text}22` }}>
    {children}
  </span>
);

// ─── Main ────────────────────────────────────────────────────────────────────
export const Architecture = () => {
  return (
    <div className="flex-1 overflow-y-auto custom-scrollbar">
      <div className="max-w-5xl mx-auto px-4 sm:px-6 md:px-8 py-6 sm:py-12 space-y-10 sm:space-y-12">

        {/* ─── Hero ───────────────────────────────────────────────────── */}
        <header>
          <div className="inline-flex items-center gap-2 px-3 py-1 rounded-full bg-oracle-accent/10 border border-oracle-accent/20 mb-5">
            <Server size={12} className="text-oracle-accent" />
            <span className="text-[10px] font-semibold uppercase tracking-[0.2em] text-oracle-accent">Engineering · Control Plane</span>
          </div>
          <h1 className="text-4xl md:text-5xl font-extralight text-white tracking-tight leading-[1.1] italic mb-5 max-w-3xl">
            How FERMION is <span className="text-oracle-accent font-light not-italic">actually built</span>.
          </h1>
          <p className="text-base text-oracle-muted max-w-2xl leading-relaxed">
            An agent on every machine in the house, one coordinator that queues jobs and places
            each on the node that fits it, and a bridge that mirrors the cluster into Firestore.
            The apps never talk to the machines: they write requests to Firestore, the bridge acts
            on them and writes the results back, and every screen is a Firestore subscription.
          </p>

          <div className="grid grid-cols-2 md:grid-cols-4 gap-3 mt-10">
            <Stat label="Scheduler" value="Coordinator" sub="on atlas, always on · port 7420" accent="#a4c4dc" />
            <Stat label="Agent" value="nexus-agent" sub="on every node · port 7421" accent="#cfd8e6" />
            <Stat label="Bus" value="Firestore" sub="written by the bridge (Admin SDK)" accent="#94a3b8" />
            <Stat label="Who can run" value="Owner only" sub="rules + the coordinator's owners" accent="#bee3eb" />
          </div>
        </header>

        {/* ─── Architecture overview ───────────────────────────────────── */}
        <Section id="overview" title="Architecture at a glance" eyebrow="Map" icon={Workflow}>
          <p>
            The coordinator came from Duet, the native Mac app this cluster used to run on. It keeps
            the queue in <code className="font-mono text-white/80">~/.duet/jobs.db</code> on atlas, polls
            the agents over the LAN with a shared token, and runs the Firestore bridge.
          </p>
          <Code>{`Fermion (web · Mac app)     Firestore                    atlas
─────────────────────       ─────────                    ─────
New job, Sweeps   ── write → /run_requests ──┐            nexus-coordinator
Outputs           ── write → /output_requests├─ drain ──→   bridge · queue · placement
Inference         ── write → /inference_requests             │
                                             │               │ HTTP + token (LAN)
Fleet, Silicon    ← listen ─ /pods  ←────────┤               ▼
Mission, Sweeps   ← listen ─ /runs  ←────────┤   mirror   nexus-agent on forge,
Log tail          ← listen ─ /run_logs ←─────┤            atlas, quartz, …
Inference         ← listen ─ /inference/state┘`}</Code>
          <p>
            <strong className="text-white/90">One writer.</strong> Only the bridge writes cluster state
            (/pods, /runs, /run_logs, /inference). It writes with the Admin SDK, which bypasses the
            rules; the rules decide only what the apps may read and request.
          </p>
        </Section>

        {/* ─── Jobs ────────────────────────────────────────────────────── */}
        <Section id="jobs" title="Jobs · from New job to a node" eyebrow="/run_requests → /runs" icon={Box}>
          <p>
            New job writes <code className="font-mono text-white/80">{'{kind: "job", job, status: "pending"}'}</code>.
            The bridge validates the job (a pydantic <Tag>JobSpec</Tag>), checks the requester is an
            owner, queues it and marks the request <Tag>claimed</Tag> with its job ids, or{' '}
            <Tag>rejected</Tag> with a reason the sheet shows.
          </p>
          <div className="grid md:grid-cols-2 gap-3 mt-4">
            <Card title="Placement" accent="#a4c4dc">
              <p>
                Each job asks for an accelerator (CUDA, Apple GPU, CPU or any), GPU memory and CPU
                threads. Placement picks the node that fits soonest, counting memory already held by
                running jobs, and says why. <Tag>node</Tag> pins a job to one machine. New job runs
                the same algorithm in the browser (<code className="font-mono text-white/80">placement.ts</code>,
                tested against <code className="font-mono text-white/80">placement.py</code>) to show
                where a job would land.
              </p>
            </Card>
            <Card title="Projects" accent="#cfd8e6">
              <p>
                A project folder travels as a deterministic .tar.gz in ~900 KB Firestore chunks
                (<code className="font-mono text-white/80">/project_chunks</code>), since there is no
                Storage bucket. The bridge checks the sha256, the agent unpacks it into the job's
                folder and sets up its <Tag>uv</Tag> environment.
              </p>
            </Card>
            <Card title="Progress and metrics" accent="#94a3b8">
              <p>
                Jobs print <Tag>DUET_PROGRESS 0.4</Tag> and <Tag>DUET_METRIC loss=0.73</Tag>; the agent
                parses them and the bridge writes them to /runs at most every 5 s per job.
              </p>
            </Card>
            <Card title="Sweeps" accent="#bee3eb">
              <p>
                A job with parameters becomes one trial per combination, each adding{' '}
                <Tag>--name value</Tag> to the command, run one at a time. The trials share a{' '}
                <Tag>sweep_id</Tag> and record their values in <Tag>trial</Tag>.
              </p>
            </Card>
          </div>
        </Section>

        {/* ─── Runs ────────────────────────────────────────────────────── */}
        <Section id="runs" title="Runs · observed state" eyebrow="/runs/{jobId}" icon={Activity}>
          <Code>{`{
  run_id, pod_id,                    // 'queue' while waiting for a node
  spec: { name }, kind,              // 'job' | 'serve'
  status: 'queued' | 'starting' | 'running' | 'completed' | 'failed' | 'cancelled',
  queued_at, started_at, finished_at, exit_code, reason,
  progress, progress_label, metric: { name, values },
  accelerator, gpu_memory_gb, cpus, time_limit_hours, project_name,
  sweep_id, trial,                   // sweeps
  cancel_requested, created_by_uid
}`}</Code>
          <div className="grid md:grid-cols-2 gap-3 mt-4">
            <Card title="Logs and outputs, on demand" accent="#a4c4dc">
              <p>
                Opening a log sets <Tag>watch_until</Tag> on /run_logs; the bridge mirrors the last
                200 KB every 2 s while someone is watching. Outputs (what the job wrote to{' '}
                <Tag>$DUET_OUTPUT_DIR</Tag>) are packed on request and sent back in chunks.
              </p>
            </Card>
            <Card title="Cancellation" accent="#cfd8e6">
              <p>
                The job's creator can flip <code className="font-mono text-white/80">cancel_requested</code>.
                The bridge sees it within 3 s and asks the coordinator to stop the job: queued jobs
                leave the queue, running ones are stopped by their agent.
              </p>
            </Card>
          </div>
        </Section>

        {/* ─── Agent ───────────────────────────────────────────────────── */}
        <Section id="agent" title="Agent · the node-side executor" eyebrow="cluster/nexus_cluster/agent" icon={Radio}>
          <p>
            A small FastAPI service on each node. The coordinator polls it; it never calls out.
          </p>
          <div className="grid md:grid-cols-3 gap-3 mt-2">
            <Card title="Inventory and health" accent="#a4c4dc">
              <p>
                Hardware without root (<Tag color="rgba(255,255,255,0.06)">nvidia-smi</Tag>, ioreg,
                psutil): GPU memory, utilisation, temperatures, and health checks the Fleet card shows.
              </p>
            </Card>
            <Card title="Runner" accent="#cfd8e6">
              <p>
                Runs each job in <code className="font-mono text-white/80">~/.duet/work/&lt;job&gt;</code>,
                with its log, a time limit and an output folder, and keeps running if the coordinator
                restarts.
              </p>
            </Card>
            <Card title="Models" accent="#94a3b8">
              <p>
                GGUF files in <code className="font-mono text-white/80">~/.duet/models</code>, downloads,
                and the llama.cpp tools (<Tag>llama-server</Tag>, <Tag>rpc-server</Tag>) for inference.
              </p>
            </Card>
          </div>
          <p className="mt-4">
            <strong className="text-white/90">Starts at login.</strong> A LaunchAgent on macOS, a
            scheduled task on Windows, installed by <code className="font-mono text-white/80">cluster/scripts/deploy.sh</code>.
            Adding a machine is two commands and a line in <code className="font-mono text-white/80">cluster.toml</code>;
            it gets the next name and colour from <code className="font-mono text-white/80">accents.py</code>.
          </p>
        </Section>

        {/* ─── Inference ───────────────────────────────────────────────── */}
        <Section id="inference" title="Inference · serving as scheduling" eyebrow="/inference/state" icon={Cpu}>
          <p>
            The coordinator plans how each model could be served at a few context sizes: on one
            node, or split across two (llama.cpp RPC), with the memory each node needs and an
            estimated speed. Serving is ordinary scheduling: a <Tag>llama-server</Tag> job, plus an{' '}
            <Tag>rpc-server</Tag> job on the second node for a split. Each serve gets its own random
            API key, shown in the Inference tab and kept out of /runs and the logs.
          </p>
        </Section>

        {/* ─── Auth ────────────────────────────────────────────────────── */}
        <Section id="auth" title="Auth · owner only, checked twice" eyebrow="Identity model" icon={ShieldCheck}>
          <div className="grid md:grid-cols-3 gap-3">
            <Card title="Firestore rules" accent="#a4c4dc">
              Requests that run code (jobs, outputs, inference, project uploads) may be created only
              by an admin: an email allowlist in <code className="font-mono text-white/80">isAdmin()</code>.
            </Card>
            <Card title="The bridge" accent="#cfd8e6">
              Checks again before acting: the requester's Firebase account email must be in{' '}
              <Tag>owners</Tag> in the coordinator's <code className="font-mono text-white/80">cluster.toml</code>.
            </Card>
            <Card title="On the LAN" accent="#94a3b8">
              Coordinator and agents share a token (<code className="font-mono text-white/80">~/.duet/token</code>);
              inference endpoints take their own per-serve key instead.
            </Card>
          </div>
        </Section>

        {/* ─── Tech stack ──────────────────────────────────────────────── */}
        <Section id="stack" title="Tech stack" eyebrow="Stack" icon={GitBranch}>
          <div className="grid grid-cols-2 md:grid-cols-3 gap-3">
            <Card title="Frontend" accent="#a4c4dc">
              React 19 · Vite · Tailwind 4 · Framer Motion · Recharts. Also a desktop app (Electron)
              that can reach the LAN inference endpoint.
            </Card>
            <Card title="Control plane" accent="#cfd8e6">
              Direct local coordinator (<code className="font-mono text-white/80">nexus-coordinator</code> on{' '}
              <code className="font-mono text-white/80">:7420</code>) or optional cloud relay bridge for remote
              access and push notifications.
            </Card>
            <Card title="Cluster" accent="#94a3b8">
              Python 3.12 · FastAPI · httpx · pydantic · firebase-admin, in{' '}
              <code className="font-mono text-white/80">cluster/</code> with its own tests.
            </Card>
            <Card title="Observability" accent="#bee3eb">
              The Console tab is derived from /pods + /runs in the browser. On the machines:{' '}
              <code className="font-mono text-white/80">deploy.sh status</code> and{' '}
              <code className="font-mono text-white/80">deploy.sh logs</code>.
            </Card>
            <Card title="Deploy" accent="#cbd5e1">
              The site: push to main (CI) or <code className="font-mono text-white/80">./scripts/redeploy.sh</code>.
              The cluster: <code className="font-mono text-white/80">cluster/scripts/deploy.sh</code> from the Mac.
            </Card>
            <Card title="Reference docs" accent="#a4c4dc">
              <code className="font-mono text-white/80">docs/CONTROL_PLANE.md</code>,
              <code className="font-mono text-white/80"> cluster/README.md</code>,
              <code className="font-mono text-white/80"> docs/DUET_MERGE.md</code> — the
              technical contracts in long-form text.
            </Card>
          </div>
        </Section>

        {/* ─── Footer ──────────────────────────────────────────────────── */}
        <footer className="pt-10 border-t border-white/5">
          <div className="flex items-center gap-2 text-[10px] text-oracle-muted uppercase tracking-[0.25em]">
            <Network size={12} />
            <span>Architecture · single source of truth in docs/CONTROL_PLANE.md</span>
          </div>
        </footer>

      </div>
    </div>
  );
};
