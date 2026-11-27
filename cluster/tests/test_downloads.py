"""Model downloads survive a server that closes the connection early (as Hugging Face's CDN can)."""

import http.server
import threading
import time

from nexus_cluster.agent import models as agent_models
from nexus_cluster.agent.models import ModelLibrary
from nexus_cluster.models import ModelDownload

BODY = b"GGUF" + bytes(range(256)) * 400          # ~100 KB


def serve(cut_after: int | None, cuts: int):
    """A server that sends at most `cut_after` bytes on each of its first `cuts` responses, then everything."""
    state = {"cuts": cuts, "ranges": []}

    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            start = 0
            if rng := self.headers.get("Range"):
                start = int(rng.split("=")[1].split("-")[0])
                state["ranges"].append(start)
            body = BODY[start:]
            self.send_response(206 if start else 200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            if state["cuts"] > 0 and cut_after is not None:
                state["cuts"] -= 1
                self.wfile.write(body[:cut_after])
                self.wfile.flush()
                self.close_connection = True
                return
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, state


def fetch(tmp_path, srv, monkeypatch):
    monkeypatch.setattr(agent_models.time, "sleep", lambda s: None)
    lib = ModelLibrary(tmp_path)
    d = ModelDownload(file="m.gguf", url=f"http://127.0.0.1:{srv.server_address[1]}/m.gguf", state="downloading", started_at=time.time())
    lib._fetch(d, None)
    return d


def test_an_early_close_is_resumed_not_called_done(tmp_path, monkeypatch):
    srv, state = serve(cut_after=30_000, cuts=2)
    d = fetch(tmp_path, srv, monkeypatch)
    srv.shutdown()
    assert d.state == "done", d.error
    assert (tmp_path / "m.gguf").read_bytes() == BODY
    assert state["ranges"] == [30_000, 60_000]          # resumed twice from where it stopped


def test_a_download_that_never_completes_fails_and_keeps_its_part(tmp_path, monkeypatch):
    monkeypatch.setattr(agent_models, "DOWNLOAD_ATTEMPTS", 3)
    srv, _ = serve(cut_after=1_000, cuts=99)
    d = fetch(tmp_path, srv, monkeypatch)
    srv.shutdown()
    assert d.state == "failed" and "stopped at" in d.error
    assert not (tmp_path / "m.gguf").exists() and (tmp_path / "m.gguf.part").stat().st_size == 3_000


def test_a_checksum_mismatch_is_not_kept(tmp_path, monkeypatch):
    import hashlib
    srv, _ = serve(cut_after=None, cuts=0)
    monkeypatch.setattr(agent_models.time, "sleep", lambda s: None)
    lib = ModelLibrary(tmp_path)
    url = f"http://127.0.0.1:{srv.server_address[1]}/blob"
    good = ModelDownload(file="good.gguf", url=url, state="downloading", started_at=time.time())
    lib._fetch(good, None, hashlib.sha256(BODY).hexdigest())
    bad = ModelDownload(file="bad.gguf", url=url, state="downloading", started_at=time.time())
    lib._fetch(bad, None, "0" * 64)
    srv.shutdown()
    assert good.state == "done" and (tmp_path / "good.gguf").read_bytes() == BODY
    assert bad.state == "failed" and "checksum" in bad.error and not list(tmp_path.glob("bad.gguf*"))


def test_ollama_names_resolve_to_the_model_layer(monkeypatch):
    import io
    import json as _json
    import urllib.error
    from nexus_cluster.agent import ollama
    assert ollama.parse("qwen3:8b") == ("library", "qwen3", "8b")
    assert ollama.parse("ollama:qwen3") == ("library", "qwen3", "latest")
    assert ollama.parse("https://ollama.com/library/gemma3:27b") == ("library", "gemma3", "27b")
    assert ollama.parse("someone/tuned:q4") == ("someone", "tuned", "q4")
    for bad in ("", "Qwen 3", "a/b/c:d", "../x"):
        try:
            ollama.parse(bad)
            raise AssertionError(bad)
        except ValueError:
            pass
    manifest = {"layers": [{"mediaType": "application/vnd.ollama.image.template", "digest": "sha256:aa", "size": 10},
                           {"mediaType": ollama.MODEL_LAYER, "digest": "sha256:" + "b" * 64, "size": 123}]}
    seen = []

    def urlopen(req, timeout=None):
        seen.append(req)
        if req.full_url.endswith("/nope"):
            raise urllib.error.HTTPError(req.full_url, 404, "not found", {}, None)
        return io.BytesIO(_json.dumps(manifest).encode())
    monkeypatch.setattr(ollama.urllib.request, "urlopen", urlopen)
    m = ollama.resolve("qwen3:8b")
    assert seen[0].full_url == f"{ollama.REGISTRY}/library/qwen3/manifests/8b" and seen[0].get_header("Accept") == ollama.MANIFEST
    assert (m.file, m.sha256, m.size) == ("qwen3-8b.gguf", "b" * 64, 123)
    assert m.url == f"{ollama.REGISTRY}/library/qwen3/blobs/sha256:{'b' * 64}"
    assert ollama.resolve("someone/tuned:q4").file == "someone-tuned-q4.gguf"
    try:
        ollama.resolve("qwen3:nope")
        raise AssertionError("no 404")
    except ValueError as e:
        assert "Ollama has no qwen3:nope" in str(e)


def test_image_models_go_to_their_folder(tmp_path, monkeypatch):
    srv, _ = serve(cut_after=None, cuts=0)
    monkeypatch.setattr(agent_models.time, "sleep", lambda s: None)
    lib = ModelLibrary(tmp_path)
    url = f"http://127.0.0.1:{srv.server_address[1]}/sd_xl_base_1.0.safetensors"
    try:
        lib.download(url, into="checkpoints")
        raise AssertionError("http accepted")
    except ValueError as e:
        assert "https" in str(e)
    for bad in ("https://x/model.gguf", "https://x/notes.txt"):
        try:
            lib.download(bad, into="checkpoints")
            raise AssertionError(bad)
        except ValueError as e:
            assert "image model file" in str(e)
    try:
        lib.download("https://x/a.safetensors", into="elsewhere")
        raise AssertionError("bad folder")
    except ValueError as e:
        assert "into must be" in str(e)
    d = ModelDownload(file="sd_xl_base_1.0.safetensors", url=url, state="downloading", started_at=time.time())
    lib._fetch(d, None, None, tmp_path / "checkpoints")          # not a GGUF, and that's fine here
    srv.shutdown()
    assert d.state == "done", d.error
    assert (tmp_path / "checkpoints" / "sd_xl_base_1.0.safetensors").read_bytes() == BODY


def test_deleting_models(tmp_path):
    lib = ModelLibrary(tmp_path)
    (tmp_path / "one.gguf").write_bytes(b"GGUF")
    for i in (1, 2):
        (tmp_path / f"big-0000{i}-of-00002.gguf").write_bytes(b"GGUF")
    (tmp_path / "checkpoints").mkdir()
    (tmp_path / "checkpoints" / "sdxl.safetensors").write_bytes(b"x")
    (tmp_path / "vae" / "tiny-vae").mkdir(parents=True)
    (tmp_path / "vae" / "tiny-vae" / "config.json").write_text("{}")
    assert lib.delete("one.gguf") == ["one.gguf"] and not (tmp_path / "one.gguf").exists()
    assert lib.delete("big-00001-of-00002.gguf") == ["big-00001-of-00002.gguf", "big-00002-of-00002.gguf"]
    assert lib.delete("sdxl.safetensors", into="checkpoints") == ["sdxl.safetensors"]
    assert lib.delete("tiny-vae", into="vaes") == ["tiny-vae"] and not (tmp_path / "vae" / "tiny-vae").exists()
    for bad, into in (("../x.gguf", None), ("nope.gguf", None), ("notes.txt", None), ("gone.safetensors", "loras"), ("a.safetensors", "elsewhere")):
        try:
            lib.delete(bad, into)
            raise AssertionError(bad)
        except ValueError:
            pass


def test_a_whole_hugging_face_repo_lands_as_one_diffusers_folder(tmp_path, monkeypatch):
    """A diffusers pipeline: model_index.json and the folders it names, renamed into checkpoints/ once all are in;
    the top-level single-file copy, sample images and fp16 variants stay behind."""
    import json as _json
    files = {"model_index.json": _json.dumps({"_class_name": "Flux2KleinPipeline", "is_distilled": True,
                                              "transformer": ["diffusers", "Flux2Transformer2DModel"], "vae": ["diffusers", "AutoencoderKLFlux2"]}).encode(),
             "transformer/config.json": b"{}", "transformer/diffusion_pytorch_model.safetensors": b"T" * 5000,
             "transformer/diffusion_pytorch_model.fp16.safetensors": b"t" * 10, "vae/config.json": b"{}",
             "vae/diffusion_pytorch_model.safetensors": b"V" * 300, "vae/diffusion_pytorch_model.bin": b"v" * 10,
             "flux-2-klein-4b.safetensors": b"S" * 10, "sample.jpg": b"j", "README.md": b"r"}
    seen = []

    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append(self.path)
            if self.path.startswith("/api/models/acme/klein/tree/main"):
                body = _json.dumps([{"type": "file", "path": p, "size": len(b)} for p, b in files.items()]).encode()
            elif self.path.startswith("/acme/klein/resolve/main/"):
                body = files[self.path.split("/resolve/main/", 1)[1]]
            else:
                self.send_response(404); self.end_headers(); return
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    real = agent_models.urllib.request.Request
    monkeypatch.setattr(agent_models.urllib.request, "Request", lambda url, **kw: real(url.replace("https://huggingface.co", base), **kw))
    monkeypatch.setattr(agent_models, "HF_TOKEN_FILE", tmp_path / "no-token")
    lib = ModelLibrary(tmp_path)
    d = lib.download("https://huggingface.co/acme/klein", into="checkpoints")
    for _ in range(200):
        if d.state != "downloading":
            break
        time.sleep(0.02)
    srv.shutdown()
    assert d.state == "done", d.error
    out = tmp_path / "checkpoints" / "klein"
    assert sorted(str(p.relative_to(out)) for p in out.rglob("*") if p.is_file()) == [
        "model_index.json", "transformer/config.json", "transformer/diffusion_pytorch_model.safetensors",
        "vae/config.json", "vae/diffusion_pytorch_model.safetensors"]
    assert not (tmp_path / "checkpoints" / "klein.part").exists()
    assert d.done_gb == d.total_gb
    try:
        lib.download("https://huggingface.co/acme/klein", into="loras")
        raise AssertionError("a repo went into loras")
    except ValueError as e:
        assert "checkpoints" in str(e)
