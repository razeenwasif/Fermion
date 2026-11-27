"""Tailscale address detection (nexus_cluster/net.py)."""
import socket
from types import SimpleNamespace

from nexus_cluster import net


def _addr(ip, family=socket.AF_INET):
    return SimpleNamespace(family=family, address=ip)


def test_finds_the_tailscale_address(monkeypatch):
    monkeypatch.setattr(net.psutil, "net_if_addrs", lambda: {
        "en0": [_addr("192.0.2.61"), _addr("fe80::1", socket.AF_INET6)],
        "utun4": [_addr("100.101.102.103")],
    })
    assert net.tailscale_ip() == "100.101.102.103"


def test_none_without_tailscale(monkeypatch):
    monkeypatch.setattr(net.psutil, "net_if_addrs", lambda: {"en0": [_addr("192.0.2.61")], "lo0": [_addr("127.0.0.1")]})
    assert net.tailscale_ip() is None


def test_outside_the_cgnat_range_is_not_tailscale(monkeypatch):
    monkeypatch.setattr(net.psutil, "net_if_addrs", lambda: {"en0": [_addr("100.128.0.1")]})
    assert net.tailscale_ip() is None
