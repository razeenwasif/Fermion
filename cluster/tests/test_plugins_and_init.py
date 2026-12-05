"""Tests for Phase 2 plugin seams, /v1/capabilities, nexus init, and nexus login/logout."""
from __future__ import annotations

import asyncio
import json
import stat

import httpx
from fastapi.testclient import TestClient

from nexus_cluster import cli
from nexus_cluster.server.app import create_app
from nexus_cluster.server.config import ClusterConfig, NodeConfig


def _cfg() -> ClusterConfig:
    return ClusterConfig(
        nodes=[NodeConfig("node1", "http://192.0.2.10:7421", "node1", "head", "copper")],
        interconnect="1 GbE",
        token=None,
    )


def test_capabilities_core_and_injected_pro_plugins(tmp_path):
    core_app = create_app(_cfg(), data_dir=tmp_path / "core")
    core_client = TestClient(core_app)
    caps = core_client.get("/v1/capabilities").json()
    assert caps["edition"] == "core"
    assert caps["core_repo"] == "Fermion" and caps["pro_repo"] == "Fermion-Pro"
    assert caps["features"]["cloud_relay"] is False
    assert caps["features"]["team_rbac"] is False
    assert caps["features"]["pro_notifiers"] is False

    sent_notes = []

    class FakeRelayPlugin:
        name = "cloud"

        def create(self, ctx):
            class Runner:
                name = "cloud"

                async def run(self):
                    await asyncio.sleep(3600)

                def capabilities(self):
                    return {"cloud_relay": True}

            return Runner()

    class FakeAuthPlugin:
        name = "team_rbac"

    class FakeNotifier:
        name = "pro_notifiers"

        async def send(self, note):
            sent_notes.append(note)

    class BrokenPlugin:
        name = "broken"

        def __init__(self, _ctx):
            raise RuntimeError("boom")

    pro_app = create_app(
        _cfg(),
        data_dir=tmp_path / "pro",
        extra_plugins={
            "nexus_cluster.relays": [FakeRelayPlugin()],
            "nexus_cluster.auth": [FakeAuthPlugin(), BrokenPlugin],
            "nexus_cluster.notifiers": [FakeNotifier()],
        },
    )
    pro_client = TestClient(pro_app)
    pcaps = pro_client.get("/v1/capabilities").json()
    assert pcaps["edition"] == "pro"
    assert pcaps["features"]["cloud_relay"] is True
    assert pcaps["features"]["team_rbac"] is True
    assert pcaps["features"]["pro_notifiers"] is True
    assert "broken" in pro_app.state.plugins.errors[0]
    assert pro_client.get("/healthz").json()["edition"] == "pro"


def test_nexus_init_creates_config_and_token(tmp_path):
    target = tmp_path / "duet"
    assert cli.main(["init", "--dir", str(target), "--node", "MyBox", "--port", "7425"]) == 0
    cfg_text = (target / "cluster.toml").read_text(encoding="utf-8")
    assert 'id = "mybox"' in cfg_text and "127.0.0.1:7425" in cfg_text
    tok_path = target / "token"
    assert tok_path.exists() and len(tok_path.read_text().strip()) >= 20
    assert stat.S_IMODE(tok_path.stat().st_mode) == 0o600

    # Refuses overwrite without --force
    assert cli.main(["init", "--dir", str(target)]) == 1
    # --force overwrites and --no-token leaves no new token requirement
    assert cli.main(["init", "--dir", str(target), "--node", "other", "--no-token", "--force"]) == 0
    assert 'id = "other"' in (target / "cluster.toml").read_text(encoding="utf-8")


def test_nexus_login_and_logout_device_flow(tmp_path):
    polls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v1/auth/device/start":
            return httpx.Response(200, json={
                "device_code": "dev-123",
                "user_code": "ABCD-1234",
                "verification_url": "https://cloud.example/pair",
            })
        if request.url.path == "/api/v1/auth/device/poll":
            polls["n"] += 1
            if polls["n"] == 1:
                return httpx.Response(200, json={"status": "pending"})
            return httpx.Response(200, json={
                "status": "approved",
                "cluster_id": "c-abc",
                "cluster_token": "tok-xyz",
                "tenant_id": "t-1",
            })
        return httpx.Response(404)

    mock_client = httpx.Client(base_url="https://relay.example", transport=httpx.MockTransport(handler))
    cfg_dir = tmp_path / "nexus-cfg"
    rc = cli.main(
        ["login", "--relay", "https://relay.example", "--config-dir", str(cfg_dir), "--poll-interval", "0.01", "--timeout", "5"],
        client=mock_client,
    )
    assert rc == 0
    cloud_file = cfg_dir / "cloud.json"
    assert cloud_file.exists()
    saved = json.loads(cloud_file.read_text(encoding="utf-8"))
    assert saved == {
        "relay_url": "https://relay.example",
        "cluster_id": "c-abc",
        "cluster_token": "tok-xyz",
        "tenant_id": "t-1",
    }
    assert cli.main(["logout", "--config-dir", str(cfg_dir)]) == 0
    assert not cloud_file.exists()
