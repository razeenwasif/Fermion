"""The v1 nodes on diffusers (the Diffuse Design doc, "Onto diffusers"). Values flowing between nodes:

  MODEL, CLIP   a Model: the family's pipeline and the LoRAs applied on the way (both outputs are the same object)
  VAE           a Vae: an AutoencoderKL with its family's scaling
  CONDITIONING  the family's prompt embeddings
  LATENT        a Latent: samples in the VAE's space, or just a size (EmptyLatent), and an optional mask
  IMAGE         float [batch, height, width, 3] in 0..1, on the CPU; MASK the same without channels
  UPSCALER      a spandrel model

Each node is `fn(ctx, inputs, values) -> {output name: value}`. `ctx` reports progress and previews, and says
whether the run was cancelled.
"""
from __future__ import annotations

import hashlib
import io
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Callable

import torch

from .context import Ctx
from .errors import Cancelled, NodeError

DTYPES = {"sd15": torch.float16, "sdxl": torch.float16, "sd3": torch.bfloat16, "flux": torch.bfloat16, "flux2": torch.bfloat16,
          "ideogram4": torch.bfloat16}
LATENT_CHANNELS = {"sd15": 4, "sdxl": 4, "sd3": 16, "flux": 16, "flux2": 32, "ideogram4": 32}
FLOW_MATCHING = ("sd3", "flux", "flux2", "ideogram4")
FOLDER_ONLY = ("flux2", "ideogram4")              # loaded from their diffusers folder, not a single file
RAW_LATENTS = ("flux2", "ideogram4")              # their sampler hands back latents already in the VAE's space
IDEOGRAM_TEXT_TOKENS = 2048                       # most a prompt may have in Ideogram 4's packed sequence (as diffusers)         # their own Euler schedule; the sampler choice doesn't apply
FAMILY_NAMES = {"sd15": "SD 1.5", "sdxl": "SDXL", "sd3": "SD3", "flux": "FLUX.1", "flux2": "FLUX.2", "ideogram4": "Ideogram 4"}
PREVIEW_PX = 512
PREVIEWS = 6                                     # about this many previews a sampler run

# Latent → RGB, close enough for a preview without the VAE (the factors ComfyUI and others use).
LATENT_RGB = {
    4: [[0.3512, 0.2297, 0.3227], [0.3250, 0.4974, 0.2350], [-0.2829, 0.1762, 0.2721], [-0.2120, -0.2616, -0.7177]],
    16: [[-0.0346, 0.0244, 0.0681], [0.0034, 0.0210, 0.0687], [0.0275, -0.0668, -0.0433], [-0.0174, 0.0160, 0.0617],
         [0.0859, 0.0721, 0.0329], [0.0004, 0.0383, 0.0115], [0.0405, 0.0861, 0.0915], [-0.0236, -0.0185, -0.0259],
         [-0.0245, 0.0250, 0.1180], [0.1008, 0.0755, -0.0421], [-0.0515, 0.0201, 0.0011], [0.0428, -0.0012, -0.0036],
         [0.0817, 0.0765, 0.0749], [-0.1264, -0.0522, -0.1103], [-0.0280, -0.0881, -0.0499], [-0.1262, -0.0982, -0.0778]],
}


def device() -> torch.device:
    if torch.cuda.is_available():
        return torch.device("cuda")
    if torch.backends.mps.is_available():
        return torch.device("mps")
    return torch.device("cpu")


@dataclass
class Model:
    name: str
    family: str
    pipe: Any
    loras: tuple[tuple[str, float], ...] = ()     # (path, strength), in the order they were applied
    scheduler_config: Any = None

    def activate(self) -> Any:
        """The pipeline with exactly this Model's LoRAs active."""
        pipe = self.pipe
        if not hasattr(pipe, "load_lora_weights"):
            return pipe
        loaded: set[str] = pipe.__dict__.setdefault("_nexus_loras", set())   # adapters already in this pipeline
        names, weights = [], []
        for path, strength in self.loras:
            name = "l" + hashlib.sha1(path.encode()).hexdigest()[:10]
            if name not in loaded:
                pipe.load_lora_weights(path, adapter_name=name)
                loaded.add(name)
            names.append(name)
            weights.append(strength)
        if names:
            pipe.enable_lora()
            pipe.set_adapters(names, adapter_weights=weights)
        elif loaded:
            pipe.disable_lora()                   # the same checkpoint, used here without them
        return pipe


@dataclass
class Vae:
    family: str
    vae: Any

    # FLUX.2's and Ideogram 4's samplers hand back latents already in the VAE's own space (un-normalised with the
    # VAE's batch-norm statistics), so they're used as they are.
    @property
    def scale(self) -> float:
        return 1.0 if self.family in RAW_LATENTS else float(getattr(self.vae.config, "scaling_factor", 0.18215) or 0.18215)

    @property
    def shift(self) -> float:
        return 0.0 if self.family in RAW_LATENTS else float(getattr(self.vae.config, "shift_factor", 0.0) or 0.0)


@dataclass
class Latent:
    samples: torch.Tensor | None = None           # [batch, channels, h/8, w/8], scaled (what the UNet sees)
    size: tuple[int, int, int] | None = None      # (width, height, batch) of an EmptyLatent
    mask: torch.Tensor | None = None              # [batch, H, W] 0..1: 1 is repainted
    family: str | None = None

    def pixel_size(self, vae_scale: int = 8) -> tuple[int, int, int]:
        if self.samples is not None:
            b, _, h, w = self.samples.shape
            return w * vae_scale, h * vae_scale, b
        assert self.size is not None
        return self.size


# ── helpers ───────────────────────────────────────────────────────────────
def _exec_device(module) -> torch.device:
    """Where a module's inputs must go: with model offload (FLUX), its weights sit on the CPU until its hook moves
    them to the GPU for the forward pass, so its own .device says CPU."""
    from diffusers.utils.torch_utils import get_module_execution_device
    return get_module_execution_device(module)


def _model_path(ctx: Ctx, key: str, name: str) -> Path:
    m = ctx.library.find(key, name)
    if m is None:
        raise NodeError("missing_model", f"{name} isn't in {key} on this machine")
    return m.path


def _pipeline_classes(family: str):
    import diffusers as d
    return {
        "sd15": (d.StableDiffusionPipeline, d.StableDiffusionImg2ImgPipeline),
        "sdxl": (d.StableDiffusionXLPipeline, d.StableDiffusionXLImg2ImgPipeline),
        "sd3": (d.StableDiffusion3Pipeline, d.StableDiffusion3Img2ImgPipeline),
        "flux": (d.FluxPipeline, d.FluxImg2ImgPipeline),
        "flux2": (d.DiffusionPipeline, None),     # the class its model_index.json names (Flux2KleinPipeline…)
        "ideogram4": (d.DiffusionPipeline, None),
    }[family]


def _to_pil(images: torch.Tensor) -> list:
    from PIL import Image
    arr = (images.clamp(0, 1) * 255).round().to(torch.uint8).cpu().numpy()
    return [Image.fromarray(a) for a in arr]


def _jpeg_preview(latents: torch.Tensor) -> bytes:
    """A rough RGB view of latents, at most PREVIEW_PX on its long side."""
    from PIL import Image
    x = latents[0].float().cpu()
    if x.dim() == 2:                              # FLUX's packed latents: [tokens, 64] → can't cheaply unpack here
        return b""
    factors = torch.tensor(LATENT_RGB.get(x.shape[0], LATENT_RGB[4]))[: x.shape[0]]
    rgb = torch.einsum("chw,cr->hwr", x[: factors.shape[0]], factors)
    rgb = ((rgb + 1) / 2).clamp(0, 1)
    img = Image.fromarray((rgb.numpy() * 255).astype("uint8"))
    w, h = img.size                               # latents are 1/8 of the image: scale up, to PREVIEW_PX at most
    s = min(PREVIEW_PX / max(w, h), 8.0)
    img = img.resize((max(1, round(w * s)), max(1, round(h * s))), Image.BILINEAR)
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=80)
    return buf.getvalue()


def _scheduler(model: Model, sampler: str, schedule: str, seed: int | None = None):
    import diffusers as d
    if model.family in FLOW_MATCHING:
        return model.pipe.scheduler.__class__.from_config(model.scheduler_config)
    cls, extra = {
        "euler": (d.EulerDiscreteScheduler, {}), "euler_a": (d.EulerAncestralDiscreteScheduler, {}),
        "heun": (d.HeunDiscreteScheduler, {}), "dpmpp_2m": (d.DPMSolverMultistepScheduler, {}),
        "dpmpp_2m_sde": (d.DPMSolverMultistepScheduler, {"algorithm_type": "sde-dpmsolver++"}),
        # ComfyUI's DPM++ SDE: noise added each step, two model calls a step (needs torchsde)
        "dpmpp_sde": (d.DPMSolverSDEScheduler, {}), "ddim": (d.DDIMScheduler, {}),
        "unipc": (d.UniPCMultistepScheduler, {}), "lcm": (d.LCMScheduler, {}),
    }[sampler]
    # As ComfyUI: every schedule starts at full noise. normal, karras and exponential space from the very top
    # ("linspace"; SD and SDXL's own "leading" starts below it, which washes images out a little); simple and
    # sgm_uniform step evenly down from the top ("trailing"), which ComfyUI's two come within a timestep of.
    extra["timestep_spacing"] = "trailing" if schedule in ("simple", "sgm_uniform") else "linspace"
    if sampler == "dpmpp_sde" and seed is not None:
        extra["noise_sampler_seed"] = seed        # else its Brownian noise comes from torch's global generator
    if schedule == "karras":
        extra["use_karras_sigmas"] = True
    elif schedule == "exponential":
        extra["use_exponential_sigmas"] = True
    try:
        return cls.from_config(model.scheduler_config, **extra)
    except (TypeError, ValueError):
        return cls.from_config(model.scheduler_config)


def _ideogram4(ctx: Ctx, pipe, pos: dict, width: int, height: int, batch: int, steps: int, cfg: float, seed: int) -> torch.Tensor:
    """Ideogram 4's sampler, on the prompt TextEncode cached. diffusers' pipeline encodes its prompt inside the call,
    so for this call its encode_prompt hands back the cached features, laid out for this image's grid. The guidance
    follows Ideogram's recommended shape: cfg on every step but the last few "polish" steps, which use at most 3
    (its unconditional transformer sees no text, so there's no negative prompt). Returns latents in the VAE's space."""
    feats, n = pos["embeds"], pos["length"]

    def encode_prompt(prompt, grid_h, grid_w, max_sequence_length, device):
        f = feats.to(device)
        padded = torch.cat([f, torch.zeros(f.shape[0], grid_h * grid_w, f.shape[-1], dtype=f.dtype, device=device)], dim=1)
        return (padded, *pipe._prepare_ids([n] * f.shape[0], grid_h, grid_w, max_sequence_length, device))

    polish = max(1, round(steps * 3 / 48))
    # The noise schedule's shape from Ideogram's presets: V4_TURBO_12, V4_DEFAULT_20, V4_QUALITY_48.
    mu, std = (0.5, 1.75) if steps <= 12 else (0.0, 1.75) if steps <= 20 else (0.0, 1.5)
    schedule = [cfg] * (steps - polish) + [min(cfg, 3.0)] * polish if steps > polish else [min(cfg, 3.0)] * steps
    dev = device()
    gen = torch.Generator(device="cuda" if dev.type == "cuda" else "cpu").manual_seed(seed)
    node = ctx.node

    def on_step(p, i, t, kwargs):
        if ctx.cancelled():
            raise Cancelled()
        ctx.progress(node, i + 1, steps)
        return {}

    pipe.encode_prompt = encode_prompt
    try:
        with torch.no_grad():
            z = pipe(prompt="·", height=height, width=width, num_inference_steps=steps, guidance_scale=None,
                     guidance_schedule=schedule, mu=mu, std=std, max_sequence_length=pos["slots"], num_images_per_prompt=batch,
                     generator=gen, output_type="latent", callback_on_step_end=on_step).images
    finally:
        del pipe.encode_prompt                    # back to the class's own
    # As the pipeline's own decode does: un-normalise with the VAE's batch-norm statistics, then un-patch 2×2.
    vae = pipe.vae
    mean = vae.bn.running_mean.view(1, 1, -1).to(z.device, z.dtype)
    std = torch.sqrt(vae.bn.running_var + vae.config.batch_norm_eps).view(1, 1, -1).to(z.device, z.dtype)
    z = z * std + mean
    p = pipe.patch_size
    gh, gw = height // (pipe.vae_scale_factor * p), width // (pipe.vae_scale_factor * p)
    ch = z.shape[-1] // (p * p)
    z = z.view(z.shape[0], gh, gw, p, p, ch).permute(0, 5, 1, 3, 2, 4).contiguous()
    return z.view(z.shape[0], ch, gh * p, gw * p)


# ── nodes ─────────────────────────────────────────────────────────────────
def load_checkpoint(ctx: Ctx, inputs: dict, values: dict) -> dict:
    name = values["checkpoint"]
    path = _model_path(ctx, "checkpoints", name)
    m = ctx.library.find("checkpoints", name)
    family = m.family if m else None
    if family not in DTYPES:
        raise NodeError("invalid", f"can't tell what kind of model {name} is (SD 1.5, SDXL, SD3, FLUX, FLUX.2 or Ideogram 4)")
    if family in FOLDER_ONLY and not path.is_dir():
        raise NodeError("invalid", f"{name} loads from its diffusers folder, not one file: download the whole repo "
                                   "(such as https://huggingface.co/black-forest-labs/FLUX.2-klein-4B) into checkpoints")
    cls, _ = _pipeline_classes(family)
    dtype = DTYPES[family] if device().type == "cuda" else torch.float32
    # SD 1.5's safety checker would never run (the sampler stops at latents), so it isn't loaded.
    extra = {"safety_checker": None, "requires_safety_checker": False} if family == "sd15" else {}
    pipe = cls.from_pretrained(str(path), torch_dtype=dtype, **extra) if path.is_dir() else \
        cls.from_single_file(str(path), torch_dtype=dtype, **extra)
    quantized = any(getattr(c, "hf_quantizer", None) is not None for c in pipe.components.values())
    if quantized and device().type == "cuda":
        pipe.to(device())                         # 4-bit parts (Ideogram 4's nf4 build) already sit on the GPU, small enough to stay
    elif family in ("flux", "flux2", "ideogram4") and device().type == "cuda":
        # FLUX dev doesn't fit a 24 GB card whole, and FLUX.2 klein's text encoder is as big as its transformer:
        # parts take turns on it, so the serve's GPU memory stays near the biggest part.
        pipe.enable_model_cpu_offload()
    else:
        pipe.to(device())
    pipe.set_progress_bar_config(disable=True)
    model = Model(name, family, pipe, scheduler_config=pipe.scheduler.config)
    return {"model": model, "clip": model, "vae": Vae(family, pipe.vae)}


def load_lora(ctx: Ctx, inputs: dict, values: dict) -> dict:
    path = str(_model_path(ctx, "loras", values["lora"]))
    model: Model = inputs["model"]
    m = replace(model, loras=model.loras + ((path, float(values["strength"])),))
    return {"model": m, "clip": m}


def load_vae(ctx: Ctx, inputs: dict, values: dict) -> dict:
    from diffusers import AutoencoderKL, AutoencoderKLFlux2
    name = values["vae"]
    path = _model_path(ctx, "vaes", name)
    fam = (ctx.library.find("vaes", name).family or "sdxl")
    dtype = DTYPES.get(fam, torch.float16) if device().type == "cuda" else torch.float32
    cls = AutoencoderKLFlux2 if fam == "flux2" else AutoencoderKL
    vae = cls.from_pretrained(str(path), torch_dtype=dtype) if path.is_dir() else cls.from_single_file(str(path), torch_dtype=dtype)
    return {"vae": Vae(fam, vae.to(device()))}


def load_image(ctx: Ctx, inputs: dict, values: dict) -> dict:
    from PIL import Image
    import numpy as np
    img = Image.open(ctx.uploads / f"{values['image']}.png")
    rgba = np.asarray(img.convert("RGBA")).astype("float32") / 255
    image = torch.from_numpy(rgba[..., :3]).unsqueeze(0)
    mask = torch.from_numpy(1.0 - rgba[..., 3]).unsqueeze(0) if "A" in img.getbands() else torch.zeros(image.shape[:3])
    return {"image": image, "mask": mask}


def text_encode(ctx: Ctx, inputs: dict, values: dict) -> dict:
    model: Model = inputs["clip"]
    pipe = model.activate()
    dev = pipe._execution_device if hasattr(pipe, "_execution_device") else device()
    text = values["text"]
    with torch.no_grad():
        if model.family == "sd15":
            e, _ = pipe.encode_prompt(text, dev, 1, False)
            cond = {"embeds": e}
        elif model.family == "sdxl":
            e, _, pooled, _ = pipe.encode_prompt(prompt=text, device=dev, num_images_per_prompt=1, do_classifier_free_guidance=False)
            cond = {"embeds": e, "pooled": pooled}
        elif model.family == "sd3":
            e, _, pooled, _ = pipe.encode_prompt(prompt=text, prompt_2=None, prompt_3=None, device=dev, num_images_per_prompt=1,
                                                 do_classifier_free_guidance=False)
            cond = {"embeds": e, "pooled": pooled}
        elif model.family == "flux2":
            e, _ids = pipe.encode_prompt(prompt=text, device=dev, num_images_per_prompt=1)
            cond = {"embeds": e}
        elif model.family == "ideogram4":
            # The text's features don't depend on the image size (only the packed layout does, which the sampler
            # builds), so encode against a 1×1 grid and keep the text part. Its room is the prompt's length rounded
            # up to 128 tokens: magic-prompt captions run to several hundred, and padding only costs time.
            chat = [{"role": "user", "content": [{"type": "text", "text": text}]}]
            n = len(pipe.tokenizer(pipe.tokenizer.apply_chat_template(chat, add_generation_prompt=True, tokenize=False),
                                   add_special_tokens=False)["input_ids"])
            if n > IDEOGRAM_TEXT_TOKENS:
                raise NodeError("invalid", f"the prompt is {n} tokens; Ideogram 4 takes {IDEOGRAM_TEXT_TOKENS} at most")
            slots = max(128, -(-n // 128) * 128)
            e, _pos, _seg, _ind = pipe.encode_prompt(text, grid_h=1, grid_w=1, max_sequence_length=slots, device=dev)
            cond = {"embeds": e[:, :slots], "length": n, "slots": slots}
        else:
            e, pooled, _ids = pipe.encode_prompt(prompt=text, prompt_2=None, device=dev, num_images_per_prompt=1)
            cond = {"embeds": e, "pooled": pooled}
    return {"conditioning": {"family": model.family, **cond}}


def empty_latent(ctx: Ctx, inputs: dict, values: dict) -> dict:
    return {"latent": Latent(size=(int(values["width"]), int(values["height"]), int(values["batch"])))}


def ksampler(ctx: Ctx, inputs: dict, values: dict) -> dict:
    model: Model = inputs["model"]
    pos, neg, latent = inputs["positive"], inputs.get("negative"), inputs["latent"]
    if pos["family"] != model.family or (neg and neg["family"] != model.family):
        raise NodeError("invalid", f"the prompt was encoded for {pos['family']}, but the model is {model.family}")
    pipe = model.activate()
    vae_scale = getattr(pipe, "vae_scale_factor", 8)
    width, height, batch = latent.pixel_size(vae_scale)
    steps, cfg, denoise = int(values["steps"]), float(values["cfg"]), float(values["denoise"])
    dev = device()
    gen = torch.Generator(device="cuda" if dev.type == "cuda" else "cpu").manual_seed(int(values["seed"]))
    img2img = latent.samples is not None and denoise < 1.0
    if model.family in RAW_LATENTS and (img2img or latent.mask is not None):
        raise NodeError("invalid", f"{FAMILY_NAMES[model.family]} starts from an empty latent here: set denoise to 1 and leave out the mask")
    if model.family == "ideogram4":
        return {"latent": Latent(samples=_ideogram4(ctx, pipe, pos, width, height, batch, steps, cfg, int(values["seed"])), family="ideogram4")}
    if img2img:
        _, cls2 = _pipeline_classes(model.family)
        pipe = cls2.from_pipe(pipe)
        pipe.set_progress_bar_config(disable=True)
    pipe.scheduler = _scheduler(model, values["sampler"], values["scheduler"], int(values["seed"]))

    def rep(t: torch.Tensor) -> torch.Tensor:
        return t.repeat(batch, *([1] * (t.dim() - 1))) if t.shape[0] != batch else t

    kw: dict[str, Any] = {"num_inference_steps": steps, "guidance_scale": cfg, "generator": gen, "output_type": "latent",
                          "prompt_embeds": rep(pos["embeds"])}
    if model.family in ("sdxl", "sd3", "flux"):
        kw["pooled_prompt_embeds"] = rep(pos["pooled"])
    if model.family == "flux2":                   # a distilled model (klein) ignores the negative prompt
        if neg is not None and not getattr(pipe.config, "is_distilled", False):
            kw["negative_prompt_embeds"] = rep(neg["embeds"])
    elif model.family != "flux":
        if neg is None:                           # no negative prompt: the empty prompt, as diffusers does
            neg = text_encode(ctx, {"clip": model}, {"text": ""})["conditioning"]
        kw["negative_prompt_embeds"] = rep(neg["embeds"])
        if model.family in ("sdxl", "sd3"):
            kw["negative_pooled_prompt_embeds"] = rep(neg["pooled"])
    if img2img:
        kw["image"] = latent.samples.to(dev, pipe.dtype if hasattr(pipe, "dtype") else None)
        kw["strength"] = denoise
    else:
        kw["width"], kw["height"] = width, height
    original = latent.samples
    mask = latent.mask
    every = max(1, steps // PREVIEWS)
    node = ctx.node
    total = max(1, int(steps * denoise)) if img2img else steps
    # Heun and DPM++ SDE call the model twice a step, and the callback each time: progress counts steps.
    order = max(1, int(getattr(pipe.scheduler, "order", 1)))

    def on_step(p, i, t, kwargs):
        if ctx.cancelled():
            raise Cancelled()
        lat = kwargs["latents"]
        if mask is not None and original is not None:   # SetLatentMask: keep the unmasked area as it was, noised to this step
            m = torch.nn.functional.interpolate(mask[:, None].to(lat.device, lat.dtype), size=lat.shape[-2:], mode="bilinear")
            noise = torch.randn(original.shape, generator=torch.Generator().manual_seed(int(values["seed"]) + i)).to(lat.device, lat.dtype)
            ts = p.scheduler.timesteps
            nxt = ts[min(i + 1, len(ts) - 1)] if i + 1 < len(ts) else None
            keep = p.scheduler.add_noise(original.to(lat.device, lat.dtype), noise, nxt.reshape(1)) if nxt is not None else original.to(lat.device, lat.dtype)
            lat = m * lat + (1 - m) * keep
            kwargs["latents"] = lat
        step = min(total, -(-(i + 1) // order))
        if (i + 1) % order and step < total:
            return {"latents": lat} if mask is not None and original is not None else {}   # mid-step
        ctx.progress(node, step, total)
        if step % every == 0 or step == total:
            jpeg = _jpeg_preview(lat)
            if jpeg:
                ctx.preview(node, step, jpeg)
        return {"latents": lat} if mask is not None and original is not None else {}

    kw["callback_on_step_end"] = on_step
    kw["callback_on_step_end_tensor_inputs"] = ["latents"]
    with torch.no_grad():
        out = pipe(**kw).images
    if model.family == "flux":
        out = pipe._unpack_latents(out, height, width, vae_scale)
    return {"latent": Latent(samples=out, family=model.family)}


def vae_decode(ctx: Ctx, inputs: dict, values: dict) -> dict:
    v: Vae = inputs["vae"]
    latent: Latent = inputs["latent"]
    if latent.samples is None:
        raise NodeError("invalid", "this latent is empty: sample it before decoding")
    vae = v.vae
    x = latent.samples / v.scale + v.shift
    upcast = getattr(vae.config, "force_upcast", False) and vae.dtype == torch.float16   # SDXL's VAE overflows in fp16
    if upcast:
        vae = vae.to(torch.float32)
    with torch.no_grad():
        img = vae.decode(x.to(_exec_device(vae), vae.dtype)).sample
    if upcast:
        v.vae.to(torch.float16)
    img = (img.float() / 2 + 0.5).clamp(0, 1).permute(0, 2, 3, 1).cpu()
    return {"image": img}


def vae_encode(ctx: Ctx, inputs: dict, values: dict) -> dict:
    v: Vae = inputs["vae"]
    image: torch.Tensor = inputs["image"]
    vae = v.vae
    upcast = getattr(vae.config, "force_upcast", False) and vae.dtype == torch.float16
    if upcast:
        vae = vae.to(torch.float32)
    x = (image.permute(0, 3, 1, 2) * 2 - 1).to(_exec_device(vae), vae.dtype)
    with torch.no_grad():
        lat = vae.encode(x).latent_dist.mode()
    if upcast:
        v.vae.to(torch.float16)
    return {"latent": Latent(samples=((lat - v.shift) * v.scale).to(torch.float16 if upcast else lat.dtype), family=v.family)}


def set_latent_mask(ctx: Ctx, inputs: dict, values: dict) -> dict:
    latent: Latent = inputs["latent"]
    return {"latent": replace(latent, mask=inputs["mask"])}


def upscale_latent(ctx: Ctx, inputs: dict, values: dict) -> dict:
    latent: Latent = inputs["latent"]
    s = float(values["scale"])
    if latent.samples is None:
        w, h, b = latent.size
        return {"latent": Latent(size=(round(w * s / 8) * 8, round(h * s / 8) * 8, b), mask=latent.mask)}
    x = latent.samples
    up = torch.nn.functional.interpolate(x.float(), size=(round(x.shape[2] * s), round(x.shape[3] * s)), mode="nearest-exact")
    return {"latent": Latent(samples=up.to(x.dtype), mask=latent.mask, family=latent.family)}


def load_upscaler(ctx: Ctx, inputs: dict, values: dict) -> dict:
    from spandrel import ModelLoader
    path = _model_path(ctx, "upscalers", values["upscaler"])
    desc = ModelLoader().load_from_file(str(path))
    desc.to(device()).eval()
    return {"upscaler": desc}


def upscale_image(ctx: Ctx, inputs: dict, values: dict) -> dict:
    from PIL import Image
    import numpy as np
    image: torch.Tensor = inputs["image"]
    s = float(values["scale"])
    _, h, w, _ = image.shape
    target = (round(w * s), round(h * s))
    up = inputs.get("upscaler")
    if up is not None:
        with torch.no_grad():
            x = image.permute(0, 3, 1, 2).to(device(), torch.float32)
            image = up(x).clamp(0, 1).permute(0, 2, 3, 1).float().cpu()
    out = []
    for pil in _to_pil(image):                    # to exactly the asked scale (a model's own is fixed, often 4×)
        out.append(np.asarray(pil.resize(target, Image.LANCZOS)).astype("float32") / 255)
    return {"image": torch.from_numpy(np.stack(out))}


def invert_mask(ctx: Ctx, inputs: dict, values: dict) -> dict:
    return {"mask": 1.0 - inputs["mask"]}


def save_image(ctx: Ctx, inputs: dict, values: dict) -> dict:
    saved = ctx.save(ctx.node, _to_pil(inputs["images"]), values.get("prefix", "image"))
    return {"_images": saved}


def preview_image(ctx: Ctx, inputs: dict, values: dict) -> dict:
    saved = ctx.save(ctx.node, _to_pil(inputs["images"]), "preview")
    return {"_images": saved}


NODES: dict[str, Callable[[Ctx, dict, dict], dict]] = {
    "LoadCheckpoint": load_checkpoint, "LoadLoRA": load_lora, "LoadVAE": load_vae, "LoadImage": load_image,
    "TextEncode": text_encode, "EmptyLatent": empty_latent, "KSampler": ksampler, "VAEDecode": vae_decode,
    "VAEEncode": vae_encode, "SetLatentMask": set_latent_mask, "UpscaleLatent": upscale_latent,
    "LoadUpscaler": load_upscaler, "UpscaleImage": upscale_image, "InvertMask": invert_mask,
    "PreviewImage": preview_image, "SaveImage": save_image,
}
