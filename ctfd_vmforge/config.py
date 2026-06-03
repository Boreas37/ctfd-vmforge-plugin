"""Configuration helpers and Fernet encryption for ctfd-vmforge.

Config values live in CTFd's key-value ``Configs`` table and are accessed via
``get_config`` / ``set_config``.  Secrets (Proxmox token values, the WireGuard
server private key) are stored Fernet-encrypted using a key derived from CTFd's
``SECRET_KEY``.
"""

from __future__ import annotations

import base64
import hashlib
from dataclasses import dataclass
from typing import Optional

from cryptography.fernet import Fernet

# All plugin config keys live under this prefix in the Configs table.
CONFIG_PREFIX = "VMFORGE_"

# Keys (without prefix) the plugin understands.
WG_INTERFACE = "WG_INTERFACE"
WG_SERVER_ENDPOINT = "WG_SERVER_ENDPOINT"
WG_SUBNET = "WG_SUBNET"
WG_CONFIG_PATH = "WG_CONFIG_PATH"
WG_SERVER_PRIVKEY = "WG_SERVER_PRIVKEY"
WG_SERVER_PUBKEY = "WG_SERVER_PUBKEY"
# CIDR(s) the client routes through the tunnel (the challenge subnet). With a
# single persistent per-user config this covers every challenge VM the user
# might start. Comma-separated.
WG_CLIENT_ALLOWEDIPS = "WG_CLIENT_ALLOWEDIPS"
VM_POOL = "VM_POOL"
VM_VMID_MIN = "VM_VMID_MIN"
VM_VMID_MAX = "VM_VMID_MAX"
DEFAULT_TTL = "DEFAULT_TTL"
# Static challenge-VM networking (for networks without DHCP). When
# VM_NET_GATEWAY is set, the plugin allocates a static IP per challenge VM from
# VM_NET_RANGE and passes ipconfig0 at clone time. Leave gateway empty to use
# DHCP (the default).
VM_NET_SUBNET = "VM_NET_SUBNET"
VM_NET_GATEWAY = "VM_NET_GATEWAY"
VM_NET_RANGE = "VM_NET_RANGE"  # e.g. "10.0.0.50-10.0.0.150"
# IP discovery for challenge VMs: "agent" (guest agent + cloud-init static IP)
# or "dhcp-lease" (no agent; read the dnsmasq lease file by MAC).
VM_IP_DISCOVERY = "VM_IP_DISCOVERY"
VM_DHCP_LEASE_FILE = "VM_DHCP_LEASE_FILE"

_DEFAULTS = {
    WG_INTERFACE: "wg0",
    WG_SERVER_ENDPOINT: "",
    WG_SUBNET: "10.10.0.0/16",
    WG_CONFIG_PATH: "/etc/wireguard/wg0.conf",
    WG_SERVER_PRIVKEY: "",
    WG_SERVER_PUBKEY: "",
    WG_CLIENT_ALLOWEDIPS: "10.20.20.0/24",
    VM_POOL: "ctf-challenges",
    VM_VMID_MIN: "1000",
    VM_VMID_MAX: "9999",
    DEFAULT_TTL: "3600",
    VM_NET_SUBNET: "",
    VM_NET_GATEWAY: "",
    VM_NET_RANGE: "",
    VM_IP_DISCOVERY: "agent",
    VM_DHCP_LEASE_FILE: "/var/lib/misc/dnsmasq.leases",
}


def parse_ip_range(range_str: str):
    """Expand "a.b.c.x-a.b.c.y" (or single IP) into a list of address strings."""
    import ipaddress

    if not range_str:
        return []
    range_str = range_str.strip()
    if "-" not in range_str:
        return [str(ipaddress.ip_address(range_str))]
    start_s, end_s = [p.strip() for p in range_str.split("-", 1)]
    start = int(ipaddress.ip_address(start_s))
    # allow shorthand end like "10.0.0.50-150"
    if "." not in end_s:
        base = start_s.rsplit(".", 1)[0]
        end_s = base + "." + end_s
    end = int(ipaddress.ip_address(end_s))
    return [str(ipaddress.ip_address(i)) for i in range(start, end + 1)]


def _secret_key() -> bytes:
    """Return CTFd's SECRET_KEY as bytes (falls back to a deterministic dev key)."""
    try:
        from flask import current_app

        sk = current_app.config.get("SECRET_KEY")
        if sk:
            return sk.encode() if isinstance(sk, str) else bytes(sk)
    except Exception:
        pass
    # Deterministic fallback so tests/encryption round-trip even without an app.
    return b"ctfd-vmforge-insecure-default-key"


def _fernet() -> Fernet:
    """Build a Fernet instance from a key derived from CTFd's SECRET_KEY."""
    digest = hashlib.sha256(_secret_key()).digest()  # 32 bytes
    key = base64.urlsafe_b64encode(digest)
    return Fernet(key)


def encrypt_value(plaintext: str) -> str:
    """Fernet-encrypt ``plaintext`` and return a urlsafe token string."""
    if plaintext is None:
        plaintext = ""
    token = _fernet().encrypt(plaintext.encode("utf-8"))
    return token.decode("utf-8")


def decrypt_value(ciphertext: str) -> str:
    """Decrypt a token produced by :func:`encrypt_value`."""
    if not ciphertext:
        return ""
    plain = _fernet().decrypt(ciphertext.encode("utf-8"))
    return plain.decode("utf-8")


def get(key: str, default: Optional[str] = None) -> Optional[str]:
    """Read a plugin config value from CTFd's Configs table."""
    from CTFd.utils import get_config

    full = CONFIG_PREFIX + key
    val = get_config(full)
    if val is None:
        return default if default is not None else _DEFAULTS.get(key)
    return val


def set(key: str, value: str) -> None:
    """Write a plugin config value to CTFd's Configs table."""
    from CTFd.utils import set_config

    set_config(CONFIG_PREFIX + key, value)


def get_int(key: str, default: int = 0) -> int:
    val = get(key)
    try:
        return int(val)
    except (TypeError, ValueError):
        return default


@dataclass
class WGConfig:
    """Resolved WireGuard configuration for building a WireGuardManager."""

    interface: str
    server_private_key: str
    server_public_key: str
    server_endpoint: str
    subnet: str
    config_path: str

    @classmethod
    def load(cls) -> "WGConfig":
        priv_enc = get(WG_SERVER_PRIVKEY) or ""
        priv = decrypt_value(priv_enc) if priv_enc else ""
        return cls(
            interface=get(WG_INTERFACE),
            server_private_key=priv,
            server_public_key=get(WG_SERVER_PUBKEY) or "",
            server_endpoint=get(WG_SERVER_ENDPOINT) or "",
            subnet=get(WG_SUBNET),
            config_path=get(WG_CONFIG_PATH),
        )
