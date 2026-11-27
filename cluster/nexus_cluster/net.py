"""This machine's addresses beyond the LAN."""
from __future__ import annotations

import ipaddress
import socket

import psutil

# Tailscale gives every machine an address in the CGNAT range, on its own interface.
TAILSCALE_NET = ipaddress.ip_network("100.64.0.0/10")


def tailscale_ip() -> str | None:
    """This machine's Tailscale IPv4 address, or None when Tailscale isn't installed or connected."""
    try:
        interfaces = psutil.net_if_addrs()
    except OSError:
        return None
    for addrs in interfaces.values():
        for a in addrs:
            if a.family != socket.AF_INET:
                continue
            try:
                if ipaddress.ip_address(a.address) in TAILSCALE_NET:
                    return a.address
            except ValueError:
                continue
    return None
