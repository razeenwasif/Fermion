import { Activity, Box, Cpu, GitBranch, Radio, ShieldCheck, Workflow } from 'lucide-react';
import { CodeBlock, DocCard, DocPage, Section, Tag } from './shell/Doc';

export const Architecture = () => (
  <DocPage
    title="How Fermion is built"
    footer="Single source of truth: docs/CONTROL_PLANE.md"
    intro={<>
            An agent on every machine in the house, one coordinator that queues jobs and places
            each on the node that fits it, and a bridge that mirrors the cluster into Firestore.
            The apps never talk to the machines: they write requests to Firestore, the bridge acts
            on them and writes the results back, and every screen is a Firestore subscription.
    </>}
  >
      <dl className="mt-6 grid grid-cols-2 md:grid-cols-4 gap-2.5">
        {([
          ['Scheduler', 'Coordinator', 'on atlas, always on · port 7420'],
          ['Agent', 'nexus-agent', 'on every node · port 7421'],
          ['Bus', 'Firestore', 'written by the bridge (Admin SDK)'],
          ["Who can run", "Owner only", "rules + the coordinator's owners"],
        ] as const).map(([label, value, sub]) => (
          <div key={label} className="rounded-[10px] bg-[var(--v-s1)] p-3.5">
            <dt className="caps">{label}</dt>
            <dd className="mt-1 text-[14px] font-semibold tracking-[-0.01em]">{value}</dd>
            <dd className="mt-0.5 text-[11.5px] leading-snug text-[var(--v-faint)]">{sub}</dd>
          </div>
        ))}
      </dl>


      {/* ─── Architecture overview ───────────────────────────────────── */}
      <Section id="overview" title="Architecture at a glance" eyebrow="Map" icon={Workflow}>
        <p>
          The coordinator came from Duet, the native Mac app this cluster used to run on. It keeps
          the queue in <code className="font-mono text-[0.92em] text-oracle-text">~/.duet/jobs.db</code> on atlas, polls
          the agents over the LAN with a shared token, and runs the Firestore bridge.
        </p>
        <CodeBlock>{`Fermion (web · Mac app)     Firestore                    atlas
─────────────────────       ─────────                    ─────
New job, Sweeps   ── write → /run_requests ──┐            nexus-coordinator
Outputs           ── write → /output_requests├─ drain ──→   bridge · queue · placement
Inference         ── write → /inference_requests             │
                                           │               │ HTTP + token (LAN)
Fleet, Silicon    ← listen ─ /pods  ←────────┤               ▼
Mission, Sweeps   ← listen ─ /runs  ←────────┤   mirror   nexus-agent on forge,
Log tail          ← listen ─ /run_logs ←─────┤            atlas, quartz, …
Inference         ← listen ─ /inference/state┘`}</CodeBlock>
        <p>
          <strong className="text-oracle-text">One writer.</strong> Only the bridge writes cluster state
          (/pods, /runs, /run_logs, /inference). It writes with the Admin SDK, which bypasses the
          rules; the rules decide only what the apps may read and request.
        </p>
      </Section>

      {/* ─── Jobs ────────────────────────────────────────────────────── */}
      <Section id="jobs" title="Jobs · from New job to a node" eyebrow="/run_requests → /runs" icon={Box}>
        <p>
          New job writes <code className="font-mono text-[0.92em] text-oracle-text">{'{kind: "job", job, status: "pending"}'}</code>.
          The bridge validates the job (a pydantic <Tag>JobSpec</Tag>), checks the requester is an
          owner, queues it and marks the request <Tag>claimed</Tag> with its job ids, or{' '}
          <Tag>rejected</Tag> with a reason the sheet shows.
        </p>
        <div className="grid md:grid-cols-2 gap-2.5">
          <DocCard title="Placement">
            <p>
              Each job asks for an accelerator (CUDA, Apple GPU, CPU or any), GPU memory and CPU
              threads. Placement picks the node that fits soonest, counting memory already held by
              running jobs, and says why. <Tag>node</Tag> pins a job to one machine. New job runs
              the same algorithm in the browser (<code className="font-mono text-[0.92em] text-oracle-text">placement.ts</code>,
              tested against <code className="font-mono text-[0.92em] text-oracle-text">placement.py</code>) to show
              where a job would land.
            </p>
          </DocCard>
          <DocCard title="Projects">
            <p>
              A project folder travels as a deterministic .tar.gz in ~900 KB Firestore chunks
              (<code className="font-mono text-[0.92em] text-oracle-text">/project_chunks</code>), since there is no
              Storage bucket. The bridge checks the sha256, the agent unpacks it into the job's
              folder and sets up its <Tag>uv</Tag> environment.
            </p>
          </DocCard>
          <DocCard title="Progress and metrics">
            <p>
              Jobs print <Tag>DUET_PROGRESS 0.4</Tag> and <Tag>DUET_METRIC loss=0.73</Tag>; the agent
              parses them and the bridge writes them to /runs at most every 5 s per job.
            </p>
          </DocCard>
          <DocCard title="Sweeps">
            <p>
              A job with parameters becomes one trial per combination, each adding{' '}
              <Tag>--name value</Tag> to the command, run one at a time. The trials share a{' '}
              <Tag>sweep_id</Tag> and record their values in <Tag>trial</Tag>.
            </p>
          </DocCard>
        </div>
      </Section>

      {/* ─── Runs ────────────────────────────────────────────────────── */}
      <Section id="runs" title="Runs · observed state" eyebrow="/runs/{jobId}" icon={Activity}>
        <CodeBlock>{`{
  run_id, pod_id,                    // 'queue' while waiting for a node
  spec: { name }, kind,              // 'job' | 'serve'
  status: 'queued' | 'starting' | 'running' | 'completed' | 'failed' | 'cancelled',
  queued_at, started_at, finished_at, exit_code, reason,
  progress, progress_label, metric: { name, values },
  accelerator, gpu_memory_gb, cpus, time_limit_hours, project_name,
  sweep_id, trial,                   // sweeps
  cancel_requested, created_by_uid
}`}</CodeBlock>
        <div className="grid md:grid-cols-2 gap-2.5">
          <DocCard title="Logs and outputs, on demand">
            <p>
              Opening a log sets <Tag>watch_until</Tag> on /run_logs; the bridge mirrors the last
              200 KB every 2 s while someone is watching. Outputs (what the job wrote to{' '}
              <Tag>$DUET_OUTPUT_DIR</Tag>) are packed on request and sent back in chunks.
            </p>
          </DocCard>
          <DocCard title="Cancellation">
            <p>
              The job's creator can flip <code className="font-mono text-[0.92em] text-oracle-text">cancel_requested</code>.
              The bridge sees it within 3 s and asks the coordinator to stop the job: queued jobs
              leave the queue, running ones are stopped by their agent.
            </p>
          </DocCard>
        </div>
      </Section>

      {/* ─── Agent ───────────────────────────────────────────────────── */}
      <Section id="agent" title="Agent · the node-side executor" eyebrow="cluster/nexus_cluster/agent" icon={Radio}>
        <p>
          A small FastAPI service on each node. The coordinator polls it; it never calls out.
        </p>
        <div className="grid md:grid-cols-3 gap-2.5">
          <DocCard title="Inventory and health">
            <p>
              Hardware without root (<Tag>nvidia-smi</Tag>, ioreg,
              psutil): GPU memory, utilisation, temperatures, and health checks the Fleet card shows.
            </p>
          </DocCard>
          <DocCard title="Runner">
            <p>
              Runs each job in <code className="font-mono text-[0.92em] text-oracle-text">~/.duet/work/&lt;job&gt;</code>,
              with its log, a time limit and an output folder, and keeps running if the coordinator
              restarts.
            </p>
          </DocCard>
          <DocCard title="Models">
            <p>
              GGUF files in <code className="font-mono text-[0.92em] text-oracle-text">~/.duet/models</code>, downloads,
              and the llama.cpp tools (<Tag>llama-server</Tag>, <Tag>rpc-server</Tag>) for inference.
            </p>
          </DocCard>
        </div>
        <p>
          <strong className="text-oracle-text">Starts at login.</strong> A LaunchAgent on macOS, a
          scheduled task on Windows, installed by <code className="font-mono text-[0.92em] text-oracle-text">cluster/scripts/deploy.sh</code>.
          Adding a machine is two commands and a line in <code className="font-mono text-[0.92em] text-oracle-text">cluster.toml</code>;
          it gets the next name and colour from <code className="font-mono text-[0.92em] text-oracle-text">accents.py</code>.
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
        <div className="grid md:grid-cols-3 gap-2.5">
          <DocCard title="Firestore rules">
            Requests that run code (jobs, outputs, inference, project uploads) may be created only
            by an admin: an email allowlist in <code className="font-mono text-[0.92em] text-oracle-text">isAdmin()</code>.
          </DocCard>
          <DocCard title="The bridge">
            Checks again before acting: the requester's Firebase account email must be in{' '}
            <Tag>owners</Tag> in the coordinator's <code className="font-mono text-[0.92em] text-oracle-text">cluster.toml</code>.
          </DocCard>
          <DocCard title="On the LAN">
            Coordinator and agents share a token (<code className="font-mono text-[0.92em] text-oracle-text">~/.duet/token</code>);
            inference endpoints take their own per-serve key instead.
          </DocCard>
        </div>
      </Section>

      {/* ─── Tech stack ──────────────────────────────────────────────── */}
      <Section id="stack" title="Tech stack" eyebrow="Stack" icon={GitBranch}>
        <div className="grid grid-cols-2 md:grid-cols-3 gap-2.5">
          <DocCard title="Frontend">
            React 19 · Vite · Tailwind 4 · Framer Motion · Recharts. Also a desktop app (Electron)
            that can reach the LAN inference endpoint.
          </DocCard>
          <DocCard title="Control plane">
            Direct local coordinator (<code className="font-mono text-[0.92em] text-oracle-text">nexus-coordinator</code> on{' '}
            <code className="font-mono text-[0.92em] text-oracle-text">:7420</code>) or optional cloud relay bridge for remote
            access and push notifications.
          </DocCard>
          <DocCard title="Cluster">
            Python 3.12 · FastAPI · httpx · pydantic · firebase-admin, in{' '}
            <code className="font-mono text-[0.92em] text-oracle-text">cluster/</code> with its own tests.
          </DocCard>
          <DocCard title="Observability">
            The Console tab is derived from /pods + /runs in the browser. On the machines:{' '}
            <code className="font-mono text-[0.92em] text-oracle-text">deploy.sh status</code> and{' '}
            <code className="font-mono text-[0.92em] text-oracle-text">deploy.sh logs</code>.
          </DocCard>
          <DocCard title="Deploy">
            The site: push to main (CI) or <code className="font-mono text-[0.92em] text-oracle-text">./scripts/redeploy.sh</code>.
            The cluster: <code className="font-mono text-[0.92em] text-oracle-text">cluster/scripts/deploy.sh</code> from the Mac.
          </DocCard>
          <DocCard title="Reference docs">
            <code className="font-mono text-[0.92em] text-oracle-text">docs/CONTROL_PLANE.md</code>,
            <code className="font-mono text-[0.92em] text-oracle-text"> cluster/README.md</code>,
            <code className="font-mono text-[0.92em] text-oracle-text"> docs/DUET_MERGE.md</code> — the
            technical contracts in long-form text.
          </DocCard>
        </div>
      </Section>
  </DocPage>
);
