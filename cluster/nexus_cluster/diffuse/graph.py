"""A run's graph: parsed, checked against the catalogue before it's queued, and planned (only what the output nodes
need, in dependency order). Each node gets a cache key from its type, its values and its inputs' keys, so an
unchanged node anywhere upstream of a change is reused. No PyTorch here."""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

CATALOGUE = json.loads((Path(__file__).parent / "catalogue.json").read_text())
NODE_TYPES = {n["type"]: n for n in CATALOGUE["nodes"]}
OUTPUT_TYPES = {"SaveImage", "PreviewImage"}
MAX_NODES = 500


class GraphError(ValueError):
    """The graph can't run: `nodes` maps node ids to what is wrong with each ("" for the graph as a whole)."""

    def __init__(self, nodes: dict[str, str]) -> None:
        super().__init__("; ".join(f"{k or 'graph'}: {v}" for k, v in nodes.items()))
        self.nodes = nodes


@dataclass
class Node:
    id: str
    type: str
    values: dict[str, Any]                        # value inputs, with defaults filled in
    links: dict[str, tuple[str, str]] = field(default_factory=dict)   # input name → (node id, output name)
    key: str = ""                                 # cache key


@dataclass
class Plan:
    nodes: dict[str, Node]
    order: list[str]                              # what runs, dependencies first
    outputs: list[str]


def _port(s: Any) -> tuple[str, str]:
    if not isinstance(s, str) or s.count(":") != 1:
        raise ValueError(f"{s!r} isn't a port: write node:name")
    node, name = s.split(":")
    if not node or not name:
        raise ValueError(f"{s!r} isn't a port: write node:name")
    return node, name


def _check_value(spec: dict, v: Any, choices: Callable[[str], list[str] | None], uploads: Callable[[str], bool]) -> str | None:
    kind = spec.get("kind")
    if kind in ("int", "seed"):
        if isinstance(v, bool) or not isinstance(v, int):
            return f"{spec['name']} must be a whole number"
        if kind == "seed" and not 0 <= v < 2**64:
            return "seed must be between 0 and 2^64 - 1"
    elif kind == "float":
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            return f"{spec['name']} must be a number"
    elif kind == "text":
        if not isinstance(v, str):
            return f"{spec['name']} must be text"
    elif kind == "choice":
        options = choices(spec["from"])
        if not isinstance(v, str) or (options is not None and v not in options):
            return f"{v!r} isn't one of the {spec['from']}" if options else f"there are no {spec['from']} to choose from"
    elif kind == "upload":
        if not isinstance(v, str) or not uploads(v):
            return "that upload isn't here (uploads are kept 24 hours)"
    if kind in ("int", "float") and isinstance(v, (int, float)):
        if "min" in spec and v < spec["min"] or "max" in spec and v > spec["max"]:
            return f"{spec['name']} must be between {spec['min']} and {spec['max']}"
    # Whole steps, such as image sizes in multiples of 8 (the VAE's scale): caught here, not when the sampler fails.
    step = spec.get("step")
    if kind == "int" and isinstance(v, int) and isinstance(step, int) and step > 1 and (v - spec.get("min", 0)) % step:
        lo = v - (v - spec.get("min", 0)) % step
        return f"{spec['name']} must be a multiple of {step}: {lo} or {lo + step}, not {v}"
    return None


def parse(body: Any, choices: Callable[[str], list[str] | None] = lambda _: None,
          uploads: Callable[[str], bool] = lambda _: True, families: Callable[[str, str], str | None] = lambda k, n: None) -> Plan:
    """Check a POST /runs body and plan it. Raises GraphError with a message per node."""
    g = body.get("graph") if isinstance(body, dict) else None
    if not isinstance(g, dict) or not isinstance(g.get("nodes"), list) or not isinstance(g.get("links", []), list):
        raise GraphError({"": "the body must be {graph: {nodes: [...], links: [...]}}"})
    if len(g["nodes"]) > MAX_NODES:
        raise GraphError({"": f"at most {MAX_NODES} nodes"})
    errors: dict[str, str] = {}
    nodes: dict[str, Node] = {}
    for raw in g["nodes"]:
        nid = str(raw.get("id", "")) if isinstance(raw, dict) else ""
        if not nid:
            errors[""] = "every node needs an id"
            continue
        if nid in nodes:
            errors[nid] = "two nodes have this id"
            continue
        t = raw.get("type")
        if t not in NODE_TYPES:
            errors[nid] = f"there is no node type {t!r}"
            continue
        values = raw.get("values") or {}
        if not isinstance(values, dict):
            errors[nid] = "values must be an object"
            continue
        nodes[nid] = Node(nid, t, dict(values))

    for link in g.get("links", []):
        try:
            (fn, fp), (tn, tp) = _port(link.get("from")), _port(link.get("to"))
        except (ValueError, AttributeError) as e:
            errors[""] = str(e)
            continue
        if fn not in nodes or tn not in nodes:
            errors[tn if tn in nodes else fn if fn in nodes else ""] = f"a link names a node that isn't in the graph ({fn if fn not in nodes else tn})"
            continue
        out = next((o for o in NODE_TYPES[nodes[fn].type]["outputs"] if o["name"] == fp), None)
        inp = next((i for i in NODE_TYPES[nodes[tn].type]["inputs"] if i["name"] == tp), None)
        if out is None:
            errors[fn] = f"{nodes[fn].type} has no output {fp!r}"
        elif inp is None or "type" not in inp:
            errors[tn] = f"{nodes[tn].type} has no input {tp!r} to link to"
        elif out["type"] != inp["type"]:
            errors[tn] = f"{tp} takes {inp['type']}, but {fn}:{fp} is {out['type']}"
        elif tp in nodes[tn].links:
            errors[tn] = f"{tp} has two links into it"
        else:
            nodes[tn].links[tp] = (fn, fp)

    for n in nodes.values():
        if n.id in errors:
            continue
        for spec in NODE_TYPES[n.type]["inputs"]:
            name = spec["name"]
            if "type" in spec:
                if name not in n.links and not spec.get("optional"):
                    errors[n.id] = f"{name} isn't linked to anything"
                    break
                continue
            if name not in n.values:
                if "default" in spec:
                    n.values[name] = spec["default"]
                elif spec.get("kind") == "seed":
                    n.values[name] = 0
                elif spec.get("kind") == "choice":
                    errors[n.id] = f"choose a {name}"
                    break
                else:
                    errors[n.id] = f"{name} has no value"
                    break
            problem = _check_value(spec, n.values[name], choices, uploads)
            if problem:
                errors[n.id] = problem
                break
        unknown = set(n.values) - {s["name"] for s in NODE_TYPES[n.type]["inputs"] if "type" not in s}
        if unknown and n.id not in errors:
            errors[n.id] = f"{n.type} has no setting {sorted(unknown)[0]!r}"

    # no cycles anywhere
    state: dict[str, int] = {}

    def visit(nid: str, path: list[str]) -> None:
        state[nid] = 1
        for src, _ in nodes[nid].links.values():
            if state.get(src) == 1:
                errors[src] = "this node is part of a cycle: " + " → ".join(path[path.index(src):] + [src]) if src in path else "a cycle"
            elif state.get(src) is None:
                visit(src, path + [src])
        state[nid] = 2

    for nid in nodes:
        if nid not in state:
            visit(nid, [nid])

    outputs = [n.id for n in nodes.values() if n.type in OUTPUT_TYPES]
    if not outputs:
        errors.setdefault("", "nothing to run: add a Save Image or Preview Image node")
    _check_families(nodes, families, errors)
    if errors:
        raise GraphError(errors)

    order: list[str] = []
    seen: set[str] = set()

    def need(nid: str) -> None:
        if nid in seen:
            return
        seen.add(nid)
        for src, _ in nodes[nid].links.values():
            need(src)
        order.append(nid)

    for o in outputs:
        need(o)
    for nid in order:
        n = nodes[nid]
        ins = sorted((name, nodes[src].key, port) for name, (src, port) in n.links.items())
        n.key = hashlib.sha256(json.dumps([n.type, n.values, ins], sort_keys=True, default=str).encode()).hexdigest()[:24]
    return Plan(nodes, order, outputs)


def _origin(nodes: dict[str, Node], nid: str, want: str) -> Node | None:
    """The loader a MODEL/CLIP/VAE input comes from, through any LoRAs."""
    n = nodes.get(nid)
    while n is not None:
        if n.type in ("LoadCheckpoint", "LoadVAE"):
            return n
        if n.type != "LoadLoRA" or want not in n.links:
            return None
        n = nodes.get(n.links[want][0])
    return None


def _check_families(nodes: dict[str, Node], families: Callable[[str, str], str | None], errors: dict[str, str]) -> None:
    """A link between model families, such as an SDXL LoRA on a FLUX model, is invalid."""
    for n in nodes.values():
        if n.id in errors:
            continue
        if n.type == "LoadLoRA" and "model" in n.links and isinstance(n.values.get("lora"), str):
            ckpt = _origin(nodes, n.links["model"][0], "model")
            base = families("checkpoints", ckpt.values.get("checkpoint", "")) if ckpt else None
            mine = families("loras", n.values["lora"])
            if base and mine and base != mine:
                errors[n.id] = f"{n.values['lora']} is a {mine} LoRA, but the model is {base}"
        if n.type == "VAEDecode" and "vae" in n.links and "latent" in n.links:
            vae = _origin(nodes, n.links["vae"][0], "vae")
            sampler = nodes.get(n.links["latent"][0])
            if vae and sampler and sampler.type == "KSampler" and "model" in sampler.links:
                ckpt = _origin(nodes, sampler.links["model"][0], "model")
                a = (families("checkpoints", vae.values.get("checkpoint", "")) if vae.type == "LoadCheckpoint"
                     else families("vaes", vae.values.get("vae", "")))
                b = families("checkpoints", ckpt.values.get("checkpoint", "")) if ckpt else None
                latent_channels = {"sd15": 4, "sdxl": 4, "sd3": 16, "flux": 16, "flux2": 32, "ideogram4": 32}   # Ideogram 4 decodes with FLUX.2's VAE
                if a and b and latent_channels.get(a) != latent_channels.get(b):
                    errors[n.id] = f"this {a} VAE can't decode {b} latents"
