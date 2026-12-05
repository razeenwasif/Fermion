# Control plane

How Fermion runs work on the home cluster, and what every Firestore collection
holds. The pod_agent / device_agent design this replaced (2026-05 to 2026-10)
is in [`archive/CONTROL_PLANE.md`](archive/CONTROL_PLANE.md); the merge that
replaced it is in [`DUET_MERGE.md`](DUET_MERGE.md).

## The pieces

```
 Fermion (web + Mac app)          Firestore                      atlas (always on)
 ───────────────────────          ─────────                      ────────────────────────────
 Fleet · New job      ── writes ─▶ /run_requests ─────┐           nexus-coordinator
 Mission · Sweeps                  /output_requests ──┼─ drains ─▶  FirestoreBridge  (Admin SDK)
 Inference            ◀─ reads ─── /pods /runs        │              │ scheduler + jobs.db
                                   /run_logs ◀────────┴─ mirrors ─   │ placement
                                   /inference/state                  ▼
                                                                  nexus-agent on every node
                                                                  (forge · atlas · quartz …)
```

- **Coordinator** (`cluster/nexus_cluster/server/`) runs on atlas. It keeps the
  queue in `~/.duet/jobs.db`, places each job on a node (`placement.py`), and
  talks to the agents over the LAN with the shared token in `~/.duet/token`.
- **Agents** (`cluster/nexus_cluster/agent/`, port 7421) run on each node. They
  report hardware and health, run commands in `~/.duet/work/<job>/`, and run
  llama.cpp for inference. macOS nodes run as a LaunchAgent, Windows nodes as
  the "Fermion agent" scheduled task; both start at login.
- **`nexus`** (`cluster/nexus_cluster/cli.py`) submits jobs from a terminal or an
  agent over the coordinator's HTTP API on port 7420, with the same token. See
  [`cluster/README.md`](../cluster/README.md).
- **Bridge** (`server/bridge.py`) is the only thing that writes cluster state to
  Firestore. The apps never talk to the coordinator directly: they write
  requests, the bridge acts on them and writes the results back.
- **Owner only.** Anything that runs code on the machines (jobs, outputs,
  inference) is allowed by the Firestore rules only for admins (an email allowlist), and the
  bridge checks again: the requester's email must be in `owners` in
  `cluster.toml`.

Deploying and adding a machine: [`cluster/README.md`](../cluster/README.md).

## Tracking (fermion_track)

Every job can `import fermion_track` (or `import fermion_track as wandb`, with
`nexus_track` kept as a compatibility alias): the
agent puts `cluster/client` on its `PYTHONPATH` and points
`$FERMION_TRACK_FILE` (and `$NEXUS_TRACK_FILE`) at the run folder. `init`, `log` (with wandb's step
rules), `config`, `summary`, `define_metric`, `save`, `alert` and `finish`
write JSON lines there; the agent adds `DUET_METRIC` points and a system
sample every 10 s in `track-agent.jsonl` and serves both from an offset. The
coordinator pulls them every 3 s into `~/.duet/track.db` and serves a job's
view at `GET /v1/jobs/{id}/track`; the bridge publishes `/runs` fields and
`/run_metrics`.

The bridge reads requests, cancels and watches through Firestore listeners,
not polling: a query costs at least one read even when it finds nothing, and
polling six of them every 2–3 s would spend ~200k of the free tier's 50k
reads a day.

## Collections

Written by the bridge with the Admin SDK unless noted; the rules are in
`firebase/firestore.rules`.

### `/pods/{node_id}`: one per node, every 30 s while an app is open, every 2 minutes otherwise

`display_name, accelerator {kind, device_count, sku, memory_gb}, status
('online' | 'offline'), last_heartbeat, accent, managed_by: 'nexus-coordinator',
running_job_ids, utilisation_history`, `host {hostname, role, tailscale_ip}`, and
`machine` (the computer's own name, from `cluster.toml`), `cluster {role, os, hostname, cpu_threads, ram_gb, cpu_first, portable, gpu_memory_gb, health[], system {...}}`.
The app marks a pod offline after 120 s without a heartbeat (150 s in its first 30 s,
before its `/watches/fleet` has sped the heartbeat up). Accents and names come from
`cluster/nexus_cluster/accents.py` (mirrored in `src/lib/nodeAccent.ts`).

### `/runs/{job_id}`: one per job

`spec {name}, pod_id ('queue' while waiting), status ('held' | 'queued' | 'starting' |
'running' | 'completed' | 'failed' | 'cancelled'), queued_at, started_at,
finished_at, exit_code, reason, progress, progress_label, metric {name,
values}, accelerator, gpu_memory_gb, memory_gb, requested_by, project_files, pin_node,
cpus, time_limit_hours, project_name,
kind ('job' | 'serve'), sweep_id, trial, created_by_uid, command` (any endpoint
key redacted).
The app reads only documents with `managed_by: 'nexus-coordinator'`, here and in `/pods`.
Written at most every 5 s per running job while the app watches it, every
60 s otherwise. Jobs report progress and a metric
by printing lines like `DUET_PROGRESS 0.4` (or `42%`, `7/12`) and `DUET_METRIC eval_loss=1.23`.
A job that logs with fermion_track also gets `config`, `summary` (each metric's
last value, or its best with `define_metric(summary="min")`, plus anything set
by hand) and `tracked {project, name, group, tags, notes, metric_names,
artifacts, alerts}`, at most 200 config and summary keys each.

A `held` job is a ticket: an admin answers it by setting `accept_requested` or
`decline_requested`, and the bridge queues or ends it. The app may flip `cancel_requested` (the job's creator) or delete the doc; the
coordinator keeps its own record in jobs.db.

### `/run_requests/{id}`: New job → coordinator (app writes)

`{kind: 'job', job: JobSpec, target_pod_id, requested_by_uid, requested_at,
status: 'pending'}`. The bridge validates `job` (pydantic `JobSpec` in
`models.py`), then sets `status: 'claimed', job_ids` or `'rejected', reason`.

A `JobSpec` with `sweep.parameters` is a **sweep**: one trial per combination,
run one at a time (`max_concurrent`), each adding `--<name> <value>` to the
command. The trials share `sweep_id`, and each records its values in
`trial`; the Sweeps tab groups them back together. `node` pins a job to one
node.

### `/projects/{sha256}` + `/project_chunks/{sha256}-{i}`: project snapshots (app writes)

The project folder as a deterministic `.tar.gz` (mtime 0, sorted, max 30 MB),
split into ~900 KB chunks because the project has no Storage bucket. The
bridge reassembles it, checks the sha256, unpacks it for the job, deletes the
chunks and sets `stored: true`.

### `/watches/{job_id}`: what the app has open (app writes)

`{logs_until, metrics_until}`, each now + 90 s, renewed every 45 s while a
log or a run's charts are on screen, and never more than 5 minutes ahead.
Only the owner may set `logs_until`. The bridge never writes here, so its
listener only wakes on these renewals.

`/watches/fleet {fleet_until}`: some app is open (any tab), so the bridge
heartbeats every node every 30 s instead of every 2 minutes.

### `/run_logs/{job_id}`: live log, on demand

While `logs_until` is in the future, the bridge mirrors the last 200 KB of
the job's log as `text, done, truncated, updated_at` every 2 s.

### `/run_metrics/{job_id}`: tracked metrics (fermion_track)

`{series: {name: {step, value, min?, max?}}, summary, done, points,
updated_at}`, downsampled to 20,000 points per run (at most 1,000 per
metric: equal-count buckets keep their mean, min and max). Published every
5 s while `metrics_until` is in the future, every 5 min otherwise, and once
when the job's records are all in. Every point stays on atlas in
`~/.duet/track.db`. System series (`system/gpu`, `system/cpu`, …) are in
seconds since the job started.

### `/output_requests/{id}` + `/output_chunks/{id}-{i}`: job outputs

The app asks for a job's outputs (whatever it wrote to `$DUET_OUTPUT_DIR`).
The bridge packs them (max 30 MB), writes the chunks and sets `status:
'ready', chunks, size, files`; the app downloads and deletes them. Anything
left is removed after an hour.

### `/artifacts/{name}` + `/artifact_files/{name}~v{n}`: artifacts (fermion_track)

A job logs an artifact with `wandb.log_artifact(Artifact(name, type))` (or
`wandb.save(path)`): the client copies the files into the run's
`artifacts/` folder on its node and hashes them, and the coordinator gives
the name its next version by content (`v0`, `v1`, …; identical files keep
their version) in `track.db`. `latest` follows the newest version; other
aliases (`best`) move to whichever version claims them. `/artifacts/{name}`
holds `{type, aliases, latest, versions: [{version, digest, job_id,
run_name, node, size, file_count, description, metadata, aliases,
created_at}], used_by}` (from `use_artifact`); each version's file list
(path, size, sha256) is in `/artifact_files`. Files stay on the node.

Downloading one is an `/output_requests` doc with `artifact: {name,
version}`: up to 30 MB packed it comes back in chunks; at any size the doc
also gets a `lan_url`, the coordinator's `GET /v1/download/{token}` (no
cluster token, valid 15 minutes), which the Mac app opens on your network.

Model registry versions (`/model_versions`) reference an artifact version
(`artifact: {name, version, digest, type, node}`) and snapshot the run's
summary.

### Images (fermion_track.Image)

`wandb.log({"samples": [wandb.Image(pixels, caption=…)]})` writes PNGs into
the run's `media/` folder; their index (`{key: [{step, index, caption,
width, height}]}`) rides in `/run_metrics.media`, and each image comes on
request: `/output_requests` with `media: {job_id, key, step, index}`.

A chart zoomed in asks for a metric's real points between two steps: an
`/output_requests` doc with `points: {job_id, metric, lo, hi}`, answered in the
doc itself with `step, value[, min, max], total, exact`. Up to 2,000 points come
as they are (`exact: true`); more are thinned again, finer than `/run_metrics`.

### `/inference/state` + `/inference_requests/{id}`: serving models

`state` (every 3 s): `models` (GGUF files on each node), `plans` (model →
context → single-node or split plans with memory, speed and missing tools),
`serving {status, model, plan_id, endpoint, endpoint_tailscale, api_key, context, job_ids}`,
`downloads`, `tools`. Requests are `{kind: 'serve', model, plan, context}`,
`{kind: 'stop'}` or `{kind: 'download', node, url}` (`url`: an https `.gguf`, or `ollama:<name>[:tag]` for
Ollama's library, `cluster/nexus_cluster/agent/ollama.py`); the bridge answers with
`status: 'done' | 'rejected', reason`.

`state.gateway`: the one endpoint, `{path: '/llm/v1', endpoint, endpoint_tailscale,
key, cluster_model, openrouter {connected, error, has_key, daily_limit}, remote
[{id, name, context, today, free}]}` (`cluster/nexus_cluster/server/gateway.py`).
`http://<atlas>:7420/llm/v1` takes `/models`, `/chat/completions` and `/completions`
with that key and routes by `model`: the model served on the cluster goes to its
llama-server, an OpenRouter model you added goes to openrouter.ai with your key,
which stays in the coordinator's `~/.nexus/openrouter-key` and is never published.
Requests `{kind: 'remote_add' | 'remote_remove', model}` change the OpenRouter list.

`state.images`: Diffuse's image server (`cluster/nexus_cluster/server/images.py`),
`{serving: {status, node, detail, job_ids} | null, nodes, port: 7430, models: {node:
{checkpoints, loras, vaes, upscalers}}}`. `{kind: 'delete', node, file, into?}` deletes a model on a node (a GGUF with all its
shards, or an image model from its folder); the coordinator refuses one being served,
and the agent one a running job has open. Requests `{kind: 'images_serve', node}`
and `{kind: 'images_stop'}` start and stop it; `{kind: 'download', node, url, into}`
puts an image model in one of its folders. Its API is `/img/v1` on the coordinator,
with the gateway's key (`cluster/nexus_cluster/diffuse/server.py`).

A serve is ordinary scheduling: a `llama-server` job (plus an `rpc-server` job
on the second node for a split), with a new random API key each time. The key
is shown in the Inference tab and redacted from `/runs` and the logs.

### `/notifications/{id}`: what's worth telling the owner (bridge writes)

`{kind: 'job' | 'sweep' | 'serve' | 'alert' | 'node', level: 'info' | 'success' |
'warn' | 'error', title, body, job_id?, sweep_id?, node?, read, created_at}`, from
`cluster/nexus_cluster/server/notify.py`: a job failed (always) or finished (when
its JobSpec has `notify`), every trial of a sweep ended, a serve failed, a
fermion_track `alert()`, a node offline for 10 minutes and back (not laptops, which
report `portable`). Each event is sent once, keyed in `bridge.db`; the first run
marks existing history as sent. The owner reads them (the bell), sets `read`, and
deletes; the bridge drops them after 30 days.

### `/node_requests/{id}`: Start agent (app writes)

`{kind: 'start', node, requested_by_uid, requested_at, status: 'pending'}` from
**Start agent** on an offline Fleet card, owner only. The coordinator starts that
node's agent (`cluster/nexus_cluster/server/revive.py`) and answers `status:
'starting'`, then `'done' | 'failed'` with a `message`; the app deletes the request
once answered. It goes over SSH, `ssh nexus-<id>`, with a key that `deploy.sh
revive-keys` installs on each node behind a forced command, so the key can only run
that node's `scripts/start-agent.{sh,ps1}`; the coordinator's own node runs the
script directly. The coordinator also does this by itself for a node offline 3
minutes (then every 10 minutes, at most 3 times), and notifies you when it worked.

### `/push_tokens/{token}`: browsers that want push (app writes)

`{uid, created_at, user_agent}`, one per browser that turned push on, written by
that browser for its own uid. The bridge sends each notification to the owners'
tokens through Firebase Cloud Messaging (web push; `public/nexus-push-sw.js` shows
it and opens the link, `/?tab=mission&run=<id>`), and deletes the tokens FCM says
are gone. The Mac app shows notifications natively instead.

### `/status/bridge`: the coordinator's own health (bridge writes)

`{day, writes_today, write_quota: 20000, fleet_watched, started_at, updated_at}`,
every 10 minutes. `day` is Pacific time, when Spark's quotas reset. Fleet's bar
shows the write count.

### Not cluster state

- `/users/{uid}`: profile and tier. Admins are an email allowlist in the rules (`isAdmin()`).
- `/models`, `/model_versions`: the model registry (`src/lib/models.ts`).
  Versions point at a run's checkpoint path; weights stay on the node.
- `/feedback`: the Feedback tab.

The Realtime Database and Storage are unused and locked.
