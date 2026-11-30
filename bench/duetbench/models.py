"""Small reference models built from plain ops, so they run on CPU/CUDA/MPS and convert cleanly to Core ML.

Weights are random: latency and throughput do not depend on weight values, and this avoids downloads.
"""
from __future__ import annotations

import math

import torch
import torch.nn as nn
import torch.nn.functional as F


class EncoderLayer(nn.Module):
    def __init__(self, d: int, heads: int, ff: int):
        super().__init__()
        # Shapes are constants (not read from tensors) so tracing for Core ML has no dynamic ints.
        self.heads, self.head_dim = heads, d // heads
        self.scale = 1.0 / math.sqrt(d // heads)
        self.qkv = nn.Linear(d, 3 * d)
        self.out = nn.Linear(d, d)
        self.ln1 = nn.LayerNorm(d)
        self.ln2 = nn.LayerNorm(d)
        self.ff1 = nn.Linear(d, ff)
        self.ff2 = nn.Linear(ff, d)

    def forward(self, x):
        q, k, v = self.qkv(self.ln1(x)).unflatten(-1, (3, self.heads, self.head_dim)).permute(2, 0, 3, 1, 4)
        att = torch.softmax((q @ k.transpose(-2, -1)) * self.scale, dim=-1)
        x = x + self.out((att @ v).transpose(1, 2).flatten(2))
        return x + self.ff2(F.gelu(self.ff1(self.ln2(x))))


class MiniEncoder(nn.Module):
    """BERT-base shaped encoder (12 × 768 × 12 heads by default) over pre-embedded tokens."""

    def __init__(self, layers=12, d=768, heads=12, ff=3072):
        super().__init__()
        self.layers = nn.ModuleList(EncoderLayer(d, heads, ff) for _ in range(layers))
        self.norm = nn.LayerNorm(d)

    def forward(self, x):
        for layer in self.layers:
            x = layer(x)
        return self.norm(x).mean(dim=1)  # pooled sentence embedding


class GPTBlock(nn.Module):
    def __init__(self, d: int, heads: int):
        super().__init__()
        self.heads = heads
        self.ln1 = nn.LayerNorm(d)
        self.ln2 = nn.LayerNorm(d)
        self.qkv = nn.Linear(d, 3 * d, bias=False)
        self.proj = nn.Linear(d, d, bias=False)
        self.fc = nn.Linear(d, 4 * d, bias=False)
        self.fc2 = nn.Linear(4 * d, d, bias=False)

    def forward(self, x, cache=None):
        b, s, d = x.shape
        h = self.heads
        q, k, v = self.qkv(self.ln1(x)).reshape(b, s, 3, h, d // h).permute(2, 0, 3, 1, 4)
        if cache is not None:
            k = torch.cat([cache[0], k], dim=2)
            v = torch.cat([cache[1], v], dim=2)
        y = F.scaled_dot_product_attention(q, k, v, is_causal=cache is None and s > 1)
        x = x + self.proj(y.transpose(1, 2).reshape(b, s, d))
        x = x + self.fc2(F.gelu(self.fc(self.ln2(x))))
        return x, (k, v)


class MiniGPT(nn.Module):
    """GPT-2-small shaped decoder (12 × 768) with a KV cache, for prefill and decode timing."""

    def __init__(self, layers=12, d=768, heads=12, vocab=32000, max_len=1024):
        super().__init__()
        self.tok = nn.Embedding(vocab, d)
        self.pos = nn.Embedding(max_len, d)
        self.blocks = nn.ModuleList(GPTBlock(d, heads) for _ in range(layers))
        self.ln = nn.LayerNorm(d)
        self.head = nn.Linear(d, vocab, bias=False)

    def forward(self, idx, caches=None, start=0):
        pos = torch.arange(start, start + idx.shape[1], device=idx.device)
        x = self.tok(idx) + self.pos(pos)
        new = []
        for i, block in enumerate(self.blocks):
            x, c = block(x, None if caches is None else caches[i])
            new.append(c)
        return self.head(self.ln(x[:, -1:])), new

    @torch.no_grad()
    def generate(self, prompt, steps: int):
        logits, caches = self(prompt)
        n = prompt.shape[1]
        token = logits.argmax(-1)
        for i in range(steps - 1):
            logits, caches = self(token, caches, start=n + i)
            token = logits.argmax(-1)
        return token


def param_count(model: nn.Module) -> int:
    return sum(p.numel() for p in model.parameters())
