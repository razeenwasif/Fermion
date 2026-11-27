# Nexus

**A console for a home ML cluster.** Every machine in the house runs a
small agent; one of them runs the coordinator, which queues jobs and
places each on the node that fits it. Nexus shows the fleet live, submits
jobs and sweeps, streams their logs and metrics, hands back their outputs,
and serves GGUF models with llama.cpp.

Live at <https://nexus-cluster.web.app>.

## What it does

- **Fleet**: a card per node (forge, atlas, quartz, …) with its GPU
  memory, health and current job. New job shows where a job would land
  before you send it.
- **New job**: a command, an optional project folder (uploaded as a
  snapshot), the hardware it needs, a time limit, and an optional node
  pin. The coordinator queues it until a node fits.
- **Mission**: every job on a timeline or in a workbench, with the live
  log, progress and metric, Cancel, Outputs (download what the job
  wrote) and Delete.
- **Sweeps**: a New job with parameters runs one trial per combination.
  The Sweeps tab shows the trials side by side and picks the best one by
  the job's metric. Compare overlays them.
- **Inference**: models on each node, plans to serve them (one node, or
  split across two), and a key-protected OpenAI-compatible endpoint.
- **Silicon**: per-node instrument panels. **Console**: the event stream.
  **Models**: a registry of checkpoints. **Feedback**: bugs and requests.

## Stack

- **Frontend:** React 19 + Vite + Tailwind 4 + Firebase Web SDK (Auth,
  Firestore); also a desktop app (Electron).
- **Cloud:** Firebase project `nexus-cluster` (Hosting · Firestore ·
  Auth). The free tier is enough: snapshots and outputs travel in
  Firestore chunks, with no Storage bucket.
- **Cluster:** [`cluster/`](cluster/), Python (from Duet): the
  coordinator with its Firestore bridge, and the node agent. See
  [`docs/CONTROL_PLANE.md`](docs/CONTROL_PLANE.md).

## Local mode (no Firebase)

Nexus can run completely standalone on your LAN with zero Firebase configuration (Phase 1 of [`docs/OPEN_CORE.md`](docs/OPEN_CORE.md)):

```bash
bun install && bun run build
nexus-coordinator --config ~/.duet/cluster.toml --ui dist/
```

Open `http://localhost:7420` to use the full dashboard directly against the coordinator over HTTP + SSE. For Vite hot-reload against a local coordinator:

```bash
VITE_NEXUS_MODE=direct VITE_COORDINATOR_PROXY=http://localhost:7420 bun run dev
```

## Local development (Firebase)

```bash
bun install
bun run dev          # http://localhost:9000
```

The dev server uses the same Firebase project as production
(`nexus-cluster`), so a signed-in user sees real fleet state.

## Deploy

Push to `main` → CI builds + deploys the Hosting bundle. Firestore /
Storage / RTDB rules and indexes deploy via a separate workflow
(`.github/workflows/deploy-firestore.yml`) that fires only when the
matching files under `firebase/` change.

## Desktop app (Windows + macOS)

Nexus also ships as an installable desktop app — the same dashboard in
its own window, pinnable to the Windows taskbar or the macOS Dock.

```bash
bun run desktop:win   # → release/Nexus-Setup-<version>.exe
bun run desktop:mac   # → release/Nexus-<version>-arm64.dmg
```

The Windows build cross-builds from WSL (needs `wine`) or runs natively
on Windows, and CI builds it on a `windows-latest` runner when a `v*` tag
is pushed. The macOS build runs on a Mac. Install +
pinning + architecture notes in [`docs/DESKTOP.md`](docs/DESKTOP.md).

## Adding a machine

```bash
cd cluster
scripts/deploy.sh install <host>                     # copy the backend, create its venv
scripts/deploy.sh agent <host> <id> worker <accent>  # start the agent (and at every login)
scripts/deploy.sh here <id> <accent>                 # or: make this Mac a node
```

Then add it to `cluster.toml` on atlas and restart the coordinator.
Names and accents for new machines are in `cluster/nexus_cluster/accents.py`.
The full walkthrough is in [`cluster/README.md`](cluster/README.md).

## Documentation

- [`docs/CONTROL_PLANE.md`](docs/CONTROL_PLANE.md) — how jobs reach the
  machines, and every Firestore collection
- [`cluster/README.md`](cluster/README.md) — deploying the coordinator and
  agents, adding a machine
- [`docs/DUET_MERGE.md`](docs/DUET_MERGE.md) — how Duet became Nexus's
  cluster backend
- [`docs/DESKTOP.md`](docs/DESKTOP.md) — Windows + macOS desktop builds:
  install, taskbar pinning, loopback-origin architecture, code signing
- [`docs/ROADMAP.md`](docs/ROADMAP.md) — what shipped, what's active
- [`docs/BACKLOG.md`](docs/BACKLOG.md) — every deferred follow-up with
  rationale + recipe
- [`CHANGELOG.md`](CHANGELOG.md) — date-grouped shipping log
- [`docs/archive/`](docs/archive/) — the pod_agent era (2026-05 to 2026-10)

## Lineage

Nexus began as a sibling shell to the
[Oracle](https://oracle-neuro-sym.web.app) identification platform
(shared React codebase, two Firebase Hosting targets). After the
visual decoupling settled, it was extracted into this standalone
repo. The Oracle umbrella may reappear later as a registered entry in
`src/lib/umbrellas.ts` once per-product entitlements exist; today the
registry is empty and the shell stands alone.
