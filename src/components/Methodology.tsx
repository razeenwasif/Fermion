import { AlertCircle, GitBranch, Layers, Network, Rocket, ShieldCheck, Sparkles, Workflow } from 'lucide-react';
import { DocCard, DocPage, Section } from './shell/Doc';

const Slice = ({ n, title, summary }: { n: string; title: string; summary: string }) => (
  <div className="flex gap-3 py-2">
    <span className="w-5 flex-none font-mono text-[12px] leading-[19px] text-[var(--v-faint)]">{n}</span>
    <div className="min-w-0">
      <p className="text-[13px] font-semibold text-oracle-text">{title}</p>
      <p className="text-[12.5px] mt-0.5">{summary}</p>
    </div>
  </div>
);

export const Methodology = () => (
  <DocPage
    title="Why Fermion looks like this"
    footer="Decisions are tracked in docs/ROADMAP.md"
    intro={<>
            The Architecture tab covers <em>what</em> the pieces are. This one covers <em>why</em> —
            the choices behind a Firestore-backed control plane instead of a queue, why a
            scheduler on the LAN replaced the first per-pod agents in 2026-10, and a slice-by-slice
            rollout instead of a single big-bang launch. Every choice has an obvious-in-hindsight
            motivation and a less-obvious alternative we rejected.
    </>}
  >

      {/* ─── The coordinator ────────────────────────────────────────── */}
      <Section id="coordinator" title="Why a coordinator replaced pod_agent" eyebrow="2026-10 · the Duet merge" icon={Network}>
        <p>
          Fermion first ran one <code className="font-mono text-[0.92em] text-oracle-text">pod_agent.py</code> per machine,
          each claiming its own requests from Firestore. Meanwhile Duet, a native Mac app, ran the
          same house's machines with a scheduler in the middle. Duet had what pod_agent lacked:
          placement that counts memory, one queue across machines, and inference split over two
          nodes. Fermion had
          the interface and the cloud. Merging them meant keeping Duet's coordinator and Fermion's
          apps, and joining them with a bridge.
        </p>
        <div className="grid md:grid-cols-2 gap-2.5">
          <DocCard title="What the coordinator got us">
            <p>
              A job asks for hardware, not a machine; the coordinator decides where it fits and
              says why. Agents never touch Firestore, so there are no per-pod credentials to mint,
              and adding a machine is two commands and a line of config.
            </p>
          </DocCard>
          <DocCard title="What we gave up">
            <p>
              One machine (atlas) must stay on: if it's down, nothing new starts. Every request
              now takes a hop through the bridge (2–3 s), and the cluster's history lives in two
              places, jobs.db and /runs.
            </p>
          </DocCard>
        </div>
      </Section>

      {/* ─── Slice-by-slice rollout ─────────────────────────────────── */}
      <Section id="slices" title="Slice-by-slice rollout" eyebrow="Process · the pod_agent era" icon={Layers}>
        <p>
          Fermion first shipped as four slices, each a self-contained increment that left the system
          useful in its own right. The alternative — design the whole control plane up front,
          implement it, then flip the switch — would have hidden integration issues until the
          last day. The slice cadence let every commit run end-to-end against a real Firestore.
        </p>
        <div className="rounded-[10px] bg-[var(--v-s1)] px-4 py-2">
          <Slice n="1" title="/pods inventory + heartbeat + Fleet tab"
                 summary="Pod-agent skeleton, /pods schema, Firestore rules, Fleet card. End: a real pod registers + heartbeats; the dashboard shows it. No runs yet." />
          <Slice n="2" title="/runs + Mission live data + run_monitor.py"
                 summary="run_monitor.py tails training telemetry; Mission tab subscribes. End: a manually-launched training run shows up in the dashboard with live loss curves." />
          <Slice n="3" title="/run_requests + Start-Run modal + spawner"
                 summary="Dashboard can request runs; pod agents claim + spawn. End: clicking Start-Run on the dashboard actually launches training. The dashboard is now a control plane, not a viewer." />
          <Slice n="4" title="Cancellation + per-rank stale badges"
                 summary="Owner-toggle cancel_requested, spawner-side SIGTERM, multi-rank stale detection. End: full lifecycle, including bailing on a misbehaving run." />
        </div>
        <p>
          Each slice's Firestore rules went in first, so the dashboard could be developed
          against a real backend without bypassing security. The agents matched, not the
          other way around. The Duet merge went the same way, in four phases, each leaving
          the site working (<code className="font-mono text-[0.92em] text-oracle-text">docs/DUET_MERGE.md</code>).
        </p>
      </Section>

      {/* ─── Firestore vs alternatives ──────────────────────────────── */}
      <Section id="firestore" title="Why Firestore as the message bus" eyebrow="Backend choice" icon={Workflow}>
        <p>
          The obvious alternatives were a relational DB with a websocket layer (Postgres +
          something), a job queue (Celery, RQ, Kafka), or a dedicated agent protocol
          (gRPC + Envoy). All of them required hosting infrastructure that Fermion didn't have.
          Firestore is fully managed, has push-based subscriptions in the SDK, and the security
          rules ARE the API contract. The downsides — write quotas, no joins, no transactions
          across multiple documents — turned out not to bite for this workload.
        </p>
        <div className="grid md:grid-cols-2 gap-2.5">
          <DocCard title="What Firestore got us">
            <p>
              Push-based subscriptions out of the box (no websocket layer to build / scale).
              Rules-as-code mean the security model lives in version control, not in a wiki.
              Zero ops — no nodes to patch, no migrations to coordinate.
            </p>
          </DocCard>
          <DocCard title="What we gave up">
            <p>
              No joins — every dashboard projection denormalises in the browser. Writes are
              metered (1 write / sec / document is a real ceiling), so the bridge writes each
              running job at most every 5 s. No native event log — we synthesise one from
              /pods + /runs deltas in the Console tab.
            </p>
          </DocCard>
        </div>
      </Section>

      {/* ─── Custom claims ──────────────────────────────────────────── */}
      <Section id="claims" title="Why custom-claim auth, and why it went away" eyebrow="Identity · the pod_agent era" icon={ShieldCheck}>
        <p>
          The simpler-sounding option was "agent runs as a service-account, rules check the
          email matches an allow-list". That works for a single fleet but fails the moment you
          want a pod to write its own document and only its own document. With a static
          service-account identity, every agent shares the same write capability across all
          pods.
        </p>
        <p>
          Custom claims (<code className="font-mono text-[0.92em] text-oracle-text">pod_agent: true</code>,{' '}
          <code className="font-mono text-[0.92em] text-oracle-text">pod_id: 'pod-5090'</code>) let the security rules
          require both "the writer is an agent" AND "the writer's pod_id matches this document's
          ID". A leaked credential for pod-5090 cannot forge writes to pod-pro6k's row.
        </p>
        <DocCard title="The tradeoff we accepted">
          Claims need to be minted once per pod via the Admin SDK. We documented this in{' '}
          <code className="font-mono text-[0.92em] text-oracle-text">docs/archive/POD_MIGRATION.md</code> as a one-shot script.
          The alternative (rotating claims automatically) would have required a server-side
          component that we deliberately didn't have. Manual minting is acceptable when adding
          a pod is a once-a-month operation.
        </DocCard>
        <p>
          The coordinator made the problem disappear rather than solving it: with one writer
          (the bridge, on the Admin SDK) there are no per-pod identities to tell apart. The rules
          now only decide what the apps may read and request, and running anything is owner-only,
          checked by the rules and again by the coordinator.
        </p>
      </Section>

      {/* ─── Decoupling from Oracle ─────────────────────────────────── */}
      <Section id="decoupling" title="The decoupling story" eyebrow="Repo extraction" icon={GitBranch}>
        <p>
          Fermion started as a sibling shell inside the Oracle dashboard — same React build, two
          Firebase Hosting targets gated by a <code className="font-mono text-[0.92em] text-oracle-text">SITE</code>{' '}
          hostname check. That was the right shape for a month: zero infrastructure overhead,
          instant code sharing, and a quick path to two distinct URLs.
        </p>
        <p>
          What pushed us to extract: the visual redesign. Fermion's monochrome+ice-blue palette
          wanted to live somewhere different than Oracle's violet/cyan/pink rainbow, and the
          shared <code className="font-mono text-[0.92em] text-oracle-text">tailwind.config.js</code> was starting to
          grow per-SITE branches. The CSS-variable theme tokens kept it manageable, but the
          files were diverging anyway — Architecture tab content, brand glyph, favicon, page
          title.
        </p>
        <div className="grid md:grid-cols-2 gap-2.5">
          <DocCard title="Why not extract on day one">
            <p>
              The shared codebase was load-bearing during slices 1-4 — every iteration on the
              control plane was instantly visible in both shells. Extracting too early would
              have meant two repos to update for every Firestore-schema tweak.
            </p>
          </DocCard>
          <DocCard title="Why extract eventually">
            <p>
              Once the schema settled, the shared code shrank to a small lib/ (auth, firebase,
              fleet hooks, runs hooks). The cost of duplicating that across two repos was less
              than the cost of carrying the SITE conditional in every component file.
            </p>
          </DocCard>
        </div>
      </Section>

      {/* ─── Visual identity ────────────────────────────────────────── */}
      <Section id="visual" title="Visual identity decisions" eyebrow="Design" icon={Sparkles}>
        <p>
          Five concrete decisions made Fermion visually distinct from Oracle without restructuring
          the underlying React shell.
        </p>
        <div className="grid md:grid-cols-2 gap-2.5">
          <DocCard title="Pure-black canvas, flat surfaces">
          The cyber-grid + bg-orb chrome from Oracle reads as "consumer dashboard". Flat cards a
          shade lighter than a black canvas read as "ops console". Depth comes from tone alone: no
          borders, gradients or glow. The Fleet's trading cards are the one exception.
        </DocCard>
          <DocCard title="Monochrome palette + one accent">
            CSS-variable tokens swap the palette: <code className="font-mono text-[0.92em] text-oracle-text">--oracle-bg</code>{' '}
            → black, <code className="font-mono text-[0.92em] text-oracle-text">--oracle-accent</code> → indigo. Existing
            <code className="font-mono text-[0.92em] text-oracle-text"> text-oracle-cyan</code> /
            <code className="font-mono text-[0.92em] text-oracle-text"> text-oracle-pink</code> classes collapse to a
            neutral zinc, so no per-class refactor was needed.
          </DocCard>
          <DocCard title="Fermion mark glyph">
            Two diagonal trail strokes echoing the LightTrails canvas. Replaces the Oracle
            Zap+gradient chip in the header, sidebar, and favicon — visual continuity from
            the canvas to the brand mark.
          </DocCard>
          <DocCard title="Umbrella registry, empty by default">
            The <code className="font-mono text-[0.92em] text-oracle-text">lib/umbrellas.ts</code> module ships with
            an empty registry. Adding Oracle (or any future parent product) is a single entry;
            the shell automatically surfaces a breadcrumb when the visitor has access. Built
            for scale, not used today.
          </DocCard>
        </div>
      </Section>

      {/* ─── What we'd do differently ───────────────────────────────── */}
      <Section id="hindsight" title="What we'd do differently" eyebrow="Postmortem" icon={AlertCircle}>
        <p>
          In honest retrospect, a few things that would have saved time if we'd known up front:
        </p>
        <ul className="list-disc pl-6 space-y-2 text-[14px]">
          <li>
            <strong className="text-oracle-text">Lift the visual layer earlier.</strong> The
            shared-codebase + SITE conditional approach was clever but tied up too much of
            every component file in two-shell concerns. A theme-tokens module from day one
            would have been simpler.
          </li>
          <li>
            <strong className="text-oracle-text">Skip the favicon</strong> until the brand mark
            was settled. The Fermion favicon got rewritten three times across the redesign;
            two of those were wasted work.
          </li>
          <li>
            <strong className="text-oracle-text">Put a scheduler in the middle from the start.</strong>{' '}
            pod_agent made each machine claim its own work, so every feature that needed a view
            of the whole fleet (placement, sweeps, retries) had to be bolted on per pod. Duet's
            coordinator already had that view, and adopting it removed most of the per-pod code.
          </li>
        </ul>
      </Section>

      {/* ─── Where to go next ───────────────────────────────────────── */}
      <Section id="roadmap" title="What's parked" eyebrow="Future direction" icon={Rocket}>
        <p>
          See <code className="font-mono text-[0.92em] text-oracle-text">docs/ROADMAP.md</code> for the full list. The
          three items most likely to move soon:
        </p>
        <div className="grid md:grid-cols-3 gap-2.5">
          <DocCard title="Per-product entitlements">
            Wire the umbrella registry's <code className="font-mono text-[0.92em] text-oracle-text">hasAccess</code>{' '}
            callback to a real product-list check (custom claims or a shared identity bridge),
            so signed-in Oracle customers see the Oracle breadcrumb on Fermion.
          </DocCard>
          <DocCard title="Multi-tenant">
            Today Fermion is single-tenant (one Firestore, one fleet). Per-customer-org isolation
            is the next architectural lift if a paying customer requires it.
          </DocCard>
          <DocCard title="Checkpoint promotion API">
            Today Fermion → Oracle weight hand-off is a manual <code className="font-mono text-[0.92em] text-oracle-text">scp</code>{' '}
            + service restart. A "promote this checkpoint" button + shared GCS bucket would
            close the loop.
          </DocCard>
        </div>
      </Section>
  </DocPage>
);
