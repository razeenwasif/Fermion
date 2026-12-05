# Fermion cluster backend

The home cluster's scheduler, grown out of Duet. See
[`docs/DUET_MERGE.md`](../docs/DUET_MERGE.md) for how it fits into Fermion.

| Piece | Runs on | Port | Does |
| --- | --- | --- | --- |
| `nexus-agent` (`nexus_cluster.agent`) | every node | 7421 | identity, root-free telemetry (nvidia-smi, ioreg, psutil), health checks, the project-snapshot + `uv` job runner, logs, outputs, GGUF models, llama.cpp tools |
| `nexus-coordinator` (`nexus_cluster.server`) | atlas, the Mac mini (always on) | 7420 | polls the agents, memory-aware placement, the queue, sweeps, inference planning and serving, and — with `--firebase-credentials` — the **Firestore bridge** to the Fermion apps |

Jobs report progress by printing `DUET_PROGRESS 0.42` (or `42%`, `7/12`) and `DUET_METRIC loss=0.731`, and
write outputs to `$DUET_OUTPUT_DIR`. State lives in `~/.duet` on each machine.

## Sending work from a terminal (nexus)

`nexus` submits jobs to the coordinator from the MacBook. Install it once with `.venv/bin/pip install -e .` and link
`.venv/bin/nexus` into your PATH:

```bash
nexus cpu --cpus 8 --mem 6 python sweep.py --n 500      # the cpu_first node, or wherever fits
nexus gpu --gpu-mem 12 --mem 16 python train.py         # a CUDA node; waits for one rather than use the Apple GPU
nexus cpu --dry-run python sweep.py                     # say where it would run, and stop
nexus jobs | nodes | logs <id> | stop <id> | outputs <id> [dir]
```

It sends the current folder as a snapshot: what git would track in a repo (so ignored data stays home), never `.env`
files or symlinks, up to 1 GB raw and 256 MB compressed. It then streams the log to stdout and exits with the job's
code. Ctrl-C leaves the job running; `--detach` prints its id and returns. It finds the coordinator through
`--coordinator`, `$NEXUS_COORDINATOR` or the SSH host `mini`, and the token through `$NEXUS_TOKEN`, `$DUET_TOKEN` or
`~/.duet/token`.

**Tickets:** `--ask` holds a job until you accept it, in the popup Fermion shows or with `nexus approve <id>`
(`nexus tickets` lists them, `nexus decline <id> --reason ...` turns one down, and the waiting command then exits with
an error). Unanswered tickets expire after 24 hours. `--from <name>` or `$NEXUS_REQUESTER` names who is asking.

**Request-only token:** `scripts/deploy.sh request-token` makes `~/.duet/request-token`, here and on the coordinator.
Give it to an agent with `NEXUS_TOKEN_FILE=~/.duet/request-token`, which never falls back to the full token: anything it submits is held, it can follow only jobs that were tickets, and
everything else answers 403. It protects you only if that agent can't read the full token in `~/.duet/token`.

**Keeping build folders:** `--cache node_modules` (repeatable) keeps that folder for the same checkout's next job on the
same node. After the job, passed or failed, it moves to `~/.duet/work/caches/`; the next job moves it back. It must be
something only the job makes, so a folder the snapshot holds is refused. When the code has changed since the cache was
saved, the agent re-dates the project's files to now, so `make` or `cargo` rebuild your code and never reuse old outputs;
a start right after the last build can wait about 2 s for this. Caches unused for 30 days are removed. Don't use it for `.venv`: its scripts hold
absolute paths to the old folder, and `uv`'s own cache already makes new environments quick.

**Building the Mac app remotely:** see [`docs/DESKTOP.md`](../docs/DESKTOP.md) (`scripts/build-mac.sh`, `deploy.sh app-env`).

**Where jobs land:** a node with `cpu_first = true` in cluster.toml takes CPU jobs first, and they go elsewhere when it
can't take them. `--on <node>` (**Run on** in the New job sheet) beats that. A laptop only runs what is pinned to it.
**A machine that's off:** the coordinator remembers each node's hardware in `~/.duet/nodes.json`, so a job for a
node that's off queues until it's back, even after a restart. A job then waits in your terminal: use `--detach`, or
Ctrl-C to leave it queued. **RAM:** `--mem` (**RAM** in the sheet) is reserved like GPU memory. A node keeps 4 GB for itself, and on an Apple GPU
the GPU's share counts as RAM too. Jobs that don't say are placed as if they need none, so say so for anything large.

## Tracking experiments (fermion_track)

Every cluster job can import `fermion_track` (with `nexus_track` kept as a compatibility alias), a free stand-in for wandb's core API (standard library only;
the agent puts `client/` on the job's `PYTHONPATH`):

```python
import fermion_track as wandb          # or: import fermion_track as fermion
wandb.init(project="lora", config={"lr": 3e-4, "lora_r": 8}, tags=["qwen3"])
wandb.define_metric("eval/loss", summary="min")
for step in range(steps):
    wandb.log({"train/loss": loss, "eval/loss": val}, step=step)
wandb.finish()
```

Artifacts and images work too: `art = wandb.Artifact("lora-adapter", type="model"); art.add_dir("out");
wandb.log_artifact(art, aliases=["best"])` versions the files on the coordinator (they stay on the node and
download from Fermion › Models), and `wandb.log({"samples": [wandb.Image(pixels, caption="…")]})` shows in the run.

Charts, config and summary show in Fermion (Mission's run workspace, Experiments, Compare, Sweeps). Off the
cluster the same script writes `./fermion-runs/<id>/track.jsonl`; `pip install -e client` installs it
anywhere. Every point is kept on atlas (`~/.duet/track.db`); Firestore gets a downsampled copy.

## Develop

```bash
python3 -m venv .venv && .venv/bin/pip install -e '.[dev,bridge]'
.venv/bin/python -m pytest -q
```

## Deploy (from this Mac)

```bash
scripts/deploy.sh install mini forge
scripts/deploy.sh coordinator mini ~/.duet/cluster.toml ~/.config/nexus/pod-agent.json
scripts/deploy.sh status mini forge
scripts/deploy.sh all            # every node in the coordinator's cluster.toml, then the coordinator
```

(`mini` and `forge` are SSH host names; the nodes are atlas and forge.) `cluster.example.toml` is the node
list the coordinator polls. Restart a node's agent on new code with `scripts/deploy.sh install <host>` then
`scripts/deploy.sh agent <host> <id> <role> <accent>`. The agent starts again at every login: a LaunchAgent
on macOS, the "Nexus agent" scheduled task on Windows (elevated, as agents started over SSH always were, so
it can read what `deploy.sh llama` installed, and at normal priority, which jobs inherit: a task's default is
below normal, with low disk priority). Every node runs the Nexus agent now; Duet's is retired.

`deploy.sh all [--force] [<coordinator host>]` reads `~/.duet/cluster.toml` from the coordinator (default
`mini`), installs and restarts each node's agent, then restarts the coordinator on the config and key already
there. A node's SSH host is its `ssh = "…"` in cluster.toml if set; otherwise the coordinator's host for an
agent at 127.0.0.1, `here` for this Mac, or the node's id. Nodes that don't answer are skipped and named at
the end. It refuses while jobs are running, since restarting an agent ends them; `--force` goes ahead.

`deploy.sh status` on forge also shows the "Nexus agent" task's state and last result, and says so when the
task is disabled (it was on 25 Oct, and the agent didn't come back). `deploy.sh agent` re-registers and
re-enables it, and turns on Task Scheduler's history so the next stop has a cause on record.

**Start agent:** `deploy.sh revive-keys [<coordinator host>]` (also run at the end of `all`) lets the coordinator
start a node's agent that has stopped, from **Start agent** on an offline Fleet card or by itself after 3 minutes.
It makes a key on the coordinator (`~/.ssh/nexus_coordinator`), adds it to each node's authorized keys behind a forced
command (`scripts/start-agent.sh` on macOS, `scripts/start-agent.ps1` on Windows, so the key can do nothing else),
writes `Host nexus-<id>` entries into the coordinator's `~/.ssh/config`, and checks each from the coordinator. The
scripts only start an agent that isn't running; on forge they re-enable a disabled task first. A machine that is
asleep, off or away doesn't answer SSH, so its card stays offline.

**One endpoint (OpenRouter):** the coordinator serves an OpenAI-compatible API at `http://<atlas>:7420/llm/v1` with its
own key (`~/.duet/gateway-key`, shown in Inference). It routes each request by `model`: the model served on the cluster,
or an OpenRouter model you added in Inference (Nemotron 3 Ultra's free endpoint is there to start). Store your OpenRouter
key with `scripts/deploy.sh openrouter-key`: it asks for the key without showing it and writes it only to the
coordinator's `~/.nexus/openrouter-key` (`--remove` deletes it). Fermion counts each OpenRouter model's requests per UTC
day against the free tier's limit (50 a day, about 1,000 with credit).

**Diffuse's image server (N1):** `deploy.sh diffuse forge` builds `~/nexus-diffuse/.venv` (PyTorch with CUDA,
diffusers) and the image model folders under `~/.duet/models`. Serve images from Inference; it runs as the job
`nexus-diffuse` on forge's port 7430, and Proton reaches it through the coordinator at `/img/v1` with the gateway's
key. `deploy.sh firewall forge` (a firewall change, so you run it) sets Windows Firewall rules for all of a node's Nexus
ports: the agent (7421) and the image server (7430) from the coordinator only, every other address blocked; the
model endpoint (8080) and llama.cpp's rpc-server (50052) from the home network and Tailscale. Windows Firewall only
applies while it's the node's firewall: a third-party one, such as Norton's, takes over and ignores these rules.
The image server also accepts connections from the coordinator's address alone (`NEXUS_DIFFUSE_ALLOW`). Image models download from Inference: a file's
address into the folder you pick, or a Hugging Face repo's address (`https://huggingface.co/<owner>/<repo>`) for a
whole diffusers pipeline, such as FLUX.2 klein, into `checkpoints/<repo>/`. For gated repos, store your Hugging Face
token on the node with `scripts/deploy.sh hf-token [<node>]` (asked for without showing it, written only to the node's
`~/.nexus/hf-token`, sent only to huggingface.co; `--remove` deletes it). Ideogram 4 reads JSON captions only, so the
coordinator expands a plain prompt for it (`server/magic_prompt.py`): with Ideogram's hosted magic prompt when
`scripts/deploy.sh ideogram-key` has stored your Ideogram API key on the coordinator, else with the model served on
the cluster and Ideogram's open-source system prompt (`magic_prompt_v1.txt`, Apache 2.0). The node
tests run on tiny models in that environment: `~/nexus-diffuse/.venv/bin/python -m pytest tests/test_diffuse_nodes.py`.

**Tailscale:** with Tailscale connected on a node, its agent reports the address (100.64.0.0/10) and the
Inference tab shows the endpoint's Tailscale form beside the LAN one; artifact links get one too when atlas
has it. Install Tailscale on each machine and sign in to the same tailnet; nothing else to configure.

## Adding a machine

1. Pick its name: the next unused one from `NAMES` in [`nexus_cluster/accents.py`](nexus_cluster/accents.py)
   (atlas, studio, vega, nova, kepler, halo, ember, quartz, drift, pip), or your own.
2. Install and start its agent: `scripts/deploy.sh install <host>`, then
   `scripts/deploy.sh agent <host> <name> worker <accent>`.
3. Add a `[[node]]` for it to the coordinator's `cluster.toml` and redeploy the coordinator.

The Mac you deploy from can be a node too, without SSH to itself: `scripts/deploy.sh here <name> <accent>`
installs to `~/nexus-cluster` and runs the agent as a LaunchAgent (allow python's incoming connections if
macOS asks). Its `url` is `http://<LocalHostName>.local:7421`. A laptop is offline while it sleeps or is
away, so placement never chooses one by itself: pin light jobs to it with **Run on** in the New job sheet. `deploy.sh here-stop` undoes it.

Colours come from `ACCENTS` in the same file: copper (forge), lavender (atlas, the Mac mini), then sky, teal, rose, gold,
coral, pine, orchid, sand, steel, ruby. Leave `accent` out and the coordinator gives the node the next
colour nobody has pinned, and logs a line asking you to pin it. Pin it (`accent = "sky"`) so reordering the
file never repaints a node. The coordinator's colour wins over the agent's `--accent` flag. The UI's copy of
the palette lives in `src/lib/nodeAccent.ts`; `tests/test_accents.py` fails if the two drift apart.
