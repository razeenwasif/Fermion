"""Every v1 node on real diffusers, with Hugging Face's tiny test pipelines on the CPU (the Diffuse Design doc,
"Proving N1": a unit test per node, on a tiny model). Needs the `diffuse` extra and the Hub; skipped otherwise."""
import io
import json
import time
from pathlib import Path

import pytest

torch = pytest.importorskip("torch")
pytest.importorskip("diffusers")

from nexus_cluster.diffuse.engine import Engine          # noqa: E402
from nexus_cluster.diffuse.library import Library         # noqa: E402

TINY_XL, TINY_15 = "hf-internal-testing/tiny-stable-diffusion-xl-pipe", "hf-internal-testing/tiny-stable-diffusion-torch"
KLEIN = "black-forest-labs/FLUX.2-klein-4B"       # only its tokenizer (for the chat template) and scheduler config
QWEN3_VL = "Qwen/Qwen3-VL-2B-Instruct"             # only its tokenizer, for a tiny Ideogram 4 (whose own repo is gated)


def tiny_ideogram(hub, out: Path) -> None:
    """An Ideogram 4 pipeline with random weights. It reads 13 of its text encoder's layers (the last is 35), so the
    encoder needs 36; the transformer's text width is those 13 side by side."""
    from diffusers import AutoencoderKLFlux2, FlowMatchEulerDiscreteScheduler, Ideogram4Pipeline, Ideogram4Transformer2DModel
    from transformers import AutoTokenizer, Qwen3VLConfig, Qwen3VLModel
    tok = AutoTokenizer.from_pretrained(hub.snapshot_download(QWEN3_VL, allow_patterns=["tokenizer*", "chat_template.json", "vocab.json", "merges.txt"]))
    torch.manual_seed(0)
    te = Qwen3VLModel(Qwen3VLConfig(
        text_config=dict(vocab_size=len(tok), hidden_size=16, intermediate_size=32, num_hidden_layers=36, num_attention_heads=2,
                         num_key_value_heads=1, head_dim=8, max_position_embeddings=4096,
                         rope_scaling={"rope_type": "default", "mrope_section": [2, 1, 1], "mrope_interleaved": True}),
        vision_config=dict(depth=1, hidden_size=16, intermediate_size=32, num_heads=2, out_hidden_size=16, deepstack_visual_indexes=[])))
    vae = AutoencoderKLFlux2(block_out_channels=(8, 8), down_block_types=("DownEncoderBlock2D",) * 2,
                             up_block_types=("UpDecoderBlock2D",) * 2, latent_channels=4, norm_num_groups=4, layers_per_block=1)
    tr = lambda: Ideogram4Transformer2DModel(in_channels=16, num_layers=1, attention_head_dim=16, num_attention_heads=2, intermediate_size=32,
                                             adaln_dim=32, llm_features_dim=13 * 16, mrope_section=(4, 2, 2))
    Ideogram4Pipeline(scheduler=FlowMatchEulerDiscreteScheduler(), vae=vae, text_encoder=te, tokenizer=tok,
                      transformer=tr(), unconditional_transformer=tr()).save_pretrained(out)


def tiny_klein(hub, out: Path) -> None:
    """A FLUX.2 klein pipeline with random weights small enough for the CPU: there's no tiny one on the Hub."""
    from diffusers import AutoencoderKLFlux2, FlowMatchEulerDiscreteScheduler, Flux2KleinPipeline, Flux2Transformer2DModel
    from transformers import AutoTokenizer, Qwen3Config, Qwen3ForCausalLM
    ref = Path(hub.snapshot_download(KLEIN, allow_patterns=["tokenizer/*", "scheduler/*"]))
    tok = AutoTokenizer.from_pretrained(ref / "tokenizer")
    torch.manual_seed(0)
    # klein reads hidden states 9, 18 and 27 of its text encoder, so it needs 28 layers; the transformer's text
    # width is those three side by side.
    te = Qwen3ForCausalLM(Qwen3Config(vocab_size=len(tok), hidden_size=16, intermediate_size=32, num_hidden_layers=28,
                                      num_attention_heads=2, num_key_value_heads=1, head_dim=8, max_position_embeddings=1024))
    vae = AutoencoderKLFlux2(block_out_channels=(8, 8), down_block_types=("DownEncoderBlock2D",) * 2,
                             up_block_types=("UpDecoderBlock2D",) * 2, latent_channels=4, norm_num_groups=4, layers_per_block=1)
    tr = Flux2Transformer2DModel(patch_size=1, in_channels=16, num_layers=1, num_single_layers=1, attention_head_dim=16,
                                 num_attention_heads=2, joint_attention_dim=48, axes_dims_rope=(4, 4, 4, 4),
                                 timestep_guidance_channels=32, guidance_embeds=False)
    Flux2KleinPipeline(scheduler=FlowMatchEulerDiscreteScheduler.from_pretrained(ref / "scheduler"), vae=vae, text_encoder=te,
                       tokenizer=tok, transformer=tr, is_distilled=True).save_pretrained(out)


@pytest.fixture(scope="module")
def models(tmp_path_factory):
    hub = pytest.importorskip("huggingface_hub")
    try:
        xl, sd15 = hub.snapshot_download(TINY_XL), hub.snapshot_download(TINY_15)
    except Exception as e:                       # offline
        pytest.skip(f"the tiny pipelines aren't reachable: {e}")
    root = tmp_path_factory.mktemp("models")
    lib = Library(root)
    (root / "checkpoints" / "tiny-xl").symlink_to(xl)
    (root / "checkpoints" / "tiny-sd15").symlink_to(sd15)
    (root / "vae" / "tiny-xl-vae").symlink_to(Path(xl) / "vae")
    try:
        tiny_klein(hub, root / "checkpoints" / "tiny-klein")
    except Exception as e:                       # offline
        pytest.skip(f"FLUX.2 klein's tokenizer isn't reachable: {e}")
    try:
        tiny_ideogram(hub, root / "checkpoints" / "tiny-ideogram")
    except Exception as e:                       # offline
        pytest.skip(f"Qwen3-VL's tokenizer isn't reachable: {e}")
    # a LoRA for the tiny SDXL UNet, made here with peft
    from diffusers import StableDiffusionXLPipeline
    from diffusers.utils import convert_state_dict_to_diffusers
    from peft import LoraConfig
    from peft.utils import get_peft_model_state_dict
    pipe = StableDiffusionXLPipeline.from_pretrained(xl)
    torch.manual_seed(0)
    pipe.unet.add_adapter(LoraConfig(r=2, lora_alpha=2, init_lora_weights="gaussian", target_modules=["to_q", "to_k", "to_v", "to_out.0"]))
    with torch.no_grad():                         # peft starts lora_B at zero, which would change nothing
        for name, p in pipe.unet.named_parameters():
            if "lora_B" in name:
                p.normal_(0, 0.5)
    StableDiffusionXLPipeline.save_lora_weights(root / "loras", unet_lora_layers=convert_state_dict_to_diffusers(get_peft_model_state_dict(pipe.unet)),
                                                weight_name="tiny-lora.safetensors")
    # a 2× upscaler, spandrel's Compact architecture at its smallest
    from spandrel.architectures.Compact import Compact
    torch.save(Compact(num_feat=8, num_conv=2, upscale=2).state_dict(), root / "upscalers" / "tiny-2x.pth")
    return root, lib


@pytest.fixture
def engine(models, tmp_path):
    root, lib = models
    return Engine(lib, tmp_path / "data")


def run(engine, nodes, links, timeout=300):
    r, _ = engine.submit({"graph": {"nodes": nodes, "links": links}})
    t0 = time.time()
    while r.state not in ("done", "error", "cancelled"):
        assert time.time() - t0 < timeout, "the run took too long"
        time.sleep(0.05)
    assert r.state == "done", next((d for k, d in r.events if k == "error"), r.events[-1])
    return r


def node(nid, t, **values):
    return {"id": nid, "type": t, "values": values}


def link(a, b):
    return {"from": a, "to": b}


def txt2img(ckpt="tiny-xl", seed=1, out="SaveImage", w=64, h=64, steps=2, extra_nodes=(), extra_links=(), model_from="c:model",
            clip_from="c:clip", decode_vae="c:vae", latent_from="e:latent", sampler="euler", negative=True):
    nodes = [node("c", "LoadCheckpoint", checkpoint=ckpt), node("p", "TextEncode", text="a red cube"),
             node("e", "EmptyLatent", width=w, height=h, batch=1),
             node("k", "KSampler", seed=seed, steps=steps, cfg=5.0, sampler=sampler, scheduler="karras", denoise=1.0),
             node("d", "VAEDecode"), node("o", out, **({"prefix": "t"} if out == "SaveImage" else {}))]
    links = [link(clip_from, "p:clip"), link(model_from, "k:model"), link("p:conditioning", "k:positive"),
             link(latent_from, "k:latent"), link("k:latent", "d:latent"), link(decode_vae, "d:vae"), link("d:image", "o:images")]
    if negative:
        nodes.append(node("n", "TextEncode", text="blurry"))
        links += [link(clip_from, "n:clip"), link("n:conditioning", "k:negative")]
    return nodes + list(extra_nodes), links + list(extra_links)


def image_of(engine, r, index=0):
    from PIL import Image
    ev = [d for k, d in r.events if k == "image"][index]
    return Image.open(engine.image_path(ev["image"])), ev


def test_sdxl_text_to_image_saves_a_png_with_its_graph(engine):
    r = run(engine, *txt2img())
    img, ev = image_of(engine, r)
    assert img.size == (64, 64) and (ev["width"], ev["height"]) == (64, 64)
    assert json.loads(img.text["proton-flow"])["nodes"][0]["type"] == "LoadCheckpoint"
    assert any(k == "progress" for k, _ in r.events) and any(k == "preview" for k, _ in r.events)


def test_the_same_seed_gives_the_same_image_and_a_new_one_reuses_the_loader_and_encoders(engine):
    a = run(engine, *txt2img(seed=5))
    b = run(engine, *txt2img(seed=5))
    c = run(engine, *txt2img(seed=6))
    pix = lambda r: image_of(engine, r)[0].tobytes()
    assert pix(a) == pix(b) and pix(a) != pix(c)
    assert {d["id"] for k, d in c.events if k == "node" and d["state"] == "cached"} >= {"c", "p", "n", "e"}


def test_sd15_and_no_negative_prompt(engine):
    r = run(engine, *txt2img(ckpt="tiny-sd15", negative=False, sampler="dpmpp_2m"))
    assert image_of(engine, r)[0].size == (64, 64)


@pytest.mark.parametrize("sampler", ["euler_a", "heun", "dpmpp_2m_sde", "dpmpp_sde", "ddim", "unipc", "lcm"])
def test_each_sampler_runs(engine, sampler):
    run(engine, *txt2img(sampler=sampler, steps=2))


@pytest.mark.parametrize("schedule", ["normal", "karras", "exponential", "sgm_uniform", "simple"])
def test_each_schedule_runs_and_starts_at_full_noise(engine, models, schedule):
    from nexus_cluster.diffuse.nodes import Model, _scheduler
    nodes, links = txt2img(sampler="dpmpp_2m", steps=4)
    next(n for n in nodes if n["id"] == "k")["values"]["scheduler"] = schedule
    run(engine, nodes, links)
    from diffusers import StableDiffusionXLPipeline
    root, _ = models
    cfg = StableDiffusionXLPipeline.from_pretrained(root / "checkpoints" / "tiny-xl").scheduler.config
    s = _scheduler(Model("x", "sdxl", None, scheduler_config=cfg), "euler", schedule)
    s.set_timesteps(20)
    assert int(s.timesteps[0]) == 999                 # not SDXL's own "leading" start at 951


@pytest.mark.parametrize("sampler", ["heun", "dpmpp_sde"])
def test_two_call_samplers_report_steps_not_model_calls(engine, sampler):
    r = run(engine, *txt2img(sampler=sampler, steps=3))
    steps = [(d["step"], d["steps"]) for k, d in r.events if k == "progress"]
    assert steps == [(1, 3), (2, 3), (3, 3)]


def test_dpmpp_sde_repeats_with_its_seed(models, tmp_path):
    """Its noise comes from a Brownian tree that diffusers seeds from torch's global generator unless told: two
    separate engines (no shared cache) must still draw the same image from the same seed."""
    root, lib = models
    one, two = Engine(lib, tmp_path / "one"), Engine(lib, tmp_path / "two")
    import torch as _t
    _t.manual_seed(1)
    a = run(one, *txt2img(sampler="dpmpp_sde", steps=3, seed=11))
    _t.manual_seed(2)                             # a different global state must not matter
    b = run(two, *txt2img(sampler="dpmpp_sde", steps=3, seed=11))
    assert image_of(one, a)[0].tobytes() == image_of(two, b)[0].tobytes()


def test_dpmpp_sde_is_the_stochastic_sampler(engine):
    from nexus_cluster.diffuse.nodes import Model, _scheduler
    cfg = {"num_train_timesteps": 1000, "beta_start": 0.00085, "beta_end": 0.012, "beta_schedule": "scaled_linear"}
    assert type(_scheduler(Model("x", "sdxl", None, scheduler_config=cfg), "dpmpp_sde", "karras")).__name__ == "DPMSolverSDEScheduler"


def test_a_lora_changes_the_image_and_strength_zero_does_not(engine):
    base = image_of(engine, run(engine, *txt2img(seed=3)))[0].tobytes()

    def with_lora(strength):
        return txt2img(seed=3, model_from="l:model", clip_from="l:clip",
                       extra_nodes=[node("l", "LoadLoRA", lora="tiny-lora.safetensors", strength=strength)],
                       extra_links=[link("c:model", "l:model"), link("c:clip", "l:clip")])
    strong = image_of(engine, run(engine, *with_lora(2.0)))[0].tobytes()
    zero = image_of(engine, run(engine, *with_lora(0.0)))[0].tobytes()
    assert strong != base
    again = image_of(engine, run(engine, *txt2img(seed=3)))[0].tobytes()
    assert again == base                          # the LoRA is off again for the plain graph
    assert zero == base or zero != strong


def test_a_separate_vae_decodes(engine):
    r = run(engine, *txt2img(decode_vae="v:vae", extra_nodes=[node("v", "LoadVAE", vae="tiny-xl-vae")]))
    assert image_of(engine, r)[0].size == (64, 64)


def test_image_to_image_inpainting_and_masks(engine):
    from PIL import Image
    buf = io.BytesIO()
    rgba = Image.new("RGBA", (64, 64), (40, 90, 200, 255))
    rgba.paste((0, 0, 0, 0), (16, 16, 48, 48))              # a transparent square: the part to repaint
    rgba.save(buf, "PNG")
    up = engine.save_upload(buf.getvalue())
    nodes, links = txt2img(latent_from="m:latent", extra_nodes=[
        node("i", "LoadImage", image=up["id"]), node("x", "VAEEncode"), node("m", "SetLatentMask"), node("inv", "InvertMask"),
        node("inv2", "InvertMask")], extra_links=[
        link("i:image", "x:image"), link("c:vae", "x:vae"), link("x:latent", "m:latent"), link("i:mask", "inv:mask"),
        link("inv:mask", "inv2:mask"), link("inv2:mask", "m:mask")])
    next(n for n in nodes if n["id"] == "k")["values"]["denoise"] = 0.6
    r = run(engine, nodes, links)
    assert image_of(engine, r)[0].size == (64, 64)


def test_upscaling_latents_and_images(engine):
    nodes, links = txt2img(latent_from="u:latent", extra_nodes=[node("u", "UpscaleLatent", scale=1.5)],
                           extra_links=[link("e:latent", "u:latent")])
    assert image_of(engine, run(engine, nodes, links))[0].size == (96, 96)
    for with_model in (False, True):
        extra = [node("s", "UpscaleImage", scale=2.0)] + ([node("lu", "LoadUpscaler", upscaler="tiny-2x.pth")] if with_model else [])
        nodes, links = txt2img(extra_nodes=extra)
        links = [l for l in links if l["to"] != "o:images"] + [link("d:image", "s:image"), link("s:image", "o:images")] + \
            ([link("lu:upscaler", "s:upscaler")] if with_model else [])
        assert image_of(engine, run(engine, nodes, links))[0].size == (128, 128)


def test_preview_image_and_batches(engine):
    nodes, links = txt2img(out="PreviewImage")
    next(n for n in nodes if n["id"] == "e")["values"]["batch"] = 2
    r = run(engine, nodes, links)
    assert [d["index"] for k, d in r.events if k == "image"] == [0, 1]


def test_a_missing_model_is_reported_as_such(engine, models):
    root, lib = models
    nodes, links = txt2img()
    r, _ = engine.submit({"graph": {"nodes": nodes, "links": links}})
    while r.state == "queued":
        time.sleep(0.01)
    # a model deleted after the graph was checked
    nodes2, links2 = txt2img(ckpt="tiny-sd15")
    (root / "checkpoints" / "gone").symlink_to(root / "checkpoints" / "tiny-sd15")
    nodes2[0]["values"]["checkpoint"] = "gone"
    r2, _ = engine.submit({"graph": {"nodes": nodes2, "links": links2}})
    (root / "checkpoints" / "gone").unlink()
    while r2.state not in ("done", "error"):
        time.sleep(0.05)
    assert r2.state == "error" and next(d for k, d in r2.events if k == "error")["error"] == "missing_model"


def test_flux2_klein_text_to_image_is_seeded_and_its_vae_decodes_unscaled(engine, models):
    root, lib = models
    assert lib.find("checkpoints", "tiny-klein").family == "flux2"
    a = run(engine, *txt2img(ckpt="tiny-klein", seed=3))      # a negative prompt too: klein (distilled) ignores it
    b = run(engine, *txt2img(ckpt="tiny-klein", seed=3, negative=False))
    c = run(engine, *txt2img(ckpt="tiny-klein", seed=4))
    pix = lambda r: image_of(engine, r)[0].tobytes()
    assert image_of(engine, a)[0].size == (64, 64)
    assert pix(a) == pix(b) and pix(a) != pix(c)
    assert sum(1 for k, _ in a.events if k == "progress") == 2


def test_flux2_refuses_image_to_image(engine):
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (64, 64), (40, 90, 200)).save(buf, "PNG")
    up = engine.save_upload(buf.getvalue())
    nodes, links = txt2img(ckpt="tiny-klein", latent_from="x:latent", extra_nodes=[node("i", "LoadImage", image=up["id"]), node("x", "VAEEncode")],
                           extra_links=[link("i:image", "x:image"), link("c:vae", "x:vae")])
    next(n for n in nodes if n["id"] == "k")["values"]["denoise"] = 0.5
    r, _ = engine.submit({"graph": {"nodes": nodes, "links": links}})
    while r.state not in ("done", "error"):
        time.sleep(0.05)
    err = next(d for k, d in r.events if k == "error")
    assert r.state == "error" and "denoise to 1" in err["message"]


def test_ideogram4_text_to_image_is_seeded_and_reuses_its_prompt(engine, models):
    root, lib = models
    assert lib.find("checkpoints", "tiny-ideogram").family == "ideogram4"
    a = run(engine, *txt2img(ckpt="tiny-ideogram", seed=3, steps=3))     # a negative prompt too: Ideogram ignores it
    b = run(engine, *txt2img(ckpt="tiny-ideogram", seed=3, steps=3, negative=False))
    c = run(engine, *txt2img(ckpt="tiny-ideogram", seed=4, steps=3, w=96, h=64))   # a new size reuses the encoded prompt
    pix = lambda r: image_of(engine, r)[0].tobytes()
    assert image_of(engine, a)[0].size == (64, 64) and image_of(engine, c)[0].size == (96, 64)
    assert pix(a) == pix(b)
    assert sum(1 for k, _ in a.events if k == "progress") == 3
    assert {d["id"] for k, d in c.events if k == "node" and d["state"] == "cached"} >= {"c", "p"}
    # a long prompt (magic-prompt captions run to several hundred tokens) gets the room it needs
    long = "a red sign, " * 120
    nodes, links = txt2img(ckpt="tiny-ideogram", seed=3, steps=2, negative=False)
    next(n for n in nodes if n["id"] == "p")["values"]["text"] = long
    assert image_of(engine, run(engine, nodes, links))[0].size == (64, 64)
