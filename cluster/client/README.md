# fermion-track

Lightweight, standard-library-only experiment tracker with a drop-in `wandb` core API (`init`, `log`, `config`, `summary`, `define_metric`, `Artifact`, `log_artifact`, `use_artifact`, `Image`, `save`, `alert`, `finish`).

- **Zero dependencies:** pure Python standard library (`>=3.9`).
- **Offline & Cluster-ready:** writes `./fermion-runs/<id>/track.jsonl` anywhere, and streams live metrics, artifacts, and images automatically when running inside a `Fermion` cluster job (`$FERMION_TRACK_FILE` or legacy `$NEXUS_TRACK_FILE`).
- **Backwards compatibility:** also ships a `nexus_track` import alias so existing scripts using `import nexus_track` keep working unchanged.

## Quickstart

```python
import fermion_track as wandb

wandb.init(project="lora", config={"lr": 3e-4})
for step in range(100):
    wandb.log({"train/loss": 1.0 / (step + 1)}, step=step)
wandb.finish()
```
