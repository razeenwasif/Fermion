"""KV cache sizing from a GGUF header: sliding-window layers, per-layer head counts, recurrent layers."""

from nexus_cluster.agent.models import attention_layout
from nexus_cluster.models import CatalogModel
from nexus_cluster.server.inference import kv_cache_gb

GB = 2**30


def model(arch, meta, layers, heads, head_dim=128):
    groups, state = attention_layout(meta, arch, layers, heads, head_dim)
    return CatalogModel(id="m", file="m.gguf", name="m", architecture=arch, quantization="Q4_0", size_gb=1, layers=layers,
                        context_length=262144, embedding_length=heads * head_dim, kv_heads=heads, key_length=head_dim,
                        value_length=head_dim, attention=groups, state_gb=state, nodes=["forge"])


def test_gemma4_like_sliding_window_and_per_layer_heads():
    pattern = [True] * 5 + [False]                     # 5 sliding layers, then a global one
    m = model("gemma4", {"gemma4.attention.head_count_kv": [8] * 5 + [2], "gemma4.attention.sliding_window_pattern": pattern,
                         "gemma4.attention.sliding_window": 1024, "gemma4.attention.key_length": 512, "gemma4.attention.value_length": 512,
                         "gemma4.attention.key_length_swa": 256, "gemma4.attention.value_length_swa": 256}, layers=6, heads=16)
    assert sorted((g.layers, g.kv_heads, g.key_length, g.window or 0) for g in m.attention) == [(1, 2, 512, 0), (5, 8, 256, 1024)]
    ctx = 32768
    want = (5 * (1024 + 512) * 8 * 512 * 2 + 1 * ctx * 2 * 1024 * 2) / GB
    assert abs(kv_cache_gb(m, ctx) - want) < 1e-9
    assert abs(kv_cache_gb(m, 1000) - (5 * 1000 * 8 * 512 * 2 + 1000 * 2 * 1024 * 2) / GB) < 1e-9   # short: windows not full


def test_qwen35_like_only_every_fourth_layer_caches():
    m = model("qwen35", {"qwen35.full_attention_interval": 4, "qwen35.attention.head_count_kv": 4, "qwen35.attention.key_length": 256,
                         "qwen35.attention.value_length": 256, "qwen35.ssm.conv_kernel": 4, "qwen35.ssm.inner_size": 6144,
                         "qwen35.ssm.group_count": 16, "qwen35.ssm.state_size": 128, "qwen35.ssm.time_step_rank": 48}, layers=64, heads=24)
    assert [(g.layers, g.kv_heads, g.key_length, g.window) for g in m.attention] == [(16, 4, 256, None)]
    assert 0.1 < m.state_gb < 0.2                      # 48 recurrent layers' conv + SSM state
    assert abs(kv_cache_gb(m, 32768) - (16 * 32768 * 4 * 512 * 2 / GB + m.state_gb)) < 1e-9


def test_gpt_oss_alternates_and_unknown_layouts_stay_conservative():
    m = model("gpt-oss", {"gpt-oss.attention.sliding_window": 128, "gpt-oss.attention.head_count_kv": 8,
                          "gpt-oss.attention.key_length": 64, "gpt-oss.attention.value_length": 64}, layers=24, heads=64, head_dim=64)
    assert sorted((g.layers, g.window or 0) for g in m.attention) == [(12, 0), (12, 128)]
    # A window with no known pattern: every layer is charged for the full context.
    u = model("mystery", {"mystery.attention.sliding_window": 4096, "mystery.attention.head_count_kv": 8}, layers=10, heads=32)
    assert [(g.layers, g.window) for g in u.attention] == [(10, None)]
    assert abs(kv_cache_gb(u, 8192) - 10 * 8192 * 8 * 256 * 2 / GB) < 1e-9


def test_a_mixture_of_experts_reads_only_its_routed_experts():
    from nexus_cluster.agent.models import active_bytes
    GB = 2**30
    sizes = {"token_embd.weight": 1 * GB, "output.weight": 1 * GB, "blk.0.attn_q.weight": 1 * GB,
             "blk.0.ffn_up_exps.weight": 32 * GB, "blk.0.ffn_down_shexp.weight": 1 * GB}
    meta = {"x.expert_count": 128, "x.expert_used_count": 8}
    # output + attention + shared expert, the embedding is one row a token, and 8 of 128 experts
    assert active_bytes(meta, "x", sizes) == 3 * GB + 32 * GB * 8 // 128
    dense = {"token_embd.weight": 1 * GB, "blk.0.ffn_up.weight": 4 * GB}   # tied: the embedding is also the output
    assert active_bytes({}, "y", dense) == 5 * GB and active_bytes({}, "y", {}) == 0
    # some models give the expert counts per layer, 0 on their dense layers (nemotron-3.5-bolt): the routed share holds
    per_layer = {"x.expert_count": [0, 128, 128], "x.expert_used_count": [0, 8, 8]}
    assert active_bytes(per_layer, "x", sizes) == active_bytes(meta, "x", sizes)


def test_nemotron_h_like_hybrids_count_their_mamba_state():
    meta = {"general.architecture": "nemotron_h_moe", "nemotron_h_moe.attention.head_count_kv": [0, 0, 2, 0],
            "nemotron_h_moe.ssm.state_size": 128, "nemotron_h_moe.ssm.inner_size": 4096, "nemotron_h_moe.ssm.conv_kernel": 4,
            "nemotron_h_moe.ssm.group_count": 8, "nemotron_h_moe.ssm.time_step_rank": 64}
    groups, state = attention_layout(meta, "nemotron_h_moe", 4, 32, 128)
    assert [(g.layers, g.kv_heads) for g in groups] == [(1, 2)] and 0 < state < 0.1


def test_speed_comes_from_the_weights_read_per_token():
    from nexus_cluster.server.inference import DECODE_BANDWIDTH_GBS, DECODE_TOKEN_S
    tps = lambda gb: 1 / (gb / DECODE_BANDWIDTH_GBS["cuda"] + DECODE_TOKEN_S["cuda"])
    assert round(tps(4.35)) in range(145, 152)      # Qwen3-8B: 148.5 measured on forge
    assert round(tps(16.09)) in range(44, 49)       # DeepSeek-R1 32B: 46.5
    assert tps(2.40) > 3 * (800 / 11.28)            # gpt-oss: 220 measured; by the whole 11 GB file it read 71
