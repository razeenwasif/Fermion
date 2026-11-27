"""Finding llama.cpp's tools under ~/.duet/bin/llama.cpp, whichever layout the release used."""

from pathlib import Path

from nexus_cluster.agent import models
from nexus_cluster.agent.models import find_tool, tool_argv


def _install(home: Path, *names: str) -> Path:
    base = home / ".duet" / "bin" / "llama.cpp"
    base.mkdir(parents=True)
    for n in names:
        (base / (n + (".exe" if models.WINDOWS else ""))).write_text("")
    return base


def _isolate(monkeypatch, tmp_path):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setattr(models.shutil, "which", lambda name: None)


def test_llama_server_binary(monkeypatch, tmp_path):
    _isolate(monkeypatch, tmp_path)
    base = _install(tmp_path, "llama-server", "llama", "ggml-rpc-server")
    assert tool_argv("llama-server") == [str(base / ("llama-server" + (".exe" if models.WINDOWS else "")))]
    assert tool_argv("rpc-server")[0].endswith("ggml-rpc-server" + (".exe" if models.WINDOWS else ""))


def test_llama_serve_when_there_is_no_llama_server(monkeypatch, tmp_path):
    _isolate(monkeypatch, tmp_path)
    _install(tmp_path, "llama", "ggml-rpc-server")
    argv = tool_argv("llama-server")
    assert argv is not None and argv[1] == "serve" and Path(argv[0]).stem == "llama"
    assert find_tool("llama-server").endswith(" serve")


def test_missing(monkeypatch, tmp_path):
    _isolate(monkeypatch, tmp_path)
    assert tool_argv("llama-server") is None and find_tool("rpc-server") is None


def test_unreadable_folder_is_skipped(monkeypatch, tmp_path):
    _isolate(monkeypatch, tmp_path)

    def denied(name):
        raise PermissionError("Access is denied")
    monkeypatch.setattr(models, "_look_for", denied)
    assert tool_argv("llama-server") is None
