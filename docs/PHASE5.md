# Phase 5: experiment tracking, and the cluster's rough edges

Phase 4 finished the Duet merge (`DUET_MERGE.md`). Phase 5 (scoped
2026-10-24) makes Fermion a free stand-in for Weights & Biases on the home
cluster, and fixes what the merge left behind:

| Part | What | Why |
| --- | --- | --- |
| **5a** | Tracking core: a Python client, many metrics per run with steps, config, summary, tags, system metrics | W&B isn't free; DUET_METRIC carries one series with no steps |
| **5b** | Tracking UI: run workspace, runs table, Compare and Analytics on any metric, sweep analysis | Analytics, Compare and Models still read pod_agent's `metrics.loss/val_acc` |
| **5c** | Artifacts and models: versioned outputs, Register model from an artifact, images | Register model expects a pod_agent checkpoint path the coordinator never sends |
| **5d** | Reliability and alerts: notifications, a quiet-coordinator warning, forge at boot, `deploy.sh all`, a Firestore write budget | `JobSpec.notify` does nothing; atlas is a single point of failure nobody watches |
| **5e** | Inference speed: why the 4090 does 91 tok/s against a 171 estimate | The plans recommend nodes on estimates that are off by 2× |
| **5f** | Cleanup: pod_agent-only fields and code paths, the 44 eslint errors | Built 26 Oct; ships with the next deploy |

Each part leaves the site working, like the merge's phases.

**Status (2026-10-24):** 5a and 5b are built (not yet deployed). The bridge also
moved from polling to Firestore listeners, which 5a needed: polling was on
course for ~200k reads a day against the free tier's 50k. Still open in 5b: full
resolution on request (`/track_requests`). 5a–b shipped 2026-10-24.

**5d built (2026-10-25), not yet deployed:** notifications (coordinator,
bell, Mac app native, browser push through FCM, "Notify me" on New job,
links into a run), the quiet-coordinator banner, the write budget (heartbeats
slow to 2 minutes with no app open; today's writes on the Fleet bar),
`deploy.sh all`, forge's task check, and Tailscale addresses. Laptops don't
send offline notifications. Push uses Firebase's default web push key, so no
key is needed; `VITE_FIREBASE_VAPID_KEY` overrides it.

**5d shipped (2026-10-25).** Added after: **Start agent** on an offline Fleet
card, and the coordinator starting a stopped agent by itself after 3 minutes
(`server/revive.py`, `deploy.sh revive-keys`), so an outage like forge's on
25 Oct mends itself.

**5c built (2026-10-25):** artifacts (versioned by content, aliases, lineage), the
registry on artifact versions, downloads (Firestore up to 30 MB; any size through
a LAN link from the Mac app), images. Next: 5d.

## The constraint: Firestore's free tier

Spark allows **20k writes, 50k reads and 20k deletes a day**, and 1 GiB
stored. Today the bridge may write a running job's `/runs` doc every 5 s:
one day-long job alone is ~17k writes. Tracking must not make that worse,
so:

- **Full resolution stays on atlas.** The coordinator pulls each job's
  tracking records from its agent and keeps every point in
  `~/.duet/track.db` (SQLite). Nothing is lost when Firestore is throttled.
- **Zooming a chart asks for the real points** of that range (2026-11-04):
  every point up to 2,000, a finer thinning above that. A series that was
  never thinned, or a range inside an exact answer, sends no request.
- **Firestore gets a downsampled copy**, at most ~1,000 points per metric
  (bucketed, keeping each bucket's min, max and last so spikes survive),
  in `/run_metrics/{job}`.
- **Write on watch, like the log tail.** While someone has the run open
  (`watch_until`), metrics publish every ~5 s; otherwise every 5 min, and
  once at the end. `/runs` progress gets the same treatment (5 s watched,
  60 s otherwise).
- **A daily budget.** The bridge counts its writes and slows everything
  but requests and finishes when it nears ~15k a day (5d shows it in the
  app).

## 5a · Tracking core

**Client** (`cluster/client/fermion_track/`, stdlib only, put on every job's
`PYTHONPATH` by the agent, also `pip install`-able; `nexus_track` is kept as a compatibility alias):

```python
import fermion_track as fermion          # or: import fermion_track as wandb
run = fermion.init(project="lora", config={"lr": 3e-4, "lora_r": 8}, tags=["qwen3"], notes="…")
for step in range(n):
    fermion.log({"train/loss": loss, "eval/acc": acc}, step=step)
fermion.summary["best_acc"] = best       # defaults to each metric's last value
fermion.save("checkpoints/last.pt")      # an artifact (5c)
fermion.alert("Diverged", f"loss {loss}") # a notification (5d)
fermion.finish()
```

- The common wandb calls work unchanged (`init`, `log`, `config`,
  `summary`, `finish`, `define_metric` for the x-axis, `Image` in 5c), so a
  wandb script runs with one import changed.
- It appends JSON lines to `$FERMION_TRACK_FILE` (or `$NEXUS_TRACK_FILE` in the run folder). Off
  the cluster it writes `./fermion-runs/<id>/`, so scripts also run on a
  laptop; syncing those runs is a later step.
- `DUET_METRIC name=value` and `DUET_PROGRESS` keep working; a DUET_METRIC
  line becomes a point at the next step.

**Agent:** samples the job's system metrics (GPU load and memory, CPU,
RAM, every 10 s, node-level while the job runs) into the same file, and
serves new records from an offset (`GET /runs/{job}/track?offset=`).

**Coordinator:** pulls records like it polls status, stores them in
`track.db`, and keeps per job: `config`, `summary`, `tags`, `notes`, the
metric names and step ranges.

**Bridge:** `/runs/{job}` gains `config`, `summary`, `tags`, `notes`,
`metric_names`; `/run_metrics/{job}` holds the downsampled series
`{name: {step: [...], value: [...], min: [...], max: [...]}}`, split
across docs past ~800 KB.

## 5b · Tracking UI

- **Run workspace** (the Mission run drawer and Runs inspector): a grid of
  charts, one per metric (grouped by `train/`, `eval/` prefixes), system
  charts, x-axis step or time, smoothing; config and summary tables.
- **Runs table**: config and summary as columns, sort, filter
  (`lr < 1e-3`, tags), group (by sweep, tag or a config key), show or
  hide columns. It replaces the pod_agent-shaped Analytics tab.
- **Compare** overlays any metric across runs (not only `loss`), with the
  config diff; any sweep can open in it.
- **Sweeps**: a parallel-coordinates chart of config → metric, and
  parameter importance (correlation, then a small random forest).
- Full-resolution points on request (a `/track_requests` doc, answered
  from `track.db` in chunks, as outputs are) for zooming into a range.

## 5c · Artifacts and models

- `fermion.save()` and `$DUET_OUTPUT_DIR` files become **artifacts**:
  name, version, files with sizes and sha256, the run that made them.
  Files stay on the node; download goes through the outputs path.
- **Register model** from an artifact (replacing `last_checkpoint`), so a
  model version links run → artifact → files.
- `fermion.Image` / `fermion.log({"samples": [Image(...)]})`: images saved
  on the node, thumbnails fetched on demand.

## 5d · Reliability and alerts

- **Notifications** in `/notifications`: job finished or failed (when
  `notify` is set), `fermion.alert`, a node offline for 10 min. Shown in
  the app and as native notifications by the Mac app. Decided 2026-10-25:
  **browser push** (Firebase Cloud Messaging web push, free, no third
  party) for when no app is open. If atlas itself is down nothing can
  push (no Cloud Functions on Spark): the app warns instead.
- **Coordinator quiet:** the app warns when the bridge's heartbeat is
  over 2 min old (atlas down, asleep or off the network).
- **forge at boot:** decided 2026-10-25: **stays at logon** (no stored
  Windows password).
- **Tailscale** (added 2026-10-25): agents report their Tailscale address,
  and the inference endpoint and artifact download links get a Tailscale
  form beside the LAN one, so they work away from home.
- **`deploy.sh all`:** install and restart every node from `cluster.toml`.
- **Write budget:** today's Firestore writes, shown on the Fleet bar.

## 5e · Inference speed, and models beyond the cluster

- **Speed:** measure Qwen3-8B on forge with `llama serve` against
  `llama-server` (another build), flash attention on and off, all layers
  on the GPU and batch sizes, then fix the launch flags. The LE refits the
  speed model on the measurements (`VERDICT.md`), including models that
  run partly from system RAM.
  **Measured 2026-10-26** (llama-bench b11846 on forge, `-ngl 99`, pp512 / tg128, tok/s, flash attention off → on):

  | Model | Read per token | Prompt | Decode | Old estimate |
  | --- | --- | --- | --- | --- |
  | Qwen3-8B Q4_K_M | 4.35 GB | 9,976 → 11,087 | 141.9 → 148.5 | 171 |
  | gpt-oss 20B MXFP4 | 2.40 GB | 10,278 → 12,204 | 207.0 → 219.8 | 71 |
  | Gemma 4 26B-A4B Q4_0 | 2.22 GB | 9,597 → 11,027 | 184.5 → 188.9 | 60 |
  | Nemotron 3 Nano IQ4_XS | 2.02 GB | 8,979 → 9,173 | 231.1 → 233.1 | 47 |
  | Qwen 3.6 27B Q4_K_M | 14.99 GB | 3,173 → 3,244 | 45.8 → 45.9 | 51 |
  | DeepSeek-R1 32B IQ4_XS | 16.09 GB | 2,849 → 3,043 | 45.2 → 46.5 | 49 |

  Served through Fermion: Qwen3-8B at 142–144 and Nemotron 3 Nano (32k) at
  223–226, so the server itself costs only a few percent now; the old
  91 tok/s predates dropping `-ngl 999` and the extra slots. The estimate
  was the problem: it divided bandwidth by the whole file, which for a
  mixture of experts is 4–5× too much. It now uses the weights read per
  token (agents read expert sizes from the GGUF tensor table) at 795 GB/s
  plus 1.26 ms a token, fitted to the two dense models; serves on CUDA
  pass `-fa on`. The LE refits per architecture (MoE runs 13–31% under
  that line).
- **OpenRouter** (added 2026-10-26): models too big for the cluster, such
  as Nemotron 3 Ultra (550B, free as `nvidia/nemotron-3-ultra-550b-a55b:free`),
  served through OpenRouter. One OpenAI-compatible endpoint on the
  coordinator, `http://atlas:7420/llm/v1`, with one key that doesn't
  change, routes each model name to the model served on the cluster or to
  OpenRouter, so tools like OpenCode are set up once. Your OpenRouter key
  stays on atlas (`~/.nexus/openrouter-key`), never in Firestore. The
  Inference tab lists the OpenRouter models you add, with today's use
  against the free tier's daily limit. Shipped 2026-10-26.
- **Ollama downloads** (added 2026-10-26): Download a model takes a name from
  ollama.com/library (`qwen3:8b`) as well as a Hugging Face URL. Ollama's
  registry stores the weights as a GGUF layer, which the agent downloads
  and checks against the registry's sha256.

## N1 · Diffuse's image server (before 5f)

Proton's node-graph image mode, Diffuse, runs its graphs on forge through
Fermion. The contract is the Diffuse Design doc
(https://claude.ai/artifact/DuvNm2Xh1dG8bMsRDD7dBa); this is the Fermion side.

- `cluster/nexus_cluster/diffuse/`: the server. `catalogue.json` is the v1
  catalogue exactly as the doc gives it; `graph.py` checks links, types,
  cycles, values and model families before a run queues, plans only what
  the output nodes need, and keys each node by type, values and inputs;
  `engine.py` runs one graph at a time, caches results (models stay on the
  GPU, least recently used out first; everything made from an evicted model
  goes with it) and keeps outputs and uploads 24 hours; `nodes.py` maps the
  16 nodes onto diffusers (SD 1.5, SDXL, SD3, FLUX pipelines; LoRAs as
  adapters set per use; SDXL's VAE upcast to fp32; latent masks blended per
  step); `server.py` is the API under `/img/v1`, checking the gateway's
  `X-Nexus-Gateway` secret.
- It runs from its own environment on forge, `~/nexus-diffuse/.venv`
  (`deploy.sh diffuse forge`: torch 2.11 + CUDA 12.8, diffusers 0.42), as a
  Fermion serve (`server/images.py`, tool `nexus-diffuse`, 14 GB reserved,
  pinned to the node), its secret passed in its environment, not its
  arguments. Image models live in `~/.duet/models/{checkpoints,loras,vae,upscalers}`;
  Download a model puts a `.safetensors` link in the folder you pick.
- The gateway forwards `/img/v1/*` with the same key as `/llm/v1` and adds
  the secret; the event stream passes through as it arrives.
  `deploy.sh diffuse-firewall forge` (you run it) lets only atlas reach
  port 7430.
- Measured 2026-10-26 on forge, the doc's SDXL graph at 1024², 30 steps,
  dpmpp_2m karras: 15.8 s from cold (11.5 s loading SDXL), 4.2 s with a new
  seed (loader and both encoders `cached`), 16.8 GB of GPU in use.
- FLUX dev doesn't fit the 4090 at bf16 (its transformer alone is ~24 GB);
  serving it needs a quantized transformer (fp8 or GGUF), which N1 leaves
  for later.
- 2026-10-26: a `flux2` family for FLUX.2 pipelines (klein 4B first: Apache
  2.0, open, 7.2 GB transformer + 7.5 GB Qwen3 text encoder), loaded from its
  diffusers folder with model offload. Its sampler returns latents already in
  the VAE's space, so VAEDecode uses them unscaled; partial denoise and masks
  are refused (klein edits through reference images, which v1 has no node
  for). Downloads take a whole Hugging Face repo (`model_index.json` and its
  component folders) into `checkpoints/`, and `deploy.sh hf-token` stores a
  token on the node for gated repos (Ideogram 4 next).
- 2026-10-26: Ideogram 4 (the nf4 build) as an `ideogram4` family, and magic
  prompt in the gateway: a plain prompt for an Ideogram 4 checkpoint becomes
  a JSON caption (Ideogram's hosted API with the coordinator's Ideogram key,
  else the cluster's served model with Ideogram's system prompt), remembered
  per prompt and aspect ratio; the run's response says which with
  `X-Nexus-Magic-Prompt`. The sampler takes Ideogram's preset schedule shapes
  (12, 20 and 48 steps).
- 2026-11-04: the image serve's budget is 20 GB (Ideogram 4 nf4 sits near 18 GB
  on forge), from the 26 Oct readings; a live peak is still to be measured.

## 5f · Cleanup

Drop what only pod_agent used: `ranks`, retry chains, `source`,
`snapshot` fields the bridge fakes, stale-run handling for pods that no
longer exist, the offline-pod shelf. Then the 44 pre-existing eslint
errors.

Built 2026-10-26:

- The bridge's `/runs` docs drop `ranks`, `metrics`, `snapshot`, `source`,
  `spec.seed` and `spec.cluster_manifest_ref`; the command is `command`.
  Existing docs keep the old fields until they're cleared once with the Admin
  SDK (the bridge writes with merge).
- The app's `Run` and `Pod` carry only coordinator fields, and `useRuns` /
  `useFleet` skip any document without `managed_by: 'nexus-coordinator'`
  (Firestore had none left: 34 runs, 3 pods). An in-flight run on an offline
  node is shown as "node offline" and can't be deleted; the coordinator closes
  it out when the node is back.
- eslint: 0 errors, 0 warnings over the whole repo; `bun run lint` runs in CI
  before the build.

## For the LE

- The downsampling rule (bucketed min/max/last against LTTB) and the
  bucket count, against chart quality and the 1 MiB document limit.
- The daily write budget: writes per running job, watched and unwatched,
  for 1–10 concurrent jobs, under the 20k/day cap.
- Parameter importance for sweeps of 4–50 trials: when correlation is
  enough and when a forest is worth it.
