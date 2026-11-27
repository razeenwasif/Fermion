"""Ideogram 4's magic prompt (server/magic_prompt.py): plain prompts for an Ideogram 4 checkpoint are expanded into
JSON captions on their way through /img/v1/runs, by Ideogram's hosted API or else the model served on the cluster."""
import json

import httpx
import pytest

from nexus_cluster.server.magic_prompt import aspect_ratio, parse_caption, system_messages, tidy
from test_images import running_job, stack

CAPTION = {"aspect_ratio": "4:3", "compositional_deconstruction": {"elements": [{"desc": "a fox", "bbox": [1, 2, 3, 4], "type": "obj"}],
                                                                   "background": "a lane"},
           "style_description": {"medium": "photograph", "photo": "35mm", "lighting": "dusk", "aesthetics": "warm"},
           "high_level_description": "A fox in a lane."}


def graph(ckpt="ideogram-4-nf4-diffusers", text="a fox reading a newspaper", w=1024, h=768):
    return {"graph": {"nodes": [
        {"id": "1", "type": "LoadCheckpoint", "values": {"checkpoint": ckpt}},
        {"id": "L", "type": "LoadLoRA", "values": {"lora": "x.safetensors", "strength": 1}},
        {"id": "2", "type": "TextEncode", "values": {"text": text}},
        {"id": "4", "type": "EmptyLatent", "values": {"width": w, "height": h, "batch": 1}},
        {"id": "5", "type": "KSampler", "values": {"seed": 1, "steps": 20, "cfg": 7, "sampler": "euler", "scheduler": "normal", "denoise": 1}}],
        "links": [{"from": "1:model", "to": "L:model"}, {"from": "1:clip", "to": "L:clip"}, {"from": "L:clip", "to": "2:clip"},
                  {"from": "L:model", "to": "5:model"}, {"from": "2:conditioning", "to": "5:positive"}, {"from": "4:latent", "to": "5:latent"}]}}


class World:
    """Stand-ins for the image server, Ideogram's API and the cluster's llama-server."""
    def __init__(self, llm_answers=None, ideogram_status=200):
        self.seen, self.runs, self.llm_answers, self.ideogram_status = [], [], list(llm_answers or []), ideogram_status

    def __call__(self, req: httpx.Request) -> httpx.Response:
        self.seen.append(req)
        url = str(req.url)
        if url.endswith("/img/v1/models"):
            return httpx.Response(200, json={"checkpoints": [{"name": "ideogram-4-nf4-diffusers", "family": "ideogram4"},
                                                             {"name": "sd_xl_base_1.0.safetensors", "family": "sdxl"}]})
        if url.endswith("/img/v1/runs"):
            self.runs.append(json.loads(req.content))
            return httpx.Response(200, json={"run": "r1", "position": 0})
        if url.startswith("https://api.ideogram.ai/"):
            if self.ideogram_status != 200:
                return httpx.Response(self.ideogram_status, json={"error": "nope"})
            return httpx.Response(200, json={"aspect_ratio": "4x3", "json_prompt": CAPTION})
        if url.endswith("/chat/completions"):
            return httpx.Response(200, json={"choices": [{"message": {"content": self.llm_answers.pop(0)}}]})
        return httpx.Response(404)


@pytest.fixture
def world(tmp_path, monkeypatch):
    def make(key: str | None = "id-key", served=True, **kw):
        app, client, auth = stack(tmp_path)
        running_job(app)
        w = World(**kw)
        app.state.gateway.client = httpx.AsyncClient(transport=httpx.MockTransport(w))
        magic = app.state.images.magic
        magic.key_file = tmp_path / "ideogram-key"
        if key:
            magic.key_file.write_text(key)
        monkeypatch.setattr(app.state.gateway, "local", lambda: ("gpt-oss-20b", "http://forge.test:8080/v1", "llama-key") if served else None)
        return app, client, auth, w
    return make


def test_a_plain_prompt_goes_through_ideograms_magic_prompt_once(world):
    app, client, auth, w = world()
    r = client.post("/img/v1/runs", headers=auth, json=graph())
    assert r.status_code == 200 and r.headers["x-nexus-magic-prompt"] == "2=ideogram"
    call = next(q for q in w.seen if "api.ideogram.ai" in str(q.url))
    assert call.headers["api-key"] == "id-key" and json.loads(call.content) == {"text_prompt": "a fox reading a newspaper", "aspect_ratio": "4x3"}
    text = w.runs[-1]["graph"]["nodes"][2]["values"]["text"]
    caption = json.loads(text)
    assert list(caption) == ["high_level_description", "style_description", "compositional_deconstruction"]   # trained order
    assert list(caption["style_description"]) == ["aesthetics", "lighting", "photo", "medium"]
    assert caption["compositional_deconstruction"]["elements"] == [{"type": "obj", "desc": "a fox"}]           # no bbox
    # the same prompt and size again: remembered, so the same seed repeats its image
    r = client.post("/img/v1/runs", headers=auth, json=graph())
    assert r.headers["x-nexus-magic-prompt"] == "2=remembered" and w.runs[-1]["graph"]["nodes"][2]["values"]["text"] == text
    assert sum("api.ideogram.ai" in str(q.url) for q in w.seen) == 1


def test_json_prompts_and_other_models_pass_through_untouched(world):
    app, client, auth, w = world()
    js = json.dumps({"compositional_deconstruction": {"background": "b", "elements": []}})
    client.post("/img/v1/runs", headers=auth, json=graph(text=js))
    client.post("/img/v1/runs", headers=auth, json=graph(ckpt="sd_xl_base_1.0.safetensors"))
    assert w.runs[0]["graph"]["nodes"][2]["values"]["text"] == js
    assert w.runs[1]["graph"]["nodes"][2]["values"]["text"] == "a fox reading a newspaper"
    assert not any("api.ideogram.ai" in str(q.url) or "chat/completions" in str(q.url) for q in w.seen)


def test_without_a_key_or_when_ideogram_fails_the_clusters_model_expands_it(world):
    answer = "Here you go:\n```json\n" + json.dumps(CAPTION) + "\n```"
    app, client, auth, w = world(key=None, llm_answers=["not json at all", answer])
    r = client.post("/img/v1/runs", headers=auth, json=graph(w=832, h=1248))
    assert r.status_code == 200 and r.headers["x-nexus-magic-prompt"] == "2=cluster"
    chat = [q for q in w.seen if str(q.url).endswith("/chat/completions")]
    assert len(chat) == 2 and chat[0].headers["authorization"] == "Bearer llama-key"     # one retry after a bad answer
    body = json.loads(chat[0].content)
    assert body["model"] == "gpt-oss-20b" and body["messages"][0]["role"] == "system"
    assert "TARGET IMAGE ASPECT RATIO: 2:3" in body["messages"][1]["content"] and "a fox reading a newspaper" in body["messages"][1]["content"]
    assert "compositional_deconstruction" in w.runs[-1]["graph"]["nodes"][2]["values"]["text"]

    app, client, auth, w = world(ideogram_status=500, llm_answers=[json.dumps(CAPTION)])
    r = client.post("/img/v1/runs", headers=auth, json=graph(text="another prompt"))
    assert r.headers["x-nexus-magic-prompt"] == "2=cluster"


def test_with_no_way_to_expand_the_run_is_refused_with_what_to_do(world):
    app, client, auth, w = world(key=None, served=False)
    r = client.post("/img/v1/runs", headers=auth, json=graph())
    assert r.status_code == 400 and r.json()["error"] == "invalid"
    assert "deploy.sh ideogram-key" in r.json()["message"] and "nothing is served" in r.json()["message"]
    assert not w.runs


def test_helpers():
    assert aspect_ratio(1024, 768) == "4:3" and aspect_ratio(832, 1248) == "2:3"
    assert parse_caption('noise {"compositional_deconstruction": {"background": "", "elements": []}} more')["compositional_deconstruction"]
    with pytest.raises(ValueError):
        parse_caption('{"high_level_description": "no deconstruction"}')
    assert "aspect_ratio" not in tidy(CAPTION)
    msgs = system_messages("a cat", "16:9")
    assert msgs[0]["content"].startswith("You convert a natural-language user idea") and msgs[1]["content"].endswith("User idea: a cat")
