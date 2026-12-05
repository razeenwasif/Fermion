"""fermion_track, the jobs' tracking client: wandb's step semantics, config, summary, the record file."""

import argparse
import json
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "client"))
import fermion_track  # noqa: E402
import nexus_track  # noqa: E402


@pytest.fixture
def track(tmp_path, monkeypatch):
    path = tmp_path / "track.jsonl"
    monkeypatch.setenv("FERMION_TRACK_FILE", str(path))
    monkeypatch.delenv("NEXUS_TRACK_FILE", raising=False)
    monkeypatch.delenv("FERMION_TRACK_MODE", raising=False)
    monkeypatch.delenv("NEXUS_TRACK_MODE", raising=False)
    monkeypatch.delenv("WANDB_MODE", raising=False)
    yield path
    fermion_track.finish()
    fermion_track.run = None


def records(path: Path, kind: str | None = None) -> list[dict]:
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    return [r for r in rows if kind is None or r["k"] == kind]


def test_steps_follow_wandb(track):
    fermion_track.init(project="p", config={"lr": 3e-4})
    fermion_track.log({"loss": 1.0})                         # step 0
    fermion_track.log({"loss": 0.9})                         # step 1
    fermion_track.log({"acc": 0.5}, commit=False)            # step 2, not finished
    fermion_track.log({"loss": 0.8})                         # joins step 2
    fermion_track.log({"loss": 0.7}, step=10)
    fermion_track.log({"loss": 0.6}, step=5)                 # behind: dropped
    fermion_track.log({"eval": {"acc": 0.6, "f1": 0.4}}, step=10)  # step 10 is done: dropped too
    fermion_track.log({"eval": {"acc": 0.7}}, step=11)
    fermion_track.finish()
    logs = [(r["step"], r["data"]) for r in records(track, "log")]
    assert logs == [(0, {"loss": 1.0}), (1, {"loss": 0.9}), (2, {"acc": 0.5, "loss": 0.8}),
                    (10, {"loss": 0.7}), (11, {"eval/acc": 0.7})]


def test_same_step_twice_with_commit_false(track):
    fermion_track.init()
    fermion_track.log({"a": 1}, step=3, commit=False)
    fermion_track.log({"b": 2}, step=3)
    fermion_track.log({"c": 3}, step=4)
    fermion_track.finish()
    assert [(r["step"], r["data"]) for r in records(track, "log")] == [(3, {"a": 1.0, "b": 2.0}), (4, {"c": 3.0})]


def test_non_numbers_are_skipped_and_numpy_like_scalars_kept(track):
    class Scalar:              # stands in for a numpy / torch 0-d value
        ndim = 0
        def item(self): return 0.25
    fermion_track.init()
    fermion_track.log({"loss": Scalar(), "name": "x", "flag": True, "vec": [1, 2]})
    fermion_track.finish()
    assert records(track, "log")[0]["data"] == {"loss": 0.25, "flag": 1.0}


def test_config_dict_attribute_and_namespace(track):
    run = fermion_track.init(config=argparse.Namespace(lr=0.1, layers=[1, 2]))
    fermion_track.config.batch = 32
    fermion_track.config.update({"opt": "adam"})
    assert run.config.lr == 0.1 and fermion_track.config["batch"] == 32
    merged = {}
    for r in records(track, "config"):
        merged.update(r["data"])
    assert merged == {"lr": 0.1, "layers": [1, 2], "batch": 32, "opt": "adam"}


def test_summary_last_value_best_and_manual(track):
    fermion_track.init()
    fermion_track.define_metric("val/loss", summary="min")
    for i, (loss, v) in enumerate([(3, 2.0), (2, 1.5), (1, 1.8)]):
        fermion_track.log({"loss": loss, "val/loss": v})
    fermion_track.summary["note"] = "ok"
    fermion_track.finish()
    auto = [r for r in records(track, "summary") if r.get("auto")][0]["data"]
    assert auto == {"loss": 1.0, "val/loss": 1.5}
    assert any(r["data"] == {"note": "ok"} for r in records(track, "summary") if not r.get("auto"))
    fin = records(track, "finish")[0]
    assert fin["steps"] == 3


def test_init_record_uses_the_job_id(track, monkeypatch):
    monkeypatch.setenv("DUET_JOB_ID", "j-1234abcd")
    fermion_track.init(project="lora", tags=["a"], notes="n", entity="ignored", reinit=True)
    first = records(track)[0]
    assert first["k"] == "init" and first["id"] == "j-1234abcd" and first["project"] == "lora" and first["tags"] == ["a"]
    assert first["client"].startswith("fermion_track ")


def test_disabled_mode_writes_nothing(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("FERMION_TRACK_FILE", raising=False)
    monkeypatch.delenv("NEXUS_TRACK_FILE", raising=False)
    fermion_track.init(mode="disabled")
    fermion_track.log({"x": 1})
    fermion_track.finish()
    fermion_track.run = None
    assert not (tmp_path / "fermion-runs").exists()


def test_off_cluster_writes_a_local_folder(tmp_path):
    code = ("import fermion_track as wandb\n"
            "wandb.init(project='p', id='local1')\n"
            "wandb.log({'x': 1})\n")       # no finish(): atexit finishes it
    env = {"PYTHONPATH": str(Path(fermion_track.__file__).parents[1]), "PATH": "/usr/bin:/bin"}
    subprocess.run([sys.executable, "-c", code], cwd=tmp_path, env=env, check=True)
    rows = [json.loads(l) for l in (tmp_path / "fermion-runs" / "local1" / "track.jsonl").read_text().splitlines()]
    assert [r["k"] for r in rows] == ["init", "log", "summary", "finish"]


def test_legacy_nexus_track_alias_and_env_var(tmp_path, monkeypatch):
    assert nexus_track is fermion_track
    path = tmp_path / "legacy-track.jsonl"
    monkeypatch.delenv("FERMION_TRACK_FILE", raising=False)
    monkeypatch.setenv("NEXUS_TRACK_FILE", str(path))
    monkeypatch.delenv("FERMION_TRACK_MODE", raising=False)
    monkeypatch.delenv("NEXUS_TRACK_MODE", raising=False)
    monkeypatch.delenv("WANDB_MODE", raising=False)
    nexus_track.init(project="compat")
    nexus_track.log({"loss": 0.5})
    nexus_track.finish()
    nexus_track.run = None
    assert records(path, "log")[0]["data"] == {"loss": 0.5}


def test_alert_save_progress(track, capsys):
    fermion_track.init()
    fermion_track.alert("Diverged", "loss is nan", level=fermion_track.AlertLevel.WARN)
    fermion_track.save(track)                   # any existing file
    fermion_track.progress(0.5)
    fermion_track.finish()
    assert records(track, "alert")[0]["title"] == "Diverged"
    assert records(track, "artifact")[0]["name"] == "track.jsonl"
    assert "DUET_PROGRESS 0.5000" in capsys.readouterr().out


def test_artifacts_are_copied_hashed_and_recorded(track, tmp_path):
    import hashlib
    src = tmp_path / "out"
    (src / "adapter").mkdir(parents=True)
    (src / "adapter" / "weights.bin").write_bytes(b"w" * 100)
    (src / "adapter" / "config.json").write_text('{"r": 8}')
    fermion_track.init()
    art = fermion_track.Artifact("lora-adapter", type="model", metadata={"r": 8})
    art.add_dir(src / "adapter")
    fermion_track.log_artifact(art, aliases=["best"])
    (src / "adapter" / "weights.bin").write_bytes(b"x" * 5)          # overwritten after logging
    fermion_track.save(src / "adapter" / "config.json")
    fermion_track.finish()
    first, second = records(track, "artifact")
    assert first["name"] == "lora-adapter" and first["type"] == "model" and first["aliases"] == ["best"]
    assert [f["path"] for f in first["files"]] == ["config.json", "weights.bin"]
    assert first["size"] == 100 + len('{"r": 8}') and first["metadata"] == {"r": 8}
    staged = Path(first["dir"])
    assert staged.parent.name == "artifacts" and staged.parent.parent == track.parent
    assert (staged / "weights.bin").read_bytes() == b"w" * 100          # the logged copy didn't change
    assert first["files"][1]["sha256"] == hashlib.sha256(b"w" * 100).hexdigest()
    assert second["name"] == "config.json" and second["type"] == "file"


def test_use_artifact_records_lineage_and_bad_names_are_refused(track):
    fermion_track.init()
    fermion_track.use_artifact("lora-adapter:best")
    with pytest.raises(ValueError):
        fermion_track.Artifact("../escape")
    art = fermion_track.Artifact("ok")
    with pytest.raises(ValueError):
        art.add_file(track, name="../../etc/passwd")
    fermion_track.finish()
    assert records(track, "use")[0] == {**records(track, "use")[0], "name": "lora-adapter", "alias": "best"}


def test_images_from_pixels_paths_and_channels_first(track, tmp_path):
    import struct, zlib
    fermion_track.init()
    grey = [[0, 128, 255], [255, 128, 0]]                       # 2 × 3, 0–255
    rgb01 = [[[1.0, 0.0, 0.0], [0.0, 1.0, 0.0]]]                 # 1 × 2 × 3, 0–1
    chw = [[[0, 255]], [[0, 0]], [[255, 0]]]                     # 3 × 1 × 2: channels first
    src = tmp_path / "pic.png"
    src.write_bytes(b"\x89PNG\r\n\x1a\nnot really")
    fermion_track.log({"samples": [fermion_track.Image(grey, caption="g"), fermion_track.Image(rgb01)], "loss": 1.0})
    fermion_track.log({"pred": fermion_track.Image(chw), "file": fermion_track.Image(src, caption="from disk")})
    fermion_track.finish()
    media = records(track, "media")
    assert [(m["key"], m["step"], len(m["files"])) for m in media] == [("samples", 0, 2), ("pred", 1, 1), ("file", 1, 1)]
    assert records(track, "log")[0]["data"] == {"loss": 1.0}

    def decode(path):
        b = Path(path).read_bytes()
        assert b[:8] == b"\x89PNG\r\n\x1a\n"
        w, h, depth, colour = struct.unpack(">IIBB", b[16:26])
        i = b.index(b"IDAT")
        n = struct.unpack(">I", b[i - 4:i])[0]
        return w, h, colour, zlib.decompress(b[i + 4:i + 4 + n])
    w, h, colour, raw = decode(media[0]["files"][0]["path"])
    assert (w, h, colour) == (3, 2, 0) and raw == b"\x00\x00\x80\xff\x00\xff\x80\x00"
    w, h, colour, raw = decode(media[0]["files"][1]["path"])
    assert (w, h, colour) == (2, 1, 2) and raw == b"\x00\xff\x00\x00\x00\xff\x00"
    w, h, colour, raw = decode(media[1]["files"][0]["path"])
    assert (w, h, colour) == (2, 1, 2) and raw == b"\x00\x00\x00\xff\xff\x00\x00"
    assert media[0]["files"][0]["caption"] == "g" and media[2]["files"][0]["caption"] == "from disk"
