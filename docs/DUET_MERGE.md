# Bringing Duet into Nexus

Duet (`~/Github/Applications/Duet`) is a small, working orchestrator for the
two-node home cluster: **forge** (RTX 4090, the box Nexus calls `b1`) and
**mini** (Mac mini M6). It was proven on real hardware between 2026-10-20
and 10-24 (`~/RESEARCH_PLAN.md` §9). This document is how its features move
into Nexus, and how Nexus is set up the same way.

Decisions (2026-10-24):

| Question | Decision |
| --- | --- |
| Backend shape | **Hybrid.** Duet's agent (one per node) and coordinator become Nexus's backend; the coordinator bridges to Firestore so the hosted dashboard, multi-user access and "no inbound ports" keep working. |
| Duet.app | **Retired into Nexus.** Its screens are rebuilt in Nexus's velvet UI. It keeps working against the coordinator's HTTP API until then. |
| Scope | All of it: scheduling core, node agents and health, inference serving. |
| Node colours | Kept from Duet: forge **copper** `#E9A15B` (ink `#F2BB84`), mini **lavender** `#A99AF5` (ink `#C3B8FA`), anything else neutral. |

## Shape

```
 Nexus web / Mac app ──Firestore / RTDB / Storage──▶ nexus-coordinator (on mini, always on)
                                                       │  = Duet's duet-server + a Firestore bridge
                                                       │  placement · queue · scheduler · inference
                                                       │  HTTP + bearer token, LAN only
                                          ┌────────────┴────────────┐
                                     nexus-agent :7421          nexus-agent :7421
                                     forge (CUDA)               mini (Apple GPU)
```

- **Agents** are Duet's `duet-agent` unchanged: identity, root-free telemetry
  (nvidia-smi / ioreg / psutil, Apple GPU wired limit), health checks, the
  project-snapshot + `uv` runner, logs, outputs, time limits, GGUF model
  library and llama.cpp tools. They replace `pod_agent.py` and
  `device_agent.py`.
- **Coordinator** is Duet's `duet-server` plus `bridge.py`, which:
  - publishes every node to `/pods/{node_id}` (Nexus's schema, plus `accent`,
    `role`, `hardware`, CPU/RAM, schedulable GPU memory and health checks);
  - publishes every job to `/runs/{job_id}` (Nexus's run schema, plus
    `queued`, placement reason, progress and the `DUET_METRIC` series);
  - takes new work from `/run_requests` documents shaped
    `{ kind: "job", job: JobSpec, requested_by_uid, status: "pending" }`
    and marks them `claimed` with the job ids, or `rejected` with the
    placement reason;
  - turns `cancel_requested` on a run into a scheduler stop;
  - reassembles project snapshots the app uploads as Firestore chunks
    (`/projects/{sha256}`, `/project_chunks/{sha256}-{i}`);
  - mirrors a job's log tail to `/run_logs/{job_id}` while the app watches it;
  - packs a job's outputs into `/output_chunks` on an `/output_requests` doc;
  - publishes the model library, plans and serving state to `/inference/state`
    and runs owner-only `/inference_requests` (serve, stop, download).
- The coordinator talks to Firebase with the Admin SDK (service account on
  the mini only). Agents never touch Firebase.

## Phases

1. **Foundation.** Vendor Duet's backend into `cluster/` as the
   `nexus_cluster` package, port its tests, add the bridge with tests, and
   give nodes their copper/lavender accents in the UI.
   Deploy: swap `duet-server` on the mini for the coordinator; the agents
   stay as they are.
2. **Scheduling UI.** A New job sheet with a live placement preview (a TS
   port of `placement.py` over the published pods and running jobs),
   project-folder upload, sweeps, the log tail, outputs, stop, time limits.
   Node health and CPU/RAM on the Fleet cards.
   *Built 2026-10-24:* the sheet, the placement port (with a parity test),
   snapshots, sweeps, time limits, the Card table Fleet and the Silicon
   panels. Snapshots go through Firestore chunks, not Storage: the project
   has no Storage bucket and creating one needs the Blaze plan. Then the
   log tail (`/run_logs`, published only while watched), outputs
   (`/output_requests` → chunks), pinning a job to a node, and bulk run
   deletion. **Phase 2 is done.**
3. **Inference.** Model library, downloads, single/split plans, serve and
   stop, and the endpoint. *Built 2026-10-24* as the Inference tab over
   `/inference/state` and `/inference_requests`; each serve gets its own
   endpoint key.
4. **Retire.** Remove `pod_agent.py`, `device_agent.py` and their units,
   archive the Duet app, and update `CONTROL_PLANE.md`.
   *Done 2026-10-24:* the pod_agent / device_agent scripts, their modals and
   the Console's Datasets and Terminal panels are gone; the Sweeps tab is
   rebuilt over coordinator sweeps (trials grouped by `sweep_id`); forge runs
   the Nexus agent as a logon task (Duet's agent is retired, and `llama serve`
   stands in for the `llama-server.exe` missing from its llama.cpp install); the
   Duet app is in `~/Applications/Archived`; the rules drop the pod_agent
   claims, `/devices`, `/device_commands`, `/datasets` and `/sweeps`, and the
   Realtime Database and Storage are locked. The old docs are in
   `docs/archive/`. **The merge is done.**

## Compatibility

- `DUET_PROGRESS` / `DUET_METRIC` stay the progress protocol, so existing
  Duet projects run unchanged.
- Legacy `/run_requests` (the old `spec.name/phase/extra_args` shape aimed
  at a `pod_agent`) were ignored by the coordinator, so an old pod_agent
  could run side by side until phase 4. Since phase 4 the rules accept only
  `kind: 'job'` requests.
