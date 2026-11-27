"""Diffuse's image server without PyTorch: the catalogue, checking and planning graphs, cache keys, and the engine and
HTTP API with stand-in nodes (the real nodes are tested on tiny models in test_diffuse_nodes.py)."""
import json
import struct
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from nexus_cluster.diffuse.engine import Engine
from nexus_cluster.diffuse.errors import NodeError
from nexus_cluster.diffuse.graph import CATALOGUE, GraphError, parse
from nexus_cluster.diffuse.library import Library, family_of_keys
from nexus_cluster.diffuse.server import SECRET_HEADER, create_app

CKPT = "sd_xl_base_1.0.safetensors"

# The Diffuse Design doc's SDXL text-to-image example, as Proton sends it.
SDXL = {"graph": {
    "nodes": [
        {"id": "1", "type": "LoadCheckpoint", "values": {"checkpoint": CKPT}},
        {"id": "2", "type": "TextEncode", "values": {"text": "a lighthouse at dusk, oil painting"}},
        {"id": "3", "type": "TextEncode", "values": {"text": "blurry"}},
        {"id": "4", "type": "EmptyLatent", "values": {"width": 1024, "height": 1024, "batch": 1}},
        {"id": "5", "type": "KSampler", "values": {"seed": 42, "steps": 30, "cfg": 6.5, "sampler": "dpmpp_2m", "scheduler": "karras", "denoise": 1.0}},
        {"id": "6", "type": "VAEDecode", "values": {}},
        {"id": "7", "type": "SaveImage", "values": {"prefix": "lighthouse"}}],
    "links": [
        {"from": "1:clip", "to": "2:clip"}, {"from": "1:clip", "to": "3:clip"},
        {"from": "1:model", "to": "5:model"}, {"from": "2:conditioning", "to": "5:positive"},
        {"from": "3:conditioning", "to": "5:negative"}, {"from": "4:latent", "to": "5:latent"},
        {"from": "5:latent", "to": "6:latent"}, {"from": "1:vae", "to": "6:vae"},
        {"from": "6:image", "to": "7:images"}]}}


def choices(key):
    return {"checkpoints": [CKPT, "flux1-dev.safetensors"], "loras": ["detail-xl.safetensors", "flux-style.safetensors"]}.get(key) \
        or CATALOGUE["lists"].get(key)


def families(key, name):
    return {CKPT: "sdxl", "flux1-dev.safetensors": "flux", "detail-xl.safetensors": "sdxl", "flux-style.safetensors": "flux"}.get(name)


def graph(**changes):
    g = json.loads(json.dumps(SDXL))
    for nid, values in changes.items():
        next(n for n in g["graph"]["nodes"] if n["id"] == nid)["values"].update(values)
    return g


def errors_of(body):
    with pytest.raises(GraphError) as e:
        parse(body, choices, families=families)
    return e.value.nodes


def test_the_catalogue_is_the_docs_v1():
    assert CATALOGUE["version"] == 1 and len(CATALOGUE["nodes"]) == 16
    assert CATALOGUE["types"] == ["MODEL", "CLIP", "VAE", "CONDITIONING", "LATENT", "IMAGE", "MASK", "UPSCALER"]
    ks = next(n for n in CATALOGUE["nodes"] if n["type"] == "KSampler")
    assert [i["name"] for i in ks["inputs"]] == ["model", "positive", "negative", "latent", "seed", "steps", "cfg", "sampler", "scheduler", "denoise"]
    assert CATALOGUE["lists"]["samplers"][3] == "dpmpp_2m" and "karras" in CATALOGUE["lists"]["schedulers"]


def test_the_docs_sdxl_graph_plans_with_defaults_and_order():
    plan = parse(SDXL, choices, families=families)
    order = plan.order
    assert order[-1] == "7" and order.index("1") < order.index("2") < order.index("5") < order.index("6")
    assert plan.outputs == ["7"]
    assert plan.nodes["7"].values == {"prefix": "lighthouse"}


def test_only_what_the_outputs_need_runs():
    g = graph()
    g["graph"]["nodes"].append({"id": "9", "type": "EmptyLatent", "values": {}})     # connected to nothing
    plan = parse(g, choices, families=families)
    assert "9" not in plan.order and plan.nodes["9"].values["width"] == 1024


def test_a_new_seed_changes_only_the_sampler_and_what_follows():
    a, b = parse(graph(), choices, families=families), parse(graph(**{"5": {"seed": 43}}), choices, families=families)
    same = {nid for nid in a.order if a.nodes[nid].key == b.nodes[nid].key}
    assert same == {"1", "2", "3", "4"}


@pytest.mark.parametrize("mutate,node,says", [
    (lambda g: g["graph"]["nodes"].append({"id": "8", "type": "Nope"}), "8", "no node type"),
    (lambda g: g["graph"]["links"].append({"from": "2:conditioning", "to": "6:vae"}), "6", "takes VAE"),
    (lambda g: g["graph"]["links"].append({"from": "3:conditioning", "to": "5:positive"}), "5", "two links"),
    (lambda g: g["graph"]["links"].remove({"from": "1:model", "to": "5:model"}), "5", "isn't linked"),
    (lambda g: next(n for n in g["graph"]["nodes"] if n["id"] == "5")["values"].update(steps=500), "5", "between 1 and 150"),
    (lambda g: next(n for n in g["graph"]["nodes"] if n["id"] == "1")["values"].update(checkpoint="nope.safetensors"), "1", "isn't one of"),
    (lambda g: next(n for n in g["graph"]["nodes"] if n["id"] == "5")["values"].update(sampler="magic"), "5", "isn't one of"),
    (lambda g: next(n for n in g["graph"]["nodes"] if n["id"] == "5")["values"].update(colour=1), "5", "no setting"),
    (lambda g: g["graph"]["links"].append({"from": "6:image", "to": "x"}), "", "isn't a port"),
])
def test_what_cant_run_says_why_per_node(mutate, node, says):
    g = graph()
    mutate(g)
    errs = errors_of(g)
    assert node in errs and says in errs[node], errs


def test_cycles_and_graphs_with_no_output_are_refused():
    g = {"graph": {"nodes": [{"id": "a", "type": "InvertMask"}, {"id": "b", "type": "InvertMask"}, {"id": "s", "type": "PreviewImage"}],
                   "links": [{"from": "a:mask", "to": "b:mask"}, {"from": "b:mask", "to": "a:mask"}]}}
    errs = errors_of(g)
    assert any("cycle" in v for v in errs.values()) and "s" in errs   # and the preview has no image linked
    assert "nothing to run" in errors_of({"graph": {"nodes": [{"id": "1", "type": "EmptyLatent"}], "links": []}})[""]


def test_a_lora_from_another_family_is_invalid():
    g = graph()
    g["graph"]["nodes"].append({"id": "L", "type": "LoadLoRA", "values": {"lora": "flux-style.safetensors"}})
    g["graph"]["links"] = [l for l in g["graph"]["links"] if l["to"] not in ("5:model", "2:clip", "3:clip")] + [
        {"from": "1:model", "to": "L:model"}, {"from": "1:clip", "to": "L:clip"},
        {"from": "L:model", "to": "5:model"}, {"from": "L:clip", "to": "2:clip"}, {"from": "L:clip", "to": "3:clip"}]
    assert "flux LoRA, but the model is sdxl" in errors_of(g)["L"]
    next(n for n in g["graph"]["nodes"] if n["id"] == "L")["values"]["lora"] = "detail-xl.safetensors"
    assert parse(g, choices, families=families).order


def test_families_from_tensor_names():
    assert family_of_keys(["model.diffusion_model.input_blocks.0.0.weight", "conditioner.embedders.1.model.ln_final.weight"]) == "sdxl"
    assert family_of_keys(["cond_stage_model.transformer.text_model.embeddings.position_ids", "model.diffusion_model.x"]) == "sd15"
    assert family_of_keys(["double_blocks.0.img_attn.qkv.weight"]) == "flux"
    assert family_of_keys(["model.diffusion_model.joint_blocks.0.x_block.attn.qkv.weight"]) == "sd3"
    assert family_of_keys(["lora_te1_text_model.x", "lora_te2_text_model.x"]) == "sdxl"
    assert family_of_keys(["decoder.conv_in.weight"], {"decoder.conv_in.weight": [512, 16, 3, 3]}, "ae.safetensors") == "flux"


def test_flux2_is_told_apart_from_flux(tmp_path):
    from nexus_cluster.diffuse.library import family_of
    klein = tmp_path / "FLUX.2-klein-4B"
    klein.mkdir()
    (klein / "model_index.json").write_text(json.dumps({"_class_name": "Flux2KleinPipeline"}))
    dev = tmp_path / "FLUX.1-dev"
    dev.mkdir()
    (dev / "model_index.json").write_text(json.dumps({"_class_name": "FluxPipeline"}))
    vae = tmp_path / "flux2-vae"
    vae.mkdir()
    (vae / "config.json").write_text(json.dumps({"_class_name": "AutoencoderKLFlux2", "latent_channels": 32}))
    assert (family_of(klein), family_of(dev), family_of(vae)) == ("flux2", "flux", "flux2")
    ideogram = tmp_path / "ideogram-4-nf4-diffusers"
    ideogram.mkdir()
    (ideogram / "model_index.json").write_text(json.dumps({"_class_name": "Ideogram4Pipeline"}))
    assert family_of(ideogram) == "ideogram4"
    header = json.dumps({"double_blocks.0.img_attn.qkv.weight": {"dtype": "BF16", "shape": [1], "data_offsets": [0, 2]}}).encode()
    for name in ("flux-2-klein-4b.safetensors", "flux1-dev.safetensors"):
        (tmp_path / name).write_bytes(struct.pack("<Q", len(header)) + header + b"\0\0")
    assert family_of(tmp_path / "flux-2-klein-4b.safetensors") == "flux2"    # by name: FLUX.2 shares FLUX.1's tensor names
    assert family_of(tmp_path / "flux1-dev.safetensors") == "flux"


def test_the_library_lists_files_with_family_and_size(tmp_path):
    lib = Library(tmp_path)
    header = json.dumps({"conditioner.embedders.1.x": {"dtype": "F16", "shape": [1], "data_offsets": [0, 2]}}).encode()
    (tmp_path / "checkpoints" / CKPT).write_bytes(struct.pack("<Q", len(header)) + header + b"\0\0")
    (tmp_path / "checkpoints" / "notes.txt").write_text("not a model")
    (tmp_path / "upscalers" / "4x.pth").write_bytes(b"x" * 10)
    listing = lib.listing()
    assert listing["checkpoints"] == [{"name": CKPT, "family": "sdxl", "bytes": 8 + len(header) + 2}]
    assert listing["upscalers"] == [{"name": "4x.pth", "bytes": 10}] and listing["loras"] == listing["vaes"] == []


# ── the engine and the API, with stand-in nodes ──────────────────────────
class Fake:
    """Stand-ins for the nodes: they record what ran and pass simple values along."""
    def __init__(self):
        self.ran = []

    def table(self):
        def node(name, outputs):
            def fn(ctx, inputs, values):
                self.ran.append(ctx.node)
                if name == "KSampler":
                    for i in range(values["steps"]):
                        ctx.progress(ctx.node, i + 1, values["steps"])
                        if values["steps"] >= 100:
                            time.sleep(0.01)          # long enough for another run to queue behind it
                        if ctx.cancelled():
                            from nexus_cluster.diffuse.errors import Cancelled
                            raise Cancelled()
                    if values.get("cfg") == 29.0:
                        raise NodeError("oom", "out of GPU memory")
                return {o: f"{name}:{o}" for o in outputs}
            return fn

        def save(ctx, inputs, values):
            self.ran.append(ctx.node)
            from PIL import Image
            return {"_images": ctx.save(ctx.node, [Image.new("RGB", (8, 6), "red")], values.get("prefix", "image"))}
        t = {n["type"]: node(n["type"], [o["name"] for o in n["outputs"]]) for n in CATALOGUE["nodes"]}
        t["SaveImage"] = t["PreviewImage"] = save
        return t


@pytest.fixture
def api(tmp_path):
    header = json.dumps({"conditioner.embedders.1.x": {"dtype": "F16", "shape": [1], "data_offsets": [0, 2]}}).encode()
    (tmp_path / "models" / "checkpoints").mkdir(parents=True)
    (tmp_path / "models" / "checkpoints" / CKPT).write_bytes(struct.pack("<Q", len(header)) + header + b"\0\0")
    fake = Fake()
    lib = Library(tmp_path / "models")
    engine = Engine(lib, tmp_path / "data", nodes=fake.table())
    app = create_app(tmp_path / "models", tmp_path / "data", secret="s3cret", engine=engine)
    return TestClient(app), {SECRET_HEADER: "s3cret"}, fake, engine


def events_of(client, auth, run):
    out = []
    with client.stream("GET", f"/img/v1/runs/{run}/events", headers=auth) as r:
        assert r.headers["content-type"].startswith("text/event-stream")
        kind = None
        for line in r.iter_lines():
            if line.startswith("event: "):
                kind = line[7:]
            elif line.startswith("data: "):
                out.append((kind, json.loads(line[6:])))
    return out


def test_only_the_gateway_gets_in(api):
    client, auth, _, _ = api
    r = client.get("/img/v1/nodes")
    assert r.status_code == 401 and r.json()["error"] == "key"
    assert client.get("/img/v1/nodes", headers={SECRET_HEADER: "wrong"}).status_code == 401
    assert client.get("/img/v1/nodes", headers=auth).json() == CATALOGUE


def test_a_run_streams_its_events_and_saves_its_image(api):
    client, auth, fake, _ = api
    r = client.post("/img/v1/runs", headers=auth, json=graph(**{"5": {"steps": 3}}))
    assert r.status_code == 200 and r.json()["position"] in (0, 1)
    evs = events_of(client, auth, r.json()["run"])
    kinds = [k for k, _ in evs]
    assert kinds[0] == "queued" and "started" in kinds and kinds[-1] == "done"
    assert [d for k, d in evs if k == "progress"] == [{"id": "5", "step": s, "steps": 3} for s in (1, 2, 3)]
    assert [d["id"] for k, d in evs if k == "node" and d["state"] == "done"] == ["1", "2", "3", "4", "5", "6", "7"]
    img = next(d for k, d in evs if k == "image")
    assert (img["id"], img["index"], img["width"], img["height"]) == ("7", 0, 8, 6) and img["image"].startswith("lighthouse-")
    png = client.get(f"/img/v1/images/{img['image']}", headers=auth)
    assert png.headers["content-type"] == "image/png"
    from PIL import Image
    import io
    flow = json.loads(Image.open(io.BytesIO(png.content)).text["proton-flow"])
    assert flow == graph(**{"5": {"steps": 3}})["graph"]        # the graph rides in the PNG


def test_a_new_seed_reruns_only_the_sampler_and_decode(api):
    client, auth, fake, _ = api
    events_of(client, auth, client.post("/img/v1/runs", headers=auth, json=graph(**{"5": {"steps": 1}})).json()["run"])
    fake.ran.clear()
    evs = events_of(client, auth, client.post("/img/v1/runs", headers=auth, json=graph(**{"5": {"steps": 1, "seed": 7}})).json()["run"])
    assert {d["id"] for k, d in evs if k == "node" and d["state"] == "cached"} == {"1", "2", "3", "4"}
    assert fake.ran == ["5", "6", "7"]


def test_an_invalid_graph_is_refused_before_it_queues(api):
    client, auth, _, engine = api
    r = client.post("/img/v1/runs", headers=auth, json=graph(**{"5": {"steps": 0}}))
    assert r.status_code == 400 and r.json()["error"] == "invalid" and "5" in r.json()["nodes"]
    assert not engine.runs


def test_errors_and_cancels_end_the_stream(api):
    client, auth, _, engine = api
    evs = events_of(client, auth, client.post("/img/v1/runs", headers=auth, json=graph(**{"5": {"steps": 1, "cfg": 29.0}})).json()["run"])
    assert evs[-1] == ("error", {"id": "5", "error": "oom", "message": "out of GPU memory"})
    # a long run, and one queued behind it that is cancelled before it starts
    slow = client.post("/img/v1/runs", headers=auth, json=graph(**{"5": {"steps": 150, "seed": 1}})).json()["run"]
    queued = client.post("/img/v1/runs", headers=auth, json=graph(**{"5": {"steps": 1, "seed": 2}})).json()
    assert queued["position"] >= 1
    assert client.post(f"/img/v1/runs/{queued['run']}/cancel", headers=auth).json() == {"ok": True}
    assert events_of(client, auth, queued["run"])[-1] == ("cancelled", {})
    client.post(f"/img/v1/runs/{slow}/cancel", headers=auth)
    assert events_of(client, auth, slow)[-1][0] in ("cancelled", "done")
    assert client.post("/img/v1/runs/nope/cancel", headers=auth).status_code == 404


def test_uploads_feed_load_image_and_status_and_models_answer(api):
    client, auth, _, engine = api
    from PIL import Image
    import io
    buf = io.BytesIO()
    Image.new("RGBA", (5, 4)).save(buf, "PNG")
    up = client.post("/img/v1/uploads", headers={**auth, "Content-Type": "image/png"}, content=buf.getvalue()).json()
    assert (up["width"], up["height"]) == (5, 4)
    assert client.post("/img/v1/uploads", headers=auth, content=b"not an image").status_code == 400
    g = {"graph": {"nodes": [{"id": "i", "type": "LoadImage", "values": {"image": up["id"]}}, {"id": "p", "type": "PreviewImage"}],
                   "links": [{"from": "i:image", "to": "p:images"}]}}
    assert events_of(client, auth, client.post("/img/v1/runs", headers=auth, json=g).json()["run"])[-1][0] == "done"
    g["graph"]["nodes"][0]["values"]["image"] = "gone"
    assert "upload" in client.post("/img/v1/runs", headers=auth, json=g).json()["nodes"]["i"]
    st = client.get("/img/v1/status", headers=auth).json()
    assert set(st) == {"gpu", "loaded", "queue", "running"} and st["queue"] == [] and st["running"] is None
    assert client.get("/img/v1/models", headers=auth).json()["checkpoints"][0]["family"] == "sdxl"


def test_old_outputs_and_uploads_are_swept(tmp_path):
    engine = Engine(Library(tmp_path / "m"), tmp_path / "d", nodes={})
    old = engine.images / "x.png"
    old.write_bytes(b"png")
    import os
    os.utime(old, (time.time() - 2 * 86400,) * 2)
    (engine.uploads / "y.png").write_bytes(b"png")
    engine.sweep()
    assert not old.exists() and (engine.uploads / "y.png").exists()
    assert engine.image_path("../etc/passwd") is None


def test_only_the_coordinators_address_may_connect(tmp_path):
    lib = Library(tmp_path / "m")
    engine = Engine(lib, tmp_path / "d", nodes={})
    client = TestClient(create_app(tmp_path / "m", tmp_path / "d", secret="s3cret", engine=engine, allow={"192.0.2.61"}))
    r = client.get("/img/v1/nodes", headers={SECRET_HEADER: "s3cret"})     # TestClient connects as "testclient"
    assert r.status_code == 403 and r.json()["error"] == "key"
    ok = TestClient(create_app(tmp_path / "m", tmp_path / "d", secret="s3cret", engine=engine, allow={"testclient"}))
    assert ok.get("/img/v1/nodes", headers={SECRET_HEADER: "s3cret"}).status_code == 200


def test_image_sizes_must_be_whole_steps_and_are_refused_before_queueing():
    g = graph()
    latent = next(n for n in g["graph"]["nodes"] if n["type"] == "EmptyLatent")
    latent["values"].update(width=3024, height=1964)          # a photo's size: 1964 isn't a multiple of 8
    assert errors_of(g)[latent["id"]] == "height must be a multiple of 8: 1960 or 1968, not 1964"
    latent["values"]["height"] = 1968
    assert parse(g, choices, families=families).order
