"""The app previews placement with a TypeScript port (src/lib/placement.ts). Same cases, same answers."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from nexus_cluster.models import JobSpec, NodeInfo
from nexus_cluster.server.placement import Reservation, place

HERE = Path(__file__).parent
NOW = 1_000_000.0


def node(id, accel, gpu, threads=16, online=True, ram=64, cpu_first=False, portable=False):
    return NodeInfo(id=id, name=id, role="worker", accent="neutral", accelerator=accel, hardware=f"{id} chip · OS",
                    gpu_memory_gb=gpu, ram_gb=ram, cpu_threads=threads, os="", agent_version="", online=online, cpu_first=cpu_first,
                    portable=portable)


FORGE, MINI, ATLAS = node("forge", "cuda", 22.5), node("mini", "appleGPU", 10.7, 12), node("atlas", "cuda", 46, 64)
PI = node("pip", "none", 0, 4)
PC, M6 = node("forge", "cuda", 24), node("atlas", "appleGPU", 10.7, 12, ram=16, cpu_first=True)
LAPTOP = node("quartz", "appleGPU", 10.7, 10, ram=16, portable=True)

# (accelerator, gpu GB, cpus[, RAM GB]), nodes, reservations {node: [(name, gb, cpus, ends_at|None[, RAM GB])]}
CASES = [
    (("any", 4, 4), [FORGE, MINI], {}),
    (("appleGPU", 14, 4), [FORGE, MINI], {}),
    (("appleGPU", 10.7, 4), [FORGE, MINI], {}),                      # exact fit
    (("cuda", 30, 4), [FORGE, MINI], {}),
    (("any", 16, 4), [FORGE, MINI], {}),
    (("any", 8, 4), [FORGE, MINI], {"forge": [("big run", 20, 4, NOW + 600)]}),
    (("cuda", 8, 4), [FORGE, MINI], {"forge": [("big run", 20, 4, NOW + 600)]}),
    (("cuda", 8, 4), [FORGE, MINI], {"forge": [("a", 10, 2, NOW + 900), ("b", 8, 2, None)]}),
    (("cuda", 8, 4), [FORGE, MINI], {"forge": [("a", 10, 2, NOW + 900), ("b", 8, 2, NOW + 300)]}),
    (("cuda", 4, 4), [node("forge", "cuda", 22.5, online=False), MINI], {}),
    (("any", 4, 4), [node("forge", "cuda", 22.5, online=False), node("mini", "appleGPU", 10.7, 12, online=False)], {}),
    (("cpu", 99, 99), [FORGE, MINI], {}),
    (("cpu", 0, 2), [FORGE, MINI, PI], {"forge": [("x", 0, 12, None)]}),
    (("cpu", 0, 13), [FORGE, MINI], {}),                              # CPU-thread limit
    (("any", 4, 20), [FORGE, MINI], {}),
    (("appleGPU", 2, 2), [FORGE], {}),                                # no Apple node at all
    (("any", 2, 2), [PI], {}),
    (("cuda", 40, 8), [FORGE, MINI, ATLAS], {}),
    (("cuda", 12, 8), [FORGE, MINI, ATLAS], {"atlas": [("serve", 39.5, 8, None)]}),
    (("any", 6, 2), [MINI, FORGE], {}),                               # ties go to CUDA regardless of order
    (("any", 22.5, 2), [FORGE, MINI], {"forge": [("t", 0.5, 1, NOW - 50)]}),   # an overdue time limit waits 0 s
    (("any", 4, 2), [FORGE, MINI], {}, "mini"),                         # pinned: only mini is considered
    (("cuda", 4, 2), [FORGE, MINI], {}, "mini"),                        # pinned to a node that can't
    (("cpu", 0, 4), [PC, M6], {}),                                      # CPU jobs go to the cpu_first node
    (("cpu", 0, 4), [M6, PC], {"forge": [("t", 8, 4, NOW + 60)]}),      # … even past a node with a known end
    (("cpu", 0, 4), [PC, M6], {"atlas": [("x", 0, 10, None)]}),         # no threads left: it goes elsewhere
    (("cpu", 0, 4), [PC, node("atlas", "appleGPU", 10.7, 12, False, 16, True)], {}),   # offline
    (("cpu", 0, 4), [PC, M6], {"forge": [("a", 0, 14, None)], "atlas": [("b", 0, 10, None)]}),   # both full: waits for the first choice
    (("cpu", 0, 4), [PC, M6], {}, "forge"),                             # a pin beats the preference
    (("cpu", 0, 4, 12), [PC, M6], {}),                                  # exactly what atlas can give
    (("cpu", 0, 4, 14), [PC, M6], {}),                                  # more than atlas can give
    (("cpu", 0, 4, 100), [PC, M6], {}),                                 # more than anything can give
    (("cpu", 0, 4, 8), [PC, M6], {"atlas": [("x", 0, 2, None, 6)]}),    # RAM other jobs hold
    (("cpu", 0, 4, 4), [PC, M6], {"atlas": [("serve", 10, 2, None)]}),  # Apple GPU memory is the same RAM
    (("appleGPU", 8, 2, 6), [M6], {}),                                  # GPU memory plus RAM, on one chip
    (("appleGPU", 4, 2), [M6], {"atlas": [("x", 0, 2, None, 9)]}),
    (("appleGPU", 10.7, 2), [M6], {}),                                  # nothing declared: only the GPU limit
    (("appleGPU", 13, 2), [node("atlas", "appleGPU", 14, 12, ram=16)], {}),   # a raised wired limit is honoured
    (("cuda", 20, 2, 60), [PC, M6], {}),                                # CUDA memory is separate from RAM
    (("cuda", 20, 2, 61), [PC, M6], {}),
    (("cpu", 0, 4), [LAPTOP, PC], {}),                                  # a laptop isn't chosen, however idle
    (("any", 4, 2), [LAPTOP, node("forge", "cuda", 24, online=False)], {}),   # … even with the desktop offline
    (("cpu", 0, 4), [LAPTOP, PC, M6], {"forge": [("a", 0, 14, None)], "atlas": [("b", 0, 10, None)]}),   # … or full
    (("cpu", 0, 4), [LAPTOP, PC, M6], {}, "quartz"),                    # pinned, it runs there
    (("cpu", 0, 4), [LAPTOP], {}),                                      # the only machine there is
]


def python_side(spec, nodes, reserved, only=None):
    r = {}
    for nid, items in reserved.items():
        for name, gb, cpus, ends, *ram in items:
            r.setdefault(nid, Reservation()).add(name, gb, cpus, ends, *ram)
    accel, gb, cpus, *ram = spec
    return place(JobSpec(name="t", command="true", accelerator=accel, gpu_memory_gb=gb, cpus=cpus,
                         memory_gb=ram[0] if ram else 0), nodes, r,
                 now=NOW, only=only).model_dump()


@pytest.mark.skipif(shutil.which("node") is None or not (HERE.parents[1] / "src/lib/placement.ts").exists(),
                    reason="needs node and the UI source")
def test_typescript_placement_matches_python():
    payload = [{"spec": {"accelerator": a, "gpu_memory_gb": g, "cpus": c, "memory_gb": m[0] if m else 0}, "nodes": [n.model_dump() for n in nodes],
                "reserved": reserved, "now": NOW, "only": rest[0] if rest else None}
               for (a, g, c, *m), nodes, reserved, *rest in CASES]
    out = subprocess.run(["node", "--experimental-strip-types", "--no-warnings", str(HERE / "placement_ts.mjs")],
                         input=json.dumps(payload), capture_output=True, text=True, check=True, cwd=HERE)
    ts = json.loads(out.stdout)
    assert len(ts) == len(CASES)
    for case, got in zip(CASES, ts):
        want = python_side(*case)
        assert got == want, f"{case[0]} on {[n.id for n in case[1]]}: TS {got} != Python {want}"
