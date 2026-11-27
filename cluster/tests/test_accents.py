"""Node colours: the palette order, auto-assignment for nodes without one, and the UI's copy."""
import re
from pathlib import Path

import pytest

from nexus_cluster.accents import ACCENTS, NAMES, next_accent, suggest_name
from nexus_cluster.server.config import load

UI = Path(__file__).resolve().parents[2] / "src" / "lib" / "nodeAccent.ts"


def test_next_accent_skips_taken_and_wraps():
    assert next_accent([]) == "copper"
    assert next_accent(["copper", "lavender"]) == "sky"
    assert next_accent(["copper", "sky"]) == "lavender"
    assert next_accent(ACCENTS) == "copper"


def test_suggest_name():
    assert suggest_name(["forge", "mini"]) == NAMES[0]
    assert suggest_name(["forge", "mini", *NAMES]) == f"node-{len(NAMES) + 3}"


def test_config_fills_missing_accents_around_pinned_ones(tmp_path):
    cfg = tmp_path / "cluster.toml"
    cfg.write_text('[[node]]\nid = "forge"\nurl = "http://a"\naccent = "copper"\n'
                   '[[node]]\nid = "atlas"\nurl = "http://b"\n'
                   '[[node]]\nid = "mini"\nurl = "http://c"\naccent = "lavender"\n'
                   '[[node]]\nid = "vega"\nurl = "http://d"\n')
    assert [n.accent for n in load(cfg, token_file=tmp_path / "none").nodes] == ["copper", "sky", "lavender", "teal"]


def test_config_rejects_unknown_accent(tmp_path):
    cfg = tmp_path / "cluster.toml"
    cfg.write_text('[[node]]\nid = "x"\nurl = "http://a"\naccent = "chartreuse"\n')
    with pytest.raises(SystemExit, match="unknown accent"):
        load(cfg, token_file=tmp_path / "none")


@pytest.mark.skipif(not UI.exists(), reason="UI source not alongside this checkout")
def test_ui_palette_matches():
    body = re.search(r"NODE_ACCENTS[^=]*=\s*\{(.*?)\n\}(?: as const)?;", UI.read_text(), re.S).group(1)
    names = [k for k in re.findall(r"^\s*(\w+):", body, re.M) if k != "neutral"]
    assert tuple(names) == ACCENTS
